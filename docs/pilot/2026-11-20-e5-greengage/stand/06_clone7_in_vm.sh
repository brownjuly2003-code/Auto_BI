#!/bin/bash
# Runs INSIDE the colima VM autobi-gg (ssh <mac> 'colima ssh -p autobi-gg -- bash -s' < this).
# Clones Greengage 7.5.1 at the pinned commit with submodules next to the 6.32.0 tree.
set -euo pipefail
REV=4c146673419da87526b5fea65a4e78b623880a2c
SRC=/mnt/lima-colima-autobi-gg/src/greengage7
if [ ! -d "$SRC/.git" ]; then
  git clone --no-checkout https://github.com/GreengageDB/greengage.git "$SRC"
fi
git -C "$SRC" fetch --tags origin 7.5.1 || true
git -C "$SRC" -c advice.detachedHead=false checkout "$REV"
git -C "$SRC" submodule update --init --recursive
echo "HEAD=$(git -C "$SRC" rev-parse HEAD)"
git -C "$SRC" tag --points-at HEAD
echo "--- submodules"
git -C "$SRC" submodule status --recursive
echo "--- status"
git -C "$SRC" status --porcelain | head
du -sh "$SRC"
