#!/usr/bin/env bash
# Build the deliverable zip: no .venv, caches, pycache, node_modules or .env; .git is kept.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-/mnt/user-data/outputs/aiplatform.zip}"
NAME="aiplatform"

cd "$ROOT"
mkdir -p "$(dirname "$OUT")"
rm -f "$OUT"

# Zip from the parent directory so the archive has one top-level folder.
PARENT="$(dirname "$ROOT")"
BASE="$(basename "$ROOT")"
cd "$PARENT"
zip -qr "$OUT" "$BASE" \
  -x "$BASE/.venv/*" \
  -x "*/__pycache__/*" \
  -x "*.pyc" \
  -x "$BASE/.pytest_cache/*" \
  -x "$BASE/.mypy_cache/*" \
  -x "$BASE/.ruff_cache/*" \
  -x "*/node_modules/*" \
  -x "$BASE/.env" \
  -x "$BASE/data/*" \
  -x "$BASE/*.sqlite3"

echo "built $OUT ($(du -h "$OUT" | cut -f1))"
if unzip -l "$OUT" | grep -E "(\.venv/|__pycache__|node_modules/|/\.env$)" >/dev/null; then
  echo "ERROR: forbidden files found in zip" >&2
  exit 1
fi
echo "zip name: $NAME (top-level folder: $BASE)"
