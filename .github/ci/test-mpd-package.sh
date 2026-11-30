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
/usr/local/bin/mpd /tmp/m/mpd.conf
sleep 2
echo "running: $(mpc version)"
mpc update --wait >/dev/null && echo "database update: ok"
/usr/local/bin/mpd --kill /tmp/m/mpd.conf
echo TEST-OK
