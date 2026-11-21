#!/bin/bash
# Runs ON THE MAC (ssh <mac> 'bash -s' < this). Starts the demo cluster (master + 2 primaries,
# no mirrors, no standby) in container autobi-gg6 inside colima profile autobi-gg, cuts the
# container's outbound network, and opens the master to TCP md5 with a generated password.
# The password lives only in /tmp/e5_gg/stand.env (mode 600); it is never printed.
set -euo pipefail
export PATH=/usr/local/bin:$PATH
export DOCKER_CONTEXT=colima-autobi-gg
C=autobi-gg6
IMAGE=autobi-gg6:6.32.0
HOSTPORT=15432
D=/tmp/e5_gg
date "+%F %T stage3_cluster_start" >> $D/times.log

if [ ! -f $D/stand.env ]; then
  umask 077
  printf 'GG_HOST=127.0.0.1\nGG_PORT=%s\nGG_USER=gpadmin\nGG_PASSWORD=%s\n' "$HOSTPORT" "$(openssl rand -hex 16)" > $D/stand.env
  chmod 600 $D/stand.env
fi

# run as a file on the Mac, not through `bash -s`: colima ssh reads stdin, and on the first
# try it swallowed every line after the first colima call
docker inspect $C > /dev/null 2>&1 || docker run -d --name $C --hostname $C \
  --sysctl 'kernel.sem=500 1024000 200 4096' \
  -p 127.0.0.1:$HOSTPORT:6000 \
  $IMAGE bash -c "ssh-keygen -A && /usr/sbin/sshd && exec sleep infinity"
docker image inspect $IMAGE --format 'image {{.Id}} created {{.Created}}'

# the cluster downloads nothing: new outbound connections from the container are rejected
IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $C)
colima ssh -p autobi-gg -- sudo iptables -C DOCKER-USER -s "$IP" -m conntrack --ctstate NEW -j REJECT < /dev/null 2> /dev/null ||
  colima ssh -p autobi-gg -- sudo iptables -I DOCKER-USER -s "$IP" -m conntrack --ctstate NEW -j REJECT < /dev/null
colima ssh -p autobi-gg -- sudo iptables -S DOCKER-USER < /dev/null
echo "container IP $IP"
if docker exec $C bash -c 'timeout 10 curl -sS -o /dev/null https://github.com' 2>/dev/null; then
  echo "EGRESS STILL OPEN"; exit 1
else
  echo "egress from the container: refused (expected)"
fi

docker exec $C bash -c '
set -e
cd /home/gpadmin
source gpdb_src/concourse/scripts/common.bash
install_and_configure_gpdb > /home/gpadmin/configure.log 2>&1
gpdb_src/concourse/scripts/setup_gpadmin_user.bash > /home/gpadmin/setup_gpadmin.log 2>&1
export NUM_PRIMARY_MIRROR_PAIRS=2 WITH_MIRRORS=false
make_cluster
'
date "+%F %T stage3_cluster_made" >> $D/times.log
