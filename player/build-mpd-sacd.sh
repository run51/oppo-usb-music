#!/bin/sh
# Builds and installs MPD with Maxim Anisiutkin's SACD ISO / DVD-Audio ISO decoders (https://github.com/manisiutkin/MPD)
# and OPPO USB Music's channel-layout patch (mpd-oppo.patch, next to this script) into /usr/local.
# About 30-60 min on a Raspberry Pi 4. As root (install.sh), or as a user with sudo for the install. MPD_SRC: where the
# sources go (default ~/MPD-sacd); DESTDIR: install there instead of / (mpd-deb.sh); JOBS: parallel jobs (default 3).
# The build dependencies are listed in mpd-build-deps.txt.
#   sh build-mpd-sacd.sh > build-mpd-sacd.log 2>&1      # ends with BUILD-OK or BUILD-FAILED
set -e
trap 'echo BUILD-FAILED' EXIT
HERE=$(cd "$(dirname "$0")" && pwd)
SRC="${MPD_SRC:-$HOME/MPD-sacd}"
REV="4dd6e883d69c1b23950a6c2baef6ba4fd831c822"          # the revision tested with the patch (28/11/2026)
[ -d "$SRC" ] || git clone https://github.com/manisiutkin/MPD.git "$SRC"
cd "$SRC"
git checkout -q "$REV"
git checkout -q -- src
git apply "$HERE/mpd-oppo.patch"
echo "source: $(git log -1 --format='%h %cd %s') + mpd-oppo.patch"
rm -rf build-oppo
meson setup build-oppo --buildtype=release -Db_ndebug=true \
  -Dsacdiso=true -Ddvdaiso=true -Ddsd=true \
  -Ddocumentation=disabled -Dtest=false \
  -Dsystemd=enabled -Dalsa=enabled -Dnfs=enabled -Dcurl=enabled \
  -Dpulse=disabled -Dpipewire=disabled -Djack=disabled
ninja -C build-oppo -j"${JOBS:-3}"
$( [ "$(id -u)" = 0 ] || echo sudo ) ninja -C build-oppo install
"${DESTDIR:-}/usr/local/bin/mpd" --version | grep -q sacdiso || { echo "sacdiso decoder missing"; exit 1; }
trap - EXIT
echo BUILD-OK
