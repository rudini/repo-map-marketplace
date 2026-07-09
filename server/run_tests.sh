#!/usr/bin/env bash
# Run all server self-checks. Uses .venv if present, else system python3.
set -euo pipefail
cd "$(dirname "$0")"
PY="./.venv/bin/python"
[ -x "$PY" ] || PY="python3"
for t in test_resolve_import.py test_extract_tags.py test_rank_tags.py; do
  echo "### $t"
  "$PY" "$t"
done
echo "ALL TESTS PASSED"
