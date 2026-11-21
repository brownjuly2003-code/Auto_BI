#!/bin/bash
# Runs INSIDE the colima VM autobi-gg. Builds Greengage 7.5.1 from the upstream ci/Dockerfile.ubuntu
# untouched (configure flags as upstream). The base `FROM ubuntu:22.04` is pinned to the same digest
# as the 6.32.0 build through a BuildKit named context, without editing the Dockerfile.
# autobi-gg6 is stopped (not removed) for the build: VM memory. A stopped container gives its IP
# back, and the next container to start may take it: the REJECT rule for that IP goes with the stop,
# and 10_cluster7_on_mac.sh puts a rule back for each running container by its current IP (E5 review
# r1). The rule is removed only once the stop is confirmed — the container reads as not running;
# when `docker stop` fails or its state cannot be read, the script ends with an error and the rule
# stays (E5 review r2). Whether the container exists is read from `docker ps -a`: when that fails,
# or the container is listed and `inspect` fails, the script ends with an error and the rule
# stays; a container not listed leaves the rule untouched (its IP is not known) and the build goes
# on (E5 review r3).
set -euo pipefail
SRC=/mnt/lima-colima-autobi-gg/src/greengage7
OUT=/mnt/lima-colima-autobi-gg/build7
DIGEST=sha256:f64b2ffc2f10ab8f8505aa56b2664bd846cbb9df87c7e2532e30f7667021c0e6
sudo mkdir -p "$OUT" && sudo chown "$(id -u):$(id -g)" "$OUT"
if ! NAMES=$(docker ps -a --format '{{.Names}}'); then
  echo "docker ps failed: whether autobi-gg6 exists is not known; REJECT rules kept, nothing built"
  exit 1
fi
GG6_IP=
if printf '%s\n' "$NAMES" | grep -Fxq autobi-gg6; then
  if ! GG6_IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' \
    autobi-gg6); then
    echo "docker inspect autobi-gg6 failed: its REJECT rule kept, nothing built"; exit 1
  fi
  if ! docker stop autobi-gg6 > /dev/null 2>&1; then
    echo "docker stop autobi-gg6 failed: its REJECT rule kept, nothing built"; exit 1
  fi
  RUNNING=$(docker inspect -f '{{.State.Running}}' autobi-gg6 2> /dev/null || echo unknown)
  if [ "$RUNNING" != false ]; then
    echo "autobi-gg6 reads as running=$RUNNING after the stop: its REJECT rule kept, nothing built"
    exit 1
  fi
fi
if [ -n "$GG6_IP" ]; then
  while sudo iptables -C DOCKER-USER -s "$GG6_IP" -m conntrack --ctstate NEW -j REJECT 2> /dev/null; do
    sudo iptables -D DOCKER-USER -s "$GG6_IP" -m conntrack --ctstate NEW -j REJECT
  done
  echo "REJECT rule for the stopped autobi-gg6 ($GG6_IP) removed"
fi
sudo iptables -S DOCKER-USER
docker ps -a --format '{{.Names}} {{.Status}}'
swapon --show
rm -f "$OUT/build.exit"
cd "$SRC"
setsid nohup bash -c "date '+%F %T build_start' > '$OUT/build.times'; \
  DOCKER_BUILDKIT=1 docker build --progress=plain -t autobi-gg7:7.5.1 \
  --build-context ubuntu:22.04=docker-image://ubuntu@$DIGEST \
  -f ci/Dockerfile.ubuntu . > '$OUT/build.log' 2>&1; \
  echo \$? > '$OUT/build.exit'; date '+%F %T build_end' >> '$OUT/build.times'" \
  > /dev/null 2>&1 < /dev/null &
sleep 20
head -20 "$OUT/build.log"
