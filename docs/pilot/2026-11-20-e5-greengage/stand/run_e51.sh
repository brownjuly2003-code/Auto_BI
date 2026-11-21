#!/bin/bash
# Runs ON THE MAC: bash /tmp/e5_gg/run_e51.sh <engine gg6|gg7|pg16> <repo test file> <log> [pytest args...]
# Runs a repo live test file against an E5 stand; the admin connection comes from the engine's
# env file (mode 600) and goes to the file's own AUTO_BI_LIVE_* names. Nothing secret is echoed.
# Exits with pytest's status, after printing the log's tail (E5 review r1).
set -uo pipefail
ENGINE=$1; FILE=$2; LOG=$3; shift 3
case $ENGINE in gg6) ENVF=/tmp/e5_gg/stand.env;; gg7) ENVF=/tmp/e5_gg/stand7.env;; pg16) ENVF=/tmp/e5_gg/pg16.env;;
  *) echo "engine: gg6, gg7 or pg16"; exit 2;; esac
set -a; . $ENVF; set +a
case $ENGINE in
  pg16) export AUTO_BI_LIVE_PG_HOST=$GG_HOST AUTO_BI_LIVE_PG_PORT=$GG_PORT \
          AUTO_BI_LIVE_PG_ADMIN_USER=$GG_USER AUTO_BI_LIVE_PG_ADMIN_PASSWORD=$GG_PASSWORD ;;
  *) export AUTO_BI_LIVE_GG_HOST=$GG_HOST AUTO_BI_LIVE_GG_PORT=$GG_PORT \
          AUTO_BI_LIVE_GG_ADMIN_USER=$GG_USER AUTO_BI_LIVE_GG_ADMIN_PASSWORD=$GG_PASSWORD ;;
esac
unset GG_PASSWORD
cd /tmp/autobi_t47/repo
date "+%F %T start $LOG" >> /tmp/e5_gg/times.log
/tmp/autobi_t47/venv/bin/python -m pytest -p no:cacheprovider -m integration -rA --tb=short \
  "$@" "$FILE" > "/tmp/e5_gg/$LOG" 2>&1
STATUS=$?
echo $STATUS > "/tmp/e5_gg/$LOG.exit"
date "+%F %T end $LOG" >> /tmp/e5_gg/times.log
tail -3 "/tmp/e5_gg/$LOG"
exit $STATUS
