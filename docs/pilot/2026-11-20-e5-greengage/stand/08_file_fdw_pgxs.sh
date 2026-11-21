#!/bin/bash
# Runs ON THE MAC: bash /tmp/e5_gg/08_file_fdw_pgxs.sh <container>. Builds contrib/file_fdw from the
# image's own source tree through PGXS against the installed Greengage (no network), as gpadmin.
set -uo pipefail
export PATH=/usr/local/bin:$PATH DOCKER_CONTEXT=colima-autobi-gg
C=$1
docker exec $C bash -c 'ls /home/gpadmin/gpdb_src/contrib/file_fdw; command -v gcc make'
docker exec -u gpadmin $C bash -lc '
set -e
GPHOME=$(ls -d /usr/local/greengage-db-devel /usr/local/gpdb* 2>/dev/null | head -1)
source $GPHOME/greengage_path.sh 2>/dev/null || source $GPHOME/greenplum_path.sh
echo "pg_config: $(command -v pg_config) $(pg_config --version)"
ls -ld $(pg_config --sharedir)/extension $(pg_config --pkglibdir)
make USE_PGXS=1 -C /home/gpadmin/gpdb_src/contrib/file_fdw > /tmp/file_fdw_build.log 2>&1 || { tail -30 /tmp/file_fdw_build.log; exit 3; }
make USE_PGXS=1 -C /home/gpadmin/gpdb_src/contrib/file_fdw install >> /tmp/file_fdw_build.log 2>&1 || { tail -30 /tmp/file_fdw_build.log; exit 4; }
tail -8 /tmp/file_fdw_build.log
ls -l $(pg_config --sharedir)/extension/file_fdw* $(pg_config --pkglibdir)/file_fdw.so
'
echo "exit=$?"
