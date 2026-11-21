#!/bin/bash
# Runs ON THE MAC: bash /tmp/e5_gg/10_cluster7_on_mac.sh. The Greengage 7.5.1 demo cluster (coordinator +
# 2 primaries, no mirrors, no standby) in container autobi-gg7, port 127.0.0.1:15433 -> 7000 (gpdemo
# PORT_BASE of 7.5.1). The container's new outbound connections are rejected by its IP; the rule is
# checked with curl. The password lives only in /tmp/e5_gg/stand7.env (mode 600), never printed.
# autobi-gg6, stopped for the 7.5.1 build (07_build7_in_vm.sh dropped its rule), comes back here: its
# container starts, a rule goes on by the IP it got now and is checked, and only then its cluster
# starts (E5 review r1).
set -euo pipefail
export PATH=/usr/local/bin:$PATH
export DOCKER_CONTEXT=colima-autobi-gg
C=autobi-gg7
IMAGE=autobi-gg7:7.5.1
HOSTPORT=15433
D=/tmp/e5_gg
date "+%F %T b_cluster7_start" >> $D/times.log
if [ ! -f $D/stand7.env ]; then
  umask 077
  printf 'GG_HOST=127.0.0.1\nGG_PORT=%s\nGG_USER=gpadmin\nGG_PASSWORD=%s\n' "$HOSTPORT" "$(openssl rand -hex 16)" > $D/stand7.env
  chmod 600 $D/stand7.env
fi
docker inspect $C > /dev/null 2>&1 || docker run -d --name $C --hostname $C \
  --sysctl 'kernel.sem=500 1024000 200 4096' \
  -p 127.0.0.1:$HOSTPORT:7000 \
  $IMAGE bash -c "ssh-keygen -A && /usr/sbin/sshd && exec sleep infinity"
docker image inspect $IMAGE --format 'image {{.Id}} created {{.Created}}'
GG6_STARTED=no
if [ "$(docker inspect -f '{{.State.Running}}' autobi-gg6 2> /dev/null || true)" = false ]; then
  docker start autobi-gg6 > /dev/null
  GG6_STARTED=yes
fi
docker ps --format '{{.Names}} {{.Status}} {{.Ports}}'
for N in autobi-gg6 autobi-gg7; do
  IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $N)
  [ -n "$IP" ] || continue
  colima ssh -p autobi-gg -- sudo iptables -C DOCKER-USER -s "$IP" -m conntrack --ctstate NEW -j REJECT < /dev/null 2> /dev/null ||
    colima ssh -p autobi-gg -- sudo iptables -I DOCKER-USER -s "$IP" -m conntrack --ctstate NEW -j REJECT < /dev/null
  echo "$N IP $IP"
  if docker exec $N bash -c 'timeout 10 curl -sS -o /dev/null https://github.com' 2>/dev/null; then
    echo "EGRESS STILL OPEN from $N"; exit 1
  else
    echo "egress from $N: refused (expected)"
  fi
done
colima ssh -p autobi-gg -- sudo iptables -S DOCKER-USER < /dev/null
if [ $GG6_STARTED = yes ]; then
  docker exec autobi-gg6 su - gpadmin -c 'source /usr/local/greengage-db-devel/greengage_path.sh &&
    source /home/gpadmin/gpdb_src/gpAux/gpdemo/gpdemo-env.sh && gpstart -a > /dev/null && echo gg6 cluster started'
fi
ls_scripts=$(docker exec $C ls /home/gpadmin/gpdb_src/concourse/scripts/setup_gpadmin_user.bash)
echo "$ls_scripts"
docker exec $C bash -c '
set -e
cd /home/gpadmin
source gpdb_src/concourse/scripts/common.bash
install_and_configure_gpdb > /home/gpadmin/configure.log 2>&1
gpdb_src/concourse/scripts/setup_gpadmin_user.bash > /home/gpadmin/setup_gpadmin.log 2>&1
export NUM_PRIMARY_MIRROR_PAIRS=2 WITH_MIRRORS=false
make_cluster
'
date "+%F %T b_cluster7_made" >> $D/times.log
