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
if grep -q "$MARK_BEGIN" "$MPD_CONF"; then
  cp -a "$MPD_CONF" "$MPD_CONF.before-spectrum-rollback"
  sed -i "/$MARK_BEGIN/,/$MARK_END/d" "$MPD_CONF"
  echo "output removed from $MPD_CONF (copy before: $MPD_CONF.before-spectrum-rollback)"
fi
restart_mpd
rm -f /var/lib/mpd/spectrum.fifo
echo "rolled back. On the server: unset SPECTRUM (or set 0) and restart the container to stop the feed."
