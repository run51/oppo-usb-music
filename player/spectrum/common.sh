# Shared by install.sh and rollback.sh (sourced). Run as root on the Pi.
MPD_CONF=${MPD_CONF:-/usr/local/etc/mpd.conf}
UNIT=oppo-spectrum-forward.service
BIN_DIR=/usr/local/lib/oppo-spectrum
ENV_FILE=/etc/oppo-usb-music/spectrum-forward.env
MARK_BEGIN="# >>> oppo-spectrum"
MARK_END="# <<< oppo-spectrum"

mpd_query() {   # prints MPD's answer to one command (port 6600), "" when it does not answer
  python3 - "$1" <<'PY'
import socket, sys
try:
    s = socket.create_connection(("127.0.0.1", 6600), timeout=3)
    f = s.makefile("rw", encoding="utf-8", newline="\n")
    f.readline()
    f.write(sys.argv[1] + "\nclose\n"); f.flush()
    print(f.read(), end="")
except OSError:
    pass
PY
}

# Nothing may play before MPD restarts: MPD's state, and any ALSA playback stream (AirPlay, Roon, Spotify, Tidal...).
nothing_plays() {
  if mpd_query status | grep -q '^state: play'; then echo "MPD is playing"; return 1; fi
  if grep -qs RUNNING /proc/asound/card*/pcm*p/sub*/status 2>/dev/null; then echo "an ALSA playback stream is running"; return 1; fi
  return 0
}

restart_mpd() {
  if [ "${NO_RESTART:-0}" = 1 ]; then echo "MPD NOT restarted (--no-restart): the change takes effect at its next restart."; return 0; fi
  if ! why=$(nothing_plays); then echo "refusing to restart MPD: $why. Stop it and run again (or use --no-restart)."; return 1; fi
  systemctl restart mpd
  for _ in $(seq 1 30); do mpd_query status | grep -q '^state:' && return 0; sleep 1; done
  echo "MPD did not answer within 30 s after the restart: check 'journalctl -u mpd -n 50'"; return 1
}

# MPD's real user (the unit says it) and group; falls back to 'mpd'.
mpd_user() {
  u=$(systemctl show -p User --value mpd 2>/dev/null || true)
  echo "${u:-mpd}"
}
