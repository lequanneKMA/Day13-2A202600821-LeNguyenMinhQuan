#!/usr/bin/env bash
# Chay 1 lenh: public sim -> score -> in ket qua
set -euo pipefail
cd "$(dirname "$0")"
TEAM="${1:-lnmq}"

./run_public.sh
./run_score.sh "$TEAM"
echo ""
echo "=== SCORE ==="
cat score.json
echo ""
echo "Push: git add solution/ run_output.json score.json && git commit -m \"$TEAM public\" && git push"
