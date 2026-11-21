#!/bin/bash
# Runs ON THE MAC: bash /tmp/e5_gg/14_hba_inside_trust.sh <container>. gpstart connects to the
# master over TCP from inside the container without a password; md5 on those lines stopped it.
# The coordinator's pg_hba becomes gpinitsystem's own (trust only for gpadmin from loopback and the
# container's own address) plus `host all all 0.0.0.0/0 md5`: whatever comes through the docker port
# (172.17.0.1, the gate) still needs the password.
set -uo pipefail
export PATH=/usr/local/bin:$PATH DOCKER_CONTEXT=colima-autobi-gg
C=$1
GP='source /usr/local/greengage-db-devel/greengage_path.sh; source /home/gpadmin/gpdb_src/gpAux/gpdemo/gpdemo-env.sh; MDD=${COORDINATOR_DATA_DIRECTORY:-$MASTER_DATA_DIRECTORY}'
docker exec $C su - gpadmin -c "$GP; cd \$MDD; cp pg_hba.conf.orig pg_hba.conf; echo 'host all all 0.0.0.0/0 md5' >> pg_hba.conf; grep -v '^#' pg_hba.conf | grep -v '^\$'" < /dev/null
docker exec $C su - gpadmin -c "$GP; pg_ctl status -D \$MDD >/dev/null && gpstop -u -a || gpstart -a" < /dev/null 2>&1 | tail -3
