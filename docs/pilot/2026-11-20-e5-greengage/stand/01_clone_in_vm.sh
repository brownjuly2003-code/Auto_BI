#!/bin/bash
# Runs INSIDE the colima VM autobi-gg (colima ssh -p autobi-gg -- bash -s < this).
# Clones Greengage 6.32.0 at the pinned commit with submodules onto the VM data disk.
set -euo pipefail
REV=544dae00b64ff6b8d338fb020519a317ed2701f0
SRC=/mnt/lima-colima-autobi-gg/src/greengage
command -v git >/dev/null || { sudo apt-get update -qq && sudo apt-get install -y -qq git; }
sudo mkdir -p /mnt/lima-colima-autobi-gg/src
sudo chown "$(id -u):$(id -g)" /mnt/lima-colima-autobi-gg/src
if [ ! -d "$SRC/.git" ]; then
  git clone --no-checkout https://github.com/GreengageDB/greengage.git "$SRC"
fi
git -C "$SRC" fetch --tags origin 6.32.0 || true
git -C "$SRC" -c advice.detachedHead=false checkout "$REV"
git -C "$SRC" submodule update --init --recursive
echo "HEAD=$(git -C "$SRC" rev-parse HEAD)"
git -C "$SRC" describe --tags --exact-match HEAD 2>/dev/null || echo "no exact tag"
git -C "$SRC" tag --points-at HEAD
echo "--- submodules"
git -C "$SRC" submodule status --recursive
echo "--- status"
git -C "$SRC" status --porcelain | head
du -sh "$SRC"
