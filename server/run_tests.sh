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
# End-to-end against the real docker MCP server; skips unless REPOMAP_TEST_REPO
# is set and docker is available.
echo "### test_mcp_live.py"
"$PY" test_mcp_live.py
echo "ALL TESTS PASSED"
