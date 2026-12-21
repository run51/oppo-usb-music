#!/bin/sh
# CI: runs install.sh in a clean Debian, all options on, with the package just built served over HTTP the way the
# "mpd-packages" release serves it. Checks that MPD came from the package (downloaded, checked, right build id).
#   sh test-installer.sh <release> <arch>      (the repository in /src, the packages in /out)
set -eu
REL=$1 ARCH=$2
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends python3 ca-certificates >/dev/null
mkdir -p /srv/pkg
cp "/out/mpd-sacd-oppo_${REL}_${ARCH}.deb" /srv/pkg/
(cd /srv/pkg && sha256sum ./*.deb | sed 's# \./# #' >SHA256SUMS)
python3 -m http.server -d /srv/pkg 8000 >/dev/null 2>&1 &
printf '#!/bin/sh\nexit 0\n' >/usr/local/sbin/systemctl && chmod 755 /usr/local/sbin/systemctl   # no systemd here
sleep 1
MPD_PKG_URL=http://127.0.0.1:8000 /src/player/install.sh --server http://127.0.0.1:9 \
  --music nfs://127.0.0.1/music --airplay --spotify --upnp --yes
LOG=/var/log/oppo-usb-music-install.log
grep -q "installed: Music Player Daemon" "$LOG" || { echo "MPD did not come from the package"; exit 1; }
if grep -q "building it here" "$LOG"; then echo "MPD was built instead"; exit 1; fi
dpkg-query -W -f='mpd-sacd-oppo ${Version}\n' mpd-sacd-oppo
for b in /usr/local/bin/mpd /usr/local/bin/camilladsp /usr/bin/shairport-sync /usr/bin/librespot /usr/bin/upmpdcli; do
  [ -x "$b" ] || { echo "missing: $b"; exit 1; }
done
# an update (install.sh run again) must keep the live-spectrum output that player/spectrum/install.sh added to mpd.conf
{ echo; cat /src/player/spectrum/mpd-spectrum.conf; } >>/usr/local/etc/mpd.conf
MPD_PKG_URL=http://127.0.0.1:8000 /src/player/install.sh --server http://127.0.0.1:9 \
  --music nfs://127.0.0.1/music --airplay --spotify --upnp --yes
grep -q 'name[[:space:]]*"spectrum"' /usr/local/etc/mpd.conf || { echo "an update removed the spectrum output of mpd.conf"; exit 1; }
[ "$(grep -c '^# >>> oppo-spectrum' /usr/local/etc/mpd.conf)" = 1 ] || { echo "the spectrum block is there more than once"; exit 1; }
echo INSTALLER-OK
