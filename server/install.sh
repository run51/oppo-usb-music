#!/bin/sh
# Installs or updates OPPO Music on Unraid (run in the Unraid terminal):
#   - copies the app files into /mnt/user/appdata/oppo-music/app
#   - adds the "oppo-music" Docker template (Docker → Add Container → Template)
# Usage: sh install.sh [base URL of the music folder]
set -e
BASE="${1:-https://raw.githubusercontent.com/run51/oppo-music/main}"
ROOT=/mnt/user/appdata/oppo-music
mkdir -p "$ROOT/app" "$ROOT/data"
mkdir -p "$ROOT/app/fonts"
for f in server.py index.html manifest.webmanifest icon.png \
         fonts/inter-latin.woff2 fonts/inter-latin-ext.woff2 fonts/inter-tight-latin.woff2 fonts/inter-tight-latin-ext.woff2 \
         fonts/plex-mono-500-latin.woff2 fonts/plex-mono-500-latin-ext.woff2; do
  wget -q -O "$ROOT/app/$f.part" "$BASE/$f"
  mv "$ROOT/app/$f.part" "$ROOT/app/$f"
done
TEMPLATES=/boot/config/plugins/dockerMan/templates-user
if [ ! -f "$TEMPLATES/my-oppo-music.xml" ]; then
  mkdir -p "$TEMPLATES"
  wget -q -O "$TEMPLATES/my-oppo-music.xml" "$BASE/unraid/oppo-music.xml"
  echo "Template added: Docker → Add Container → Template \"oppo-music\" → fill in the settings → Apply."
else
  echo "App files updated. Restart the oppo-music container to apply."
fi
