#!/bin/bash
# Undo player/spectrum/install.sh: removes the 'spectrum' output from mpd.conf, stops and removes the forwarder.
#   sudo player/spectrum/rollback.sh [--no-restart]
# MPD is restarted only when nothing plays. The backup of the original mpd.conf (mpd.conf.before-spectrum) is kept.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/common.sh"
NO_RESTART=0
[ "${1:-}" = "--no-restart" ] && NO_RESTART=1
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
if [ "$NO_RESTART" = 0 ] && ! why=$(nothing_plays); then
  echo "refusing: $why. Stop playback first (or use --no-restart)."; exit 1
fi
systemctl disable --now "$UNIT" 2>/dev/null || true
rm -f "/etc/systemd/system/$UNIT" "$ENV_FILE"
rm -rf "$BIN_DIR"
systemctl daemon-reload
if grep -q "^$MARK_BEGIN" "$MPD_CONF" || grep -q "^$MARK_END" "$MPD_CONF"; then
  if ! { grep -q "^$MARK_BEGIN" "$MPD_CONF" && grep -q "^$MARK_END" "$MPD_CONF"; }; then
    echo "refusing: only one of the two markers ('$MARK_BEGIN', '$MARK_END') is in $MPD_CONF. Edit the file by hand."; exit 1
  fi
  cp -a "$MPD_CONF" "$MPD_CONF.before-spectrum-rollback"
  python3 - "$MPD_CONF" "$MARK_BEGIN" "$MARK_END" <<'PY'
import sys
path, begin, end = sys.argv[1:4]
lines, out, skip = open(path).read().split("\n"), [], False
for ln in lines:
    if ln.startswith(begin):
        skip = True
        if out and out[-1] == "":
            out.pop()                      # the blank line the install put before the block
    if not skip:
        out.append(ln)
    if skip and ln.startswith(end):
        skip = False
open(path, "w").write("\n".join(out))
PY
  echo "output removed from $MPD_CONF (copy before: $MPD_CONF.before-spectrum-rollback)"
fi
restart_mpd
rm -f /var/lib/mpd/spectrum.fifo
echo "rolled back. On the server: unset SPECTRUM (or set 0) and restart the container to stop the feed."
