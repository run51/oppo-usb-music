#!/bin/sh
# Builds the MPD package (mpd-sacd-oppo_<release>_<arch>.deb) for this Debian release and architecture, into OUT
# (default ./out). As root, on a clean Debian 12/13 or Raspberry Pi OS (a container is fine): it installs the build
# dependencies. GitHub Actions runs it for each release and architecture (.github/workflows/mpd-packages.yml).
#   sh player/mpd-deb.sh [OUT]
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "${1:-out}"; OUT=$(cd "${1:-out}" && pwd)
CODENAME=$(. /etc/os-release; echo "$VERSION_CODENAME")
ARCH=$(dpkg --print-architecture)
NAME="mpd-sacd-oppo_${CODENAME}_${ARCH}"
ID=$(sh "$HERE/mpd-pkg-id.sh")
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends ca-certificates dpkg-dev binutils file \
  $(grep -v '^#' "$HERE/mpd-build-deps.txt") >/dev/null
# MPD 0.25 needs meson 1.2 or later (Debian 12 has 1.0)
if ! meson --version | awk -F. '{exit !($1 > 1 || ($1 == 1 && $2 >= 2))}'; then
  apt-get install -y -qq --no-install-recommends python3-pip >/dev/null
  pip3 install -q --break-system-packages 'meson>=1.2'
  hash -r
fi
echo "meson $(meson --version), $(g++ --version | head -1)"

WORK=$(mktemp -d)
STAGE=$WORK/stage PKG=$WORK/pkg
MPD_SRC=$WORK/MPD-sacd DESTDIR=$STAGE JOBS=$(nproc) sh "$HERE/build-mpd-sacd.sh"

install -d "$PKG/DEBIAN" "$PKG/usr/local/bin"
install -m 755 "$STAGE/usr/local/bin/mpd" "$PKG/usr/local/bin/mpd"
strip --strip-unneeded "$PKG/usr/local/bin/mpd"
MPD_VER=$("$PKG/usr/local/bin/mpd" --version | sed -n '1s/^Music Player Daemon \([0-9.]*\).*/\1/p')
VERSION="${MPD_VER}+oppo.${ID}~${CODENAME}"
REV=$(sed -n 's/^REV="\([0-9a-f]\{10\}\).*/\1/p' "$HERE/build-mpd-sacd.sh")

# runtime dependencies, from the libraries the binary links
mkdir -p "$WORK/shlibs/debian"
printf 'Source: mpd-sacd-oppo\n\nPackage: mpd-sacd-oppo\nArchitecture: any\n' >"$WORK/shlibs/debian/control"
DEPENDS=$(cd "$WORK/shlibs" && dpkg-shlibdeps -O "$PKG/usr/local/bin/mpd" 2>/dev/null | sed -n 's/^shlibs:Depends=//p')
[ -n "$DEPENDS" ] || { echo "no dependencies found"; exit 1; }

cat >"$PKG/DEBIAN/control" <<CONTROL
Package: mpd-sacd-oppo
Version: $VERSION
Architecture: $ARCH
Maintainer: OPPO USB Music <noreply@github.com>
Installed-Size: $(du -sk "$PKG/usr" | cut -f1)
Depends: $DEPENDS
Section: sound
Priority: optional
Homepage: https://github.com/run51/oppo-usb-music
Description: Music Player Daemon with SACD and DVD-Audio disc images (OPPO USB Music build)
 MPD from Maxim Anisiutkin's SACD branch (revision $REV), with OPPO USB Music's
 channel-layout patch, for the OPPO UDP-205's multichannel USB DAC: SACD ISO
 (stereo and multichannel areas, DST), DVD-Audio ISO, native DSD.
 .
 Only /usr/local/bin/mpd: OPPO USB Music's installer adds the configuration and
 the service.
CONTROL
dpkg-deb --build --root-owner-group -Zxz "$PKG" "$OUT/$NAME.deb" >/dev/null
{
  echo "package:  $NAME.deb"
  echo "version:  $VERSION"
  echo "sha256:   $(sha256sum "$OUT/$NAME.deb" | cut -d' ' -f1)"
  echo "size:     $(du -k "$OUT/$NAME.deb" | cut -f1) kB"
  echo "built on: Debian $CODENAME $ARCH, meson $(meson --version), $(g++ --version | head -1)"
  echo "depends:  $DEPENDS"
} >"$OUT/$NAME.txt"
cat "$OUT/$NAME.txt"
rm -rf "$WORK"
echo PACKAGE-OK
