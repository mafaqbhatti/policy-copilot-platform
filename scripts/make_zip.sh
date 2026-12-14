#!/usr/bin/env bash
# Build the deliverable zip: no .venv, caches, pycache, node_modules or .env; .git is kept.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-/mnt/user-data/outputs/policy-copilot-platform.zip}"
NAME="policy-copilot-platform"

cd "$ROOT"
mkdir -p "$(dirname "$OUT")"
rm -f "$OUT"

# Stage a copy under the project name so the archive has one top-level folder with that name,
# whatever the working directory is called. .git is kept.
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
BASE="$NAME"
mkdir -p "$STAGE/$BASE"
tar -C "$ROOT" \
  --exclude=.venv --exclude=__pycache__ --exclude='*.pyc' --exclude=.pytest_cache \
  --exclude=.mypy_cache --exclude=.ruff_cache --exclude=node_modules --exclude=./.env \
  --exclude=./data --exclude='*.sqlite3' -cf - . | tar -C "$STAGE/$BASE" -xf -
cd "$STAGE"
zip -qr "$OUT" "$BASE"

echo "built $OUT ($(du -h "$OUT" | cut -f1))"
if unzip -l "$OUT" | grep -E "(\.venv/|__pycache__|node_modules/|/\.env$)" >/dev/null; then
  echo "ERROR: forbidden files found in zip" >&2
  exit 1
fi
echo "zip name: $NAME (top-level folder: $BASE)"
