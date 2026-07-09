#!/usr/bin/env bash
# Launches the repo-map MCP server container.
#
# Project directory resolution order:
#   1. REPOMAP_PROJECT_DIR (explicit override -- required for Copilot CLI,
#      which spawns plugin MCP servers with cwd pinned to the plugin's own
#      install directory, not the caller's launch directory; there is no
#      workspace-folder variable to fall back on there. Verified against
#      Copilot CLI 1.0.68 -- see plugin README)
#   2. CLAUDE_PROJECT_DIR  (set automatically by Claude Code in the server's
#      own environment, even without JSON-level ${CLAUDE_PROJECT_DIR}
#      substitution -- see plugin README)
#   3. $PWD (fallback for other MCP clients that do inherit the launch cwd)
set -euo pipefail

PROJECT_DIR="${REPOMAP_PROJECT_DIR:-${CLAUDE_PROJECT_DIR:-$PWD}}"
IMAGE="${REPOMAP_IMAGE:-ghcr.io/your-github-username/repo-map-server:latest}"

if [ ! -d "$PROJECT_DIR" ]; then
  echo "repo-map: project directory not found: $PROJECT_DIR" >&2
  echo "repo-map: set REPOMAP_PROJECT_DIR to the repo you want to analyze." >&2
  exit 1
fi

exec docker run -i --rm \
  -v "${PROJECT_DIR}:/repo:ro" \
  -v repomap-cache:/cache \
  "$IMAGE"
