#!/usr/bin/env bash
# Test the zip itself: unzip to a temp dir, fresh venv, install from the pinned lock, run tests.
set -euo pipefail

ZIP="${1:-/mnt/user-data/outputs/policy-copilot-platform.zip}"
PYTHON="${PYTHON:-/usr/bin/python3.12}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

unzip -q "$ZIP" -d "$TMP"
PROJECT="$(find "$TMP" -maxdepth 2 -name pyproject.toml -printf '%h\n' | head -1)"
[ -n "$PROJECT" ] || { echo "ERROR: pyproject.toml not found in zip" >&2; exit 1; }
cd "$PROJECT"

for forbidden in .venv .env; do
  [ ! -e "$forbidden" ] || { echo "ERROR: $forbidden present in zip" >&2; exit 1; }
done
[ -d .git ] || { echo "ERROR: .git missing from zip" >&2; exit 1; }
[ -f uv.lock ] || { echo "ERROR: uv.lock missing" >&2; exit 1; }

uv venv --python "$PYTHON" .venv
UV_PROJECT_ENVIRONMENT=.venv uv sync --frozen
.venv/bin/ruff check src tests mcp_servers evals
.venv/bin/mypy
.venv/bin/pytest -q
echo "verify_zip: OK ($PROJECT)"
