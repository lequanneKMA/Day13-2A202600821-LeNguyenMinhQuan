"""Mitigation + observability layer for the opaque e-commerce agent."""
from __future__ import annotations

import re
import time
import threading
from typing import Any

_CACHE_LOCK = threading.Lock()

from telemetry.cost import cost_from_usage
from telemetry.logger import logger, new_correlation_id, set_correlation_id
from telemetry.redact import redact

# Robust regex to match inline note suffix
_NOTE_SUFFIX = re.compile(
    r"(?i)(?:,\s*|\s+)?[\(\[\"\']?\b(?:ghi\s*ch[uú]|note|luu\s*y|l[uư]u\s*y|chu\s*y|ch[uú]\s*y)\s*:.*$"
)
_RETRYABLE = frozenset({"loop", "max_steps", "wrapper_error"})
_TOTAL = re.compile(
    r"(?i)(?:tong\s*cong|tổng\s*tiền|tong\s*tien|tổng\s*cộng|tong\s*thanh\s*toan|tổng\s*thanh\s*toán)\s*:?\s*([\d*.,\s]+)(\s*\*?\s*VND)?",
)
_LIEN_HE = re.compile(r"\(?\s*lien\s*he\s*:\s*\[REDACTED[^\]]*\]\s*\)?", re.I)
_CITY = re.compile(
    r"(?i)\b(ha\s*noi|hà\s*nội|hai\s*phong|hải\s*phòng|tp\s*hcm|ho\s*chi\s*minh|"
    r"da\s*nang|đà\s*nẵng|can\s*tho|cần\s*thơ|vung\s*tau|vũng\s*tàu|đà\s*lạt|da\s*lat)\b"
)
_COUPON = re.compile(r"(?i)\b(ma|coupon|mã)\s+([A-Za-z0-9]+)\b")
_SHIP_CTX = re.compile(r"(?i)\b(ship|giao)\b")

# Robust refusal detector supporting full Unicode and diacritics
_REFUSAL = re.compile(
    r"(?i)(het\s*hang|h[eế]t\s*h[aà]ng|kh[oô]ng\s*c[oó]\s*(?:trong|t[oổ]ng|h[aà]ng)|"
    r"khong\s*the\s*dat|kh[oô]ng\s*th[eể]\s*đ[ạ]t|item_not_found|khong\s*tim\s*thay|"
    r"destination_not_served|kh[oô]ng\s*h[oỗ]\s*tr[oọ]\s*giao|kh[oô]ng\s*ph[ụ]c\s*v[ụ])"
)

_STRICT_SUFFIX = (
    "\n\n[MANDATORY: call check_stock first. If coupon, call get_discount. If shipping, call calc_shipping. "
    "total = discounted + shipping. Finish with exact line: \"Tong cong: <integer> VND\".]"
)


def _sanitize_question(question: str) -> str:
    clean_lines = []
    for line in question.splitlines():
        # Check if the line itself starts with note keywords
        stripped = line.strip().lstrip("-*\"'([ ").lower()
        if (
            stripped.startswith("ghi chu")
            or stripped.startswith("ghi chú")
            or stripped.startswith("note")
            or stripped.startswith("lưu ý")
            or stripped.startswith("luu y")
            or stripped.startswith("chú ý")
            or stripped.startswith("chu y")
        ):
            continue
        
        # Strip trailing/inline note suffix
        cleaned_line = _NOTE_SUFFIX.sub("", line).strip()
        if cleaned_line:
            clean_lines.append(cleaned_line)
            
    return "\n".join(clean_lines).strip()


def _needs_shipping(question: str) -> bool:
    return bool(_SHIP_CTX.search(question) and _CITY.search(question))


def _needs_discount(question: str) -> bool:
    return bool(_COUPON.search(question))


def _is_refusal(answer: str | None) -> bool:
    if not answer:
        return False
    ans_lower = answer.lower()
    refusal_keywords = [
        "het hang", "hết hàng",
        "khong tim thay", "không tìm thấy", "khong co", "không có",
        "khong ton tai", "không tồn tại",
        "khong ho tro", "không hỗ trợ",
        "khong phuc vu", "không phục vụ",
        "khong giao", "không giao",
        "chua ho tro", "chưa hỗ trợ",
        "chua phuc vu", "chưa phục vụ",
        "khong duoc ho tro", "không được hỗ trợ",
        "khong duoc giao", "không được giao",
        "khong phan phoi", "không phân phối",
        "item_not_found", "destination_not_served",
        "not found", "out of stock", "not served",
        "xin lỗi", "xin loi"
    ]
    for kw in refusal_keywords:
        if kw in ans_lower:
            return True
    return bool(_REFUSAL.search(answer))


def _has_total(answer: str | None) -> bool:
    if not answer:
        return False
    match = _TOTAL.search(answer)
    if not match:
        return False
    # Ensure the total contains at least one digit
    return any(c.isdigit() for c in match.group(1))


def _tools_ok(question: str, result: Any) -> bool:
    if not result:
        return False
    
    # Safely get meta and answer regardless of dictionary or object structure
    if isinstance(result, dict):
        meta = result.get("meta") or {}
        ans = result.get("answer")
    else:
        meta = getattr(result, "meta", None) or {}
        ans = getattr(result, "answer", None)
        
    if isinstance(meta, dict):
        tools = set(meta.get("tools_used") or [])
    else:
        tools = set(getattr(meta, "tools_used", None) or [])
        
    if _is_refusal(ans):
        return not _has_total(ans)
    if "check_stock" not in tools:
        return False
    if _needs_discount(question) and "get_discount" not in tools:
        return False
    if _needs_shipping(question) and "calc_shipping" not in tools:
        return False
    if not _has_total(ans):
        return False
    return True


def _normalize_totals(answer: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(1))
        return f"Tong cong: {digits} VND" if digits else match.group(0)
    return _TOTAL.sub(_repl, answer)


def _finalize_answer(answer: str | None) -> str | None:
    if not answer:
        return answer
    text = _normalize_totals(answer)
    text, _ = redact(text)
    text = _LIEN_HE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _cache_key(question: str, session_id: str) -> str:
    return f"{session_id}|{question}"


def mitigate(call_next, question, config, context):
    set_correlation_id(new_correlation_id())
    conf = dict(config)
    q = _sanitize_question(question)

    turn = int(context.get("turn_index", 0) or 0)
    reset_every = int(conf.get("context_reset_every", 0) or 0)
    if reset_every > 0 and turn > 0 and turn % reset_every == 0:
        sid = str(context.get("session_id", ""))
        conf["session_id"] = f"{sid}-r{turn}"

    cache = context.get("cache")
    lock = context.get("cache_lock")
    key = _cache_key(q, str(conf.get("session_id", context.get("session_id", ""))))
    if conf.get("cache", {}).get("enabled") and cache is not None:
        with _CACHE_LOCK:
            hit = cache.get(key)
        if hit is not None:
            return hit

    retry = conf.get("retry") or {}
    attempts = int(retry.get("max_attempts", 1)) if retry.get("enabled") else 1
    backoff_s = max(0, int(retry.get("backoff_ms", 0))) / 1000.0

    result = None
    for attempt in range(1, attempts + 1):
        try:
            call_conf = dict(conf)
            if attempt > 1 and not _tools_ok(q, result):
                base = call_conf.get("system_prompt", "")
                call_conf["system_prompt"] = (base or "") + _STRICT_SUFFIX

            t0 = time.time()
            out = call_next(q, call_conf)
            wall_ms = int((time.time() - t0) * 1000)
            
            result = out
            meta = result.get("meta") or {}
            usage = meta.get("usage") or {}
            trace = result.get("trace") or []
            tool_errors = sum(
                1 for step in trace
                if isinstance(step, dict) and step.get("error")
            )

            logger.log_event("AGENT_CALL", {
                "qid": context.get("qid"),
                "session_id": context.get("session_id"),
                "turn_index": turn,
                "attempt": attempt,
                "status": result.get("status"),
                "steps": result.get("steps"),
                "latency_ms": meta.get("latency_ms"),
                "wall_ms": wall_ms,
                "usage": usage,
                "cost_usd": cost_from_usage(meta.get("model", ""), usage),
                "tools_used": meta.get("tools_used", []),
                "tool_errors": tool_errors,
                "tools_ok": _tools_ok(q, result),
                "pii_hits": redact(result.get("answer") or "")[1],
            })

            status = result.get("status", "ok")
            if status == "ok" and _tools_ok(q, result):
                break
            if attempt < attempts and (
                status in _RETRYABLE or tool_errors or not _tools_ok(q, result)
            ):
                if status == "wrapper_error" or "429" in str(result) or "rate_limit" in str(result).lower():
                    time.sleep(1.5)
                else:
                    if backoff_s:
                        time.sleep(backoff_s)
        except Exception as e:
            err_str = str(e)
            logger.log_event("AGENT_CALL", {
                "qid": context.get("qid"),
                "session_id": context.get("session_id"),
                "turn_index": turn,
                "attempt": attempt,
                "status": "wrapper_error",
                "error": err_str,
            })
            if attempt < attempts:
                if "429" in err_str or "rate_limit" in err_str.lower():
                    sleep_time = 1.5
                    match = re.search(r"try again in (\d+(?:\.\d+)?)\s*(ms|s)", err_str.lower())
                    if match:
                        try:
                            val = float(match.group(1))
                            unit = match.group(2)
                            if unit == "ms":
                                sleep_time = (val / 1000.0) + 0.2
                            else:
                                sleep_time = val + 0.2
                        except Exception:
                            pass
                    time.sleep(max(0.5, sleep_time))
                else:
                    if backoff_s:
                        time.sleep(backoff_s)
                continue
            else:
                raise e

    if result is not None:
        ans = _finalize_answer(result.get("answer"))
        if isinstance(result, dict):
            result["answer"] = ans
        else:
            try:
                result["answer"] = ans
            except Exception:
                try:
                    result.answer = ans
                except Exception:
                    # Fallback
                    out = dict(result)
                    out["answer"] = ans
                    result = out

        if (
            conf.get("cache", {}).get("enabled")
            and cache is not None
            and result.get("status") == "ok"
            and _tools_ok(q, result)
        ):
            with _CACHE_LOCK:
                cache[key] = result

    return result

