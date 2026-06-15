#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

SIM="./bin/observathon-private-sim-linux-x64/observathon-sim"

if [[ ! -f .env ]]; then
  echo "Chưa có .env — chạy: cp .env.example .env rồi điền OPENAI_API_KEY"
  exit 1
fi

if [[ ! -x "$SIM" ]]; then
  echo "Không tìm thấy: $SIM"
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

if [[ -z "${OPENAI_API_KEY:-}" ]]; then
  echo "OPENAI_API_KEY trống trong .env"
  exit 1
fi

exec "$SIM" \
  --testset private \
  --config solution/config.json \
  --wrapper solution/wrapper.py \
  --out run_output.json \
  --concurrency 8 \
  "$@"
