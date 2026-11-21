#!/bin/bash
# Runs ON THE MAC: bash 11_access_any_on_mac.sh <container> <env file>, after the cluster is made. TCP to the master goes md5; the gpadmin password
# from /tmp/e5_gg/stand.env is set as an md5 hash fed through stdin (never in argv or logs).
set -euo pipefail
export PATH=/usr/local/bin:$PATH
export DOCKER_CONTEXT=colima-autobi-gg
C=${1:-autobi-gg6}; ENVF=${2:-/tmp/e5_gg/stand.env}
GP='source /usr/local/greengage-db-devel/greengage_path.sh 2>/dev/null || source /usr/local/greengage-db-devel/greenplum_path.sh; source /home/gpadmin/gpdb_src/gpAux/gpdemo/gpdemo-env.sh; MDD=${COORDINATOR_DATA_DIRECTORY:-$MASTER_DATA_DIRECTORY}'

echo "--- pg_hba.conf as gpinitsystem wrote it (master)"
docker exec $C su - gpadmin -c "$GP; grep -v '^#' \$MDD/pg_hba.conf | grep -v '^\$'"

docker exec $C su - gpadmin -c "$GP; cd \$MDD; test -f pg_hba.conf.orig || cp pg_hba.conf pg_hba.conf.orig; \
  awk '/^[[:space:]]*host/ { \$NF = \"md5\" } { print }' pg_hba.conf.orig > pg_hba.conf; \
  echo 'host all all 0.0.0.0/0 md5' >> pg_hba.conf"
echo "--- pg_hba.conf now (master)"
docker exec $C su - gpadmin -c "$GP; grep -v '^#' \$MDD/pg_hba.conf | grep -v '^\$'"

# the password, as the md5 hash PostgreSQL stores, through stdin
( set -a; . $ENVF; set +a
  python3 -c 'import hashlib,os;print("ALTER ROLE gpadmin PASSWORD %s;" % ("\x27md5" + hashlib.md5((os.environ["GG_PASSWORD"] + "gpadmin").encode()).hexdigest() + "\x27"))'
) | docker exec -i $C su - gpadmin -c "$GP; psql -X -q -d postgres -f -"

docker exec $C su - gpadmin -c "$GP; gpstop -u -a" < /dev/null || {
  echo "gpstop -u failed; pg_ctl reload of the master instead"
  docker exec $C su - gpadmin -c "$GP; pg_ctl reload -D \$MDD"
}
date "+%F %T stage4_access_done $C" >> /tmp/e5_gg/times.log
