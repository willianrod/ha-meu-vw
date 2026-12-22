#!/usr/bin/env bash
# Vendor the shared vwlib package into the Home Assistant add-on.
#
# The add-on Docker build context is addon/, so it needs its own copy of
# custom_components/ha_meu_vw/vwlib. Run this after changing vwlib; CI checks
# that the two copies stay in sync.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC="$REPO_ROOT/custom_components/ha_meu_vw/vwlib"
DEST="$REPO_ROOT/addon/app/vwlib"

if [[ ! -d "$SRC" ]]; then
  echo "error: shared vwlib not found at $SRC" >&2
  exit 1
fi

rm -rf "$DEST"
mkdir -p "$DEST"
if command -v rsync >/dev/null 2>&1; then
  rsync -a --exclude '__pycache__' --exclude '*.py[co]' "$SRC/" "$DEST/"
else
  (cd "$SRC" && tar --exclude='__pycache__' --exclude='*.py[co]' -cf - .) \
    | (cd "$DEST" && tar -xf -)
fi

echo "Synced vwlib: $SRC -> $DEST"
