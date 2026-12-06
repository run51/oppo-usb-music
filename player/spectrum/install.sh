#!/bin/bash
# Spectrum, Pi side: MPD's disabled fifo output "spectrum" + the forwarder service. Run as root, with NOTHING playing:
#   sudo player/spectrum/install.sh [--server-ip IP] [--no-restart] [--dry-run]
# --server-ip   only this client address may read the PCM stream (recommended: the OPPO USB Music server's address)
# --no-restart  do not restart MPD now (the output exists after the next restart; the server then finds it)
# --dry-run     show what would be done, change nothing
# Re-running is safe. Undo: player/spectrum/rollback.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/common.sh"
SERVER_IP="" NO_RESTART=0 DRY=0
while [ $# -gt 0 ]; do
  case $1 in
    --server-ip) SERVER_IP=$2; shift 2;;
    --no-restart) NO_RESTART=1; shift;;
    --dry-run) DRY=1; shift;;
    *) echo "unknown option $1"; exit 2;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
[ -f "$MPD_CONF" ] || { echo "no $MPD_CONF"; exit 1; }
id mpd >/dev/null 2>&1 || { echo "no user 'mpd'"; exit 1; }
if [ "$DRY" = 1 ]; then
  echo "would: back up $MPD_CONF, append the 'spectrum' output (disabled) unless present, install the forwarder in $BIN_DIR,"
  echo "       install and start $UNIT${SERVER_IP:+ (client allowed: $SERVER_IP)}, restart MPD (only if nothing plays)."
  nothing_plays && echo "nothing plays now" || true
  exit 0
fi
if [ "$NO_RESTART" = 0 ] && ! why=$(nothing_plays); then
  echo "refusing: $why. Stop playback first (or use --no-restart and restart MPD yourself later)."; exit 1
fi
echo "1/4 forwarder"
install -d "$BIN_DIR" /etc/oppo-usb-music
install -m 755 "$HERE/spectrum-forward.py" "$BIN_DIR/spectrum-forward.py"
echo "SPECTRUM_FORWARD_ARGS=${SERVER_IP:+--allow $SERVER_IP}" > "$ENV_FILE"
install -m 644 "$HERE/oppo-spectrum-forward.service" "/etc/systemd/system/$UNIT"
echo "2/4 mpd.conf"
if grep -q "$MARK_BEGIN" "$MPD_CONF" || grep -q 'name[[:space:]]*"spectrum"' "$MPD_CONF"; then
  echo "    the output is already there, left as is"
else
  cp -a "$MPD_CONF" "$MPD_CONF.before-spectrum"
  { echo; cat "$HERE/mpd-spectrum.conf"; } >> "$MPD_CONF"
  echo "    added (backup: $MPD_CONF.before-spectrum)"
fi
echo "3/4 service"
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null 2>&1
systemctl restart "$UNIT"
echo "4/4 MPD restart"
restart_mpd
sleep 2
out=$(mpd_query outputs)
if echo "$out" | grep -q '^outputname: spectrum'; then
  echo "$out" | grep -A2 '^outputname: spectrum' | sed 's/^/    /'
  echo "OK: MPD lists the 'spectrum' output (it must say outputenabled: 0)."
else
  echo "MPD does not list the 'spectrum' output yet (restart pending?)."
fi
systemctl is-active "$UNIT" | sed 's/^/forwarder: /'
