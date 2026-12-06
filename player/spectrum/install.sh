#!/bin/bash
# Spectrum, Pi side: MPD's disabled fifo output "spectrum" + the forwarder service. Run as root, with NOTHING playing:
#   sudo player/spectrum/install.sh [--server-ip IP] [--no-restart] [--dry-run]
# --server-ip   only this client address may read the PCM stream (the OPPO USB Music server's address). One of --server-ip
#               or --any is required the first time; a re-run without either keeps the previous choice.
# --any         any client may read the PCM stream (the music being played, as 44.1 kHz audio): not recommended
# --no-restart  do not restart MPD now (the output exists after the next restart; the server then finds it)
# --dry-run     show what would be done, change nothing
# Re-running is safe. Undo: player/spectrum/rollback.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/common.sh"
SERVER_IP="" ANY=0 NO_RESTART=0 DRY=0
while [ $# -gt 0 ]; do
  case $1 in
    --server-ip) SERVER_IP=$2; shift 2;;
    --any) ANY=1; shift;;
    --no-restart) NO_RESTART=1; shift;;
    --dry-run) DRY=1; shift;;
    *) echo "unknown option $1"; exit 2;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)"; exit 1; }
[ -f "$MPD_CONF" ] || { echo "no $MPD_CONF"; exit 1; }
MPD_USER=$(mpd_user)
id "$MPD_USER" >/dev/null 2>&1 || { echo "MPD's user '$MPD_USER' does not exist"; exit 1; }
MPD_GROUP=$(id -gn "$MPD_USER")
FIFO_DIR=/var/lib/mpd
[ -d "$FIFO_DIR" ] || { echo "$FIFO_DIR does not exist (the fifo of the 'spectrum' output goes there)"; exit 1; }
runuser -u "$MPD_USER" -- test -w "$FIFO_DIR" || { echo "$FIFO_DIR is not writable by $MPD_USER (MPD could not create the fifo)"; exit 1; }
# who may read the stream: the choice of this run, else the one of the previous install, else refuse
if [ -n "$SERVER_IP" ]; then ARGS="--allow $SERVER_IP"
elif [ "$ANY" = 1 ]; then ARGS=""
elif [ -f "$ENV_FILE" ]; then ARGS=$(sed -n 's/^SPECTRUM_FORWARD_ARGS=//p' "$ENV_FILE")
else echo "give --server-ip <address of the OPPO USB Music server> (or --any to let every client read the stream)"; exit 1
fi
if [ "$DRY" = 1 ]; then
  echo "MPD user: $MPD_USER; stream readers: ${ARGS:-ANY (no allow-list)}"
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
echo "SPECTRUM_FORWARD_ARGS=$ARGS" > "$ENV_FILE"
sed -e "s/@MPD_USER@/$MPD_USER/" -e "s/@MPD_GROUP@/$MPD_GROUP/" "$HERE/oppo-spectrum-forward.service" > "/etc/systemd/system/$UNIT"
chmod 644 "/etc/systemd/system/$UNIT"
if [ -n "$ARGS" ]; then echo "    the stream is served to: ${ARGS#--allow }"; else echo "    WARNING: no allow-list: any client on the network may read the stream"; fi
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
if ! restart_mpd; then
  if [ -f "$MPD_CONF.before-spectrum" ]; then
    echo "MPD did not come back with the new config: restoring $MPD_CONF.before-spectrum and restarting MPD again"
    cp -a "$MPD_CONF.before-spectrum" "$MPD_CONF"
    NO_RESTART=0
    restart_mpd || echo "MPD still does not answer: check 'journalctl -u mpd -n 50'"
    systemctl disable --now "$UNIT" 2>/dev/null || true
    echo "Config restored, forwarder stopped. Nothing of the spectrum is active."
  fi
  exit 1
fi
sleep 2
out=$(mpd_query outputs)
if echo "$out" | grep -q '^outputname: spectrum'; then
  echo "$out" | grep -A2 '^outputname: spectrum' | sed 's/^/    /'
  echo "OK: MPD lists the 'spectrum' output (it must say outputenabled: 0)."
else
  echo "MPD does not list the 'spectrum' output yet (restart pending?)."
fi
systemctl is-active "$UNIT" | sed 's/^/forwarder: /'
