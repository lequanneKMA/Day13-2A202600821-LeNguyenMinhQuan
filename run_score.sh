#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

SCORE=$(find . -maxdepth 3 -name "*observathon-score*" -executable -type f 2>/dev/null | grep -i "private" | head -1)
if [[ -z "${SCORE:-}" ]]; then
  SCORE=$(find . -maxdepth 3 -name "*observathon-score*" -executable -type f 2>/dev/null | head -1)
fi
if [[ -z "${SCORE:-}" || ! -x "$SCORE" ]]; then
  echo "Chưa tìm thấy file observathon-score — tải về và phân quyền chmod +x trước."
  exit 1
fi

TEAM="${1:-2a202600821}"
PHASE=$(python3 -c "import json; print(json.load(open('run_output.json')).get('phase', 'public'))" 2>/dev/null || echo "public")

echo "Detected phase: $PHASE"
exec "$SCORE" \
  --run run_output.json \
  --findings solution/findings.json \
  --team "$TEAM" \
  --phase "$PHASE" \
  --out score.json
