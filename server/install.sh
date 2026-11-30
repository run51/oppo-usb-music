#!/bin/sh
# Installs or updates OPPO USB Music on Unraid (run in the Unraid terminal):
#   - copies the app (server/) and the USB player's files (player/: the app's assistant sends them to the player)
#     into /mnt/user/appdata/oppo-usb-music/app
#   - adds the "oppo-usb-music" Docker template (Docker → Add Container → Template)
# Usage: sh install.sh [archive URL]     (default: the latest release, else the main branch)
# Later updates are done from the app itself (Settings > Updates).
set -e
REPO=run51/oppo-usb-music
ROOT=/mnt/user/appdata/oppo-usb-music
URL=$1
if [ -z "$URL" ]; then
  URL=$(wget -q -O - "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null \
        | sed -n 's/^ *"tarball_url": *"\([^"]*\)".*/\1/p' | head -1)
  [ -n "$URL" ] || URL="https://github.com/$REPO/archive/refs/heads/main.tar.gz"
fi
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
echo "Downloading $URL"
wget -q -O "$TMP/app.tar.gz" "$URL"
tar -xzf "$TMP/app.tar.gz" -C "$TMP"
TOP=$(find "$TMP" -mindepth 1 -maxdepth 1 -type d | head -1)
[ -f "$TOP/server/server.py" ] && [ -f "$TOP/player/install.sh" ] || { echo "not an OPPO USB Music archive: $URL"; exit 1; }
mkdir -p "$ROOT/app" "$ROOT/data"
cp -r "$TOP/server/." "$ROOT/app/"
rm -rf "$ROOT/app/player"
cp -r "$TOP/player" "$ROOT/app/player"
echo "App files: $(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$ROOT/app/server.py") in $ROOT/app"
TEMPLATES=/boot/config/plugins/dockerMan/templates-user
if [ ! -f "$TEMPLATES/my-oppo-usb-music.xml" ]; then
  mkdir -p "$TEMPLATES"
  cp "$TOP/server/unraid/oppo-usb-music.xml" "$TEMPLATES/my-oppo-usb-music.xml"
  echo "Template added: Docker → Add Container → Template \"oppo-usb-music\" → fill in the settings → Apply."
else
  echo "Restart the oppo-usb-music container to apply."
fi
