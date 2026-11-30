#!/bin/sh
# Installs or updates OPPO USB Music on Unraid (run in the Unraid terminal):
#   - copies the app files into /mnt/user/appdata/oppo-usb-music/app
#   - adds the "oppo-usb-music" Docker template (Docker → Add Container → Template)
# Usage: sh install.sh [base URL of the music folder]
set -e
BASE="${1:-https://raw.githubusercontent.com/run51/oppo-usb-music/main/server}"
ROOT=/mnt/user/appdata/oppo-usb-music
mkdir -p "$ROOT/app" "$ROOT/data"
mkdir -p "$ROOT/app/fonts"
for f in server.py index.html manifest.webmanifest icon.png \
         fonts/inter-latin.woff2 fonts/inter-latin-ext.woff2 fonts/inter-tight-latin.woff2 fonts/inter-tight-latin-ext.woff2 \
         fonts/plex-mono-500-latin.woff2 fonts/plex-mono-500-latin-ext.woff2; do
  wget -q -O "$ROOT/app/$f.part" "$BASE/$f"
  mv "$ROOT/app/$f.part" "$ROOT/app/$f"
done
TEMPLATES=/boot/config/plugins/dockerMan/templates-user
if [ ! -f "$TEMPLATES/my-oppo-usb-music.xml" ]; then
  mkdir -p "$TEMPLATES"
  wget -q -O "$TEMPLATES/my-oppo-usb-music.xml" "$BASE/unraid/oppo-usb-music.xml"
  echo "Template added: Docker → Add Container → Template \"oppo-usb-music\" → fill in the settings → Apply."
else
  echo "App files updated. Restart the oppo-usb-music container to apply."
fi
