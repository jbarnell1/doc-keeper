#!/usr/bin/env bash
# Pre-push quality gate (WSL): lint, format, tests. Same checks as CI.
#   scripts/check.sh          everything
#   scripts/check.sh --fast   lint + format only (used by the git pre-commit hook)
set -euo pipefail
cd "$(dirname "$0")/.."
source deploy/env.sh
uv run ruff check .
uv run ruff format --check .
[ "${1:-}" = "--fast" ] || uv run pytest -q -p no:warnings
