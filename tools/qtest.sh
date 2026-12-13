#!/bin/sh
# A separate, throw-away instance of the server for trying the Qobuz or Tidal connection card (QTEST_TIDAL=1 turns Tidal on) with a second account,
# without touching the production container. Own temporary data folder, empty music folder, no OPPO, USB player,
# amplifier or Roon address: nothing is controlled. The only outside traffic is Qobuz itself (when you sign in)
# and the update check (pointed at a closed local port here).
#   tools/qtest.sh start    -> http://<this machine>:47283/   (data in /tmp/qtest-data, wiped at each start)
#   tools/qtest.sh restart  -> same, but KEEPS the data folder (the saved Qobuz session stays)
#   tools/qtest.sh stop | status | logs
set -e
HERE=$(cd "$(dirname "$0")/.." && pwd)
PORT=${QTEST_PORT:-47283}
BASE=${QTEST_DIR:-/tmp/qtest}
PIDF="$BASE/pid"
case "${1:-status}" in
  start|restart)
    "$0" stop >/dev/null 2>&1 || true
    if [ "$1" = start ]; then rm -rf "$BASE"; fi
    mkdir -p "$BASE/data" "$BASE/music" "$BASE/cache"
    env -i PATH="$PATH" HOME="$BASE" PORT="$PORT" DATA_DIR="$BASE/data" TIDAL_CACHE="$BASE/cache" MUSIC_ROOT="$BASE/music" \
        PUSH_PORT=$((PORT+1)) REMOTE_PORT=$((PORT+2)) REMOTE_PAIR_PORT=$((PORT+3)) REMOTE_ENABLED=0 \
        UPDATE_URL="http://127.0.0.1:9/none" OPPO_HOST= PI_HOST= DENON_ADDRESS= TIDAL_ENABLED=${QTEST_TIDAL:-0} \
        nohup python3 "$HERE/server/server.py" >>"$BASE/server.log" 2>&1 &
    echo $! >"$PIDF"
    sleep 2
    kill -0 "$(cat "$PIDF")" 2>/dev/null && echo "started (pid $(cat "$PIDF")): http://$(hostname -I | awk '{print $1}'):$PORT/" || { echo "failed, see $BASE/server.log"; exit 1; } ;;
  stop)
    [ -f "$PIDF" ] && kill "$(cat "$PIDF")" 2>/dev/null && echo stopped || echo "not running"
    rm -f "$PIDF" ;;
  logs) tail -n 40 "$BASE/server.log" ;;
  status) [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null && echo "running (pid $(cat "$PIDF")) on port $PORT" || echo "not running" ;;
esac
