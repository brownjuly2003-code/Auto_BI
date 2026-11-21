#!/bin/bash
# Runs INSIDE the colima VM autobi-gg. Starts the upstream image build (ci/Dockerfile.ubuntu,
# all stages, configure flags untouched) detached; the log and an exit file land on the VM disk.
# The base is pinned by digest through the upstream OS_VERSION build-arg.
set -euo pipefail
SRC=/mnt/lima-colima-autobi-gg/src/greengage
OUT=/mnt/lima-colima-autobi-gg/build
DIGEST=sha256:f64b2ffc2f10ab8f8505aa56b2664bd846cbb9df87c7e2532e30f7667021c0e6
sudo mkdir -p "$OUT" && sudo chown "$(id -u):$(id -g)" "$OUT"
# a swap file on the VM data disk: the guard against an OOM kill of a parallel compile,
# so the upstream -j$(nproc) stays as it is
if ! swapon --show | grep -q swapfile; then
  sudo fallocate -l 4G /mnt/lima-colima-autobi-gg/swapfile
  sudo chmod 600 /mnt/lima-colima-autobi-gg/swapfile
  sudo mkswap /mnt/lima-colima-autobi-gg/swapfile >/dev/null
  sudo swapon /mnt/lima-colima-autobi-gg/swapfile
fi
swapon --show
rm -f "$OUT/build.exit"
cd "$SRC"
setsid nohup bash -c "date '+%F %T build_start' > '$OUT/build.times'; \
  DOCKER_BUILDKIT=1 docker build --progress=plain -t autobi-gg6:6.32.0 \
  --build-arg OS_VERSION=22.04@$DIGEST -f ci/Dockerfile.ubuntu . > '$OUT/build.log' 2>&1; \
  echo \$? > '$OUT/build.exit'; date '+%F %T build_end' >> '$OUT/build.times'" \
  > /dev/null 2>&1 < /dev/null &
sleep 5
head -5 "$OUT/build.log"
