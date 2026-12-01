#!/bin/sh
# CI: installs an MPD package in a clean Debian, from the package's own dependencies, and checks that it runs.
#   sh test-mpd-package.sh /path/to/mpd-sacd-oppo_<release>_<arch>.deb
set -eu
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends "$1" mpc >/dev/null
dpkg-query -W -f='installed: ${Package} ${Version}, ${Installed-Size} kB\n' mpd-sacd-oppo
if ldd /usr/local/bin/mpd | grep 'not found'; then echo "missing libraries"; exit 1; fi
/usr/local/bin/mpd --version >/tmp/version
head -1 /tmp/version
for p in sacdiso dvdaiso dsdiff dsf flac ffmpeg alsa; do
  grep -qw "$p" /tmp/version || { cat /tmp/version; echo "missing plugin: $p"; exit 1; }
done
echo "plugins: sacdiso dvdaiso dsdiff dsf flac ffmpeg alsa"
mkdir -p /tmp/m/music /tmp/m/playlists
cat >/tmp/m/mpd.conf <<'CONF'
music_directory    "/tmp/m/music"
playlist_directory "/tmp/m/playlists"
db_file            "/tmp/m/db"
state_file         "/tmp/m/state"
pid_file           "/tmp/m/pid"
bind_to_address    "127.0.0.1"
audio_output {
    type "null"
    name "null"
}
CONF
# in the foreground, so that its way out is seen: MPD aborted at every stop (2026-12-01, a null path in the disc
# image decoders' finish()), which "mpd --kill" did not show
/usr/local/bin/mpd --no-daemon --stderr /tmp/m/mpd.conf >/tmp/m/log 2>&1 &
MPD_PID=$!
sleep 2
echo "running: $(mpc version)"
mpc update --wait >/dev/null && echo "database update: ok"
kill -TERM "$MPD_PID"
code=0; wait "$MPD_PID" || code=$?
if [ "$code" != 0 ] || grep -q "terminate called" /tmp/m/log; then
  tail -5 /tmp/m/log; echo "MPD did not stop cleanly (exit $code)"
  # where: the same MPD with its symbols, under gdb, stopped the same way; the throw that ends it is shown
  UNSTRIPPED="${1%.deb}.mpd-unstripped"
  if [ -x "$UNSTRIPPED" ]; then
    apt-get install -y -qq --no-install-recommends gdb >/dev/null 2>&1
    gdb -batch -ex 'handle SIGTERM nostop noprint pass' -ex 'catch throw std::logic_error' -ex run -ex bt \
      --args "$UNSTRIPPED" --no-daemon --stderr /tmp/m/mpd.conf >/tmp/m/gdb.log 2>&1 &
    GDB_PID=$!
    sleep 8
    pkill -TERM -x "$(basename "$UNSTRIPPED" | cut -c1-15)" || true
    wait "$GDB_PID" || true
    echo "== backtrace"; grep -A40 -m1 "Catchpoint" /tmp/m/gdb.log || tail -40 /tmp/m/gdb.log
  fi
  exit 1
fi
echo "clean stop: ok"
echo TEST-OK
