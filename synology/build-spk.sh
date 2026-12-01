#!/bin/sh
# Builds the Synology package (DSM 7, Python 3.11 from SynoCommunity): the app of this repository (server/ and player/) in it.
#   sh synology/build-spk.sh [OUT]        ->  OUT/oppo-usb-music-<version>.spk  (default OUT: ./out)
# Its version for DSM: 1.0.4-beta -> 1.0.4-0010, 1.0.4 -> 1.0.4-1000 (a release comes after its betas).
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "${1:-out}"; OUT=$(cd "${1:-out}" && pwd)
V=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$ROOT/server/server.py")
case "$V" in *-*) SPKV="${V%%-*}-0010" ;; *) SPKV="$V-1000" ;; esac
STAGE=$(mktemp -d); trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/pkg/app" "$STAGE/spk"
cp -r "$ROOT/server/." "$STAGE/pkg/app/"
rm -rf "$STAGE/pkg/app/player"; cp -r "$ROOT/player" "$STAGE/pkg/app/player"
find "$STAGE/pkg/app" -name __pycache__ -prune -exec rm -rf {} +
cp -a "$ROOT/synology/package/port_conf" "$STAGE/pkg/"
(cd "$STAGE/pkg" && tar -czf "$STAGE/spk/package.tgz" --owner=0 --group=0 .)
SUM=$(md5sum "$STAGE/spk/package.tgz" | cut -d' ' -f1)
sed -e "s/__VERSION__/$SPKV/" -e "s/__CHECKSUM__/$SUM/" -e "s/__PORT__/8098/" "$ROOT/synology/INFO.tmpl" >"$STAGE/spk/INFO"
cp -r "$ROOT/synology/scripts" "$ROOT/synology/conf" "$ROOT/synology/WIZARD_UIFILES" "$STAGE/spk/"
cp "$ROOT/synology/PACKAGE_ICON.PNG" "$ROOT/synology/PACKAGE_ICON_256.PNG" "$ROOT/LICENSE" "$STAGE/spk/"
chmod 755 "$STAGE/spk/scripts/"*; chmod 644 "$STAGE/spk/scripts/common"
(cd "$STAGE/spk" && tar -cf "$OUT/oppo-usb-music-$V.spk" --owner=0 --group=0 \
    INFO package.tgz scripts conf WIZARD_UIFILES PACKAGE_ICON.PNG PACKAGE_ICON_256.PNG LICENSE)
echo "$OUT/oppo-usb-music-$V.spk (DSM version $SPKV)"
