#!/bin/bash
# Runs ON THE MAC: bash /tmp/e5_gg/09_pg16_throwaway.sh start|stop
# A throwaway vanilla PostgreSQL 16 (Homebrew) on 127.0.0.1:55440 with scram over TCP, for the
# E5-0b probes. The superuser password lives only in /tmp/e5_gg/pg16.env (mode 600).
# `start` refuses when a cluster runs there or its directory exists; `stop` removes the directory
# only after the cluster stopped (E5 review r1). `start` makes the directory itself (`mkdir`
# without -p: one that exists is not taken) and, only once `initdb` succeeded, writes a marker
# holding the `Database system identifier` `pg_controldata` gives for that `data`. `stop`, before
# it stops or removes anything, reads the identifier of the `data` there now and refuses when
# the marker is missing or empty, `pg_controldata` does not answer, or the two differ — so a
# cluster of another `initdb`, one put into `data` after an `initdb` of its own failed included,
# is not touched (E5 review r2, r3). The identifier is all it compares: a physical copy of the
# cluster it made, put into the same `data`, carries the same identifier and is taken for it
# (E5 review r4, not fixed). A cluster started by a copy before the marker has none, and is
# stopped by hand.
set -euo pipefail
export LC_ALL=C LANG=C
# `ls` fails when one of the two is missing; under pipefail that must not end the script
PGBIN=$(ls -d /usr/local/opt/postgresql@16/bin /opt/homebrew/opt/postgresql@16/bin 2>/dev/null | head -1 || true)
[ -n "$PGBIN" ] || { echo "no postgresql@16"; exit 1; }
D=/tmp/e5_gg/pg16
MARK=$D/.made-by-09_pg16_throwaway
# the system identifier of the cluster in $D/data; empty when pg_controldata does not answer
sysid() {
  { "$PGBIN/pg_controldata" -D $D/data 2> /dev/null || true; } \
    | sed -n 's/^Database system identifier: *//p'
}
case ${1:-} in
start)
  if "$PGBIN/pg_ctl" -D $D/data status > /dev/null 2>&1; then
    echo "a cluster is running in $D/data: refused"; exit 1
  fi
  if [ -e $D ]; then
    echo "$D exists: refused (stop it, or remove it by hand)"; exit 1
  fi
  umask 077
  [ -f /tmp/e5_gg/pg16.env ] || printf 'GG_HOST=127.0.0.1\nGG_PORT=55440\nGG_USER=probe\nGG_PASSWORD=%s\n' "$(openssl rand -hex 16)" > /tmp/e5_gg/pg16.env
  chmod 600 /tmp/e5_gg/pg16.env
  mkdir $D
  sed -n 's/^GG_PASSWORD=//p' /tmp/e5_gg/pg16.env > $D/pw
  "$PGBIN/initdb" -D $D/data -U probe --pwfile=$D/pw -A scram-sha-256 --no-locale -E UTF8 > $D/initdb.log 2>&1 || { rm -f $D/pw; echo INITDB FAILED; tail -20 $D/initdb.log; exit 1; }
  rm -f $D/pw
  ID=$(sysid)
  [ -n "$ID" ] || { echo "pg_controldata gave no system identifier: no marker, not started"; exit 1; }
  printf '%s\n' "$ID" > $MARK
  "$PGBIN/pg_ctl" -D $D/data -o "-p 55440 -k $D -c listen_addresses=127.0.0.1" -l $D/log -w start > /dev/null || { echo START FAILED; tail -20 $D/log; exit 1; }
  "$PGBIN/postgres" --version
  grep -vE '^\s*(#|$)' $D/data/pg_hba.conf
  ;;
stop)
  WANT=$(cat $MARK 2> /dev/null || true)
  HAVE=$(sysid)
  if [ -z "$WANT" ] || [ -z "$HAVE" ] || [ "$WANT" != "$HAVE" ]; then
    echo "$D/data is not the cluster this script made (marker '${WANT:-none}', data '${HAVE:-unread}'): refused (nothing stopped, nothing removed)"
    exit 1
  fi
  if ! "$PGBIN/pg_ctl" -D $D/data -m fast -w stop > /dev/null; then
    echo "the cluster did not stop: $D kept"; exit 1
  fi
  rm -rf $D
  echo "cluster removed: $([ -d $D ] && echo no || echo yes)"
  ;;
*)
  echo "usage: $0 start|stop"; exit 2
  ;;
esac
