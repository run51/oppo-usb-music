#!/bin/sh
# The Synology package, without a Synology: built, opened, its files checked, then its scripts run as DSM would
# (install with the wizard's answer, start, status, stop) on the Python found here; the app must answer.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
W=$(mktemp -d); trap 'sh "$W/x/scripts/start-stop-status" stop >/dev/null 2>&1 || true; rm -rf "$W"' EXIT
SPK=$(sh "$ROOT/synology/build-spk.sh" "$W/out" | sed 's/ (DSM.*//')
echo "built $SPK"
mkdir -p "$W/x" "$W/target" "$W/var" "$W/music/Music"
tar -xf "$SPK" -C "$W/x"
for f in INFO package.tgz scripts/start-stop-status scripts/postinst conf/privilege conf/resource \
         WIZARD_UIFILES/install_uifile WIZARD_UIFILES/install_uifile_fre PACKAGE_ICON.PNG PACKAGE_ICON_256.PNG; do
    [ -e "$W/x/$f" ] || { echo "missing in the package: $f"; exit 1; }
done
for f in conf/privilege conf/resource WIZARD_UIFILES/install_uifile WIZARD_UIFILES/install_uifile_fre; do
    python3 -m json.tool "$W/x/$f" >/dev/null || { echo "not JSON: $f"; exit 1; }
done
grep -q '^version="[0-9]*\.[0-9]*\.[0-9]*-[0-9]*"$' "$W/x/INFO" || { echo "INFO: bad version"; exit 1; }
[ "$(md5sum "$W/x/package.tgz" | cut -d' ' -f1)" = "$(sed -n 's/^checksum="\(.*\)"$/\1/p' "$W/x/INFO")" ] \
    || { echo "INFO: checksum of package.tgz differs"; exit 1; }
for f in "$W/x/scripts/"*; do sh -n "$f"; done
tar -xzf "$W/x/package.tgz" -C "$W/target"
[ -f "$W/target/app/server.py" ] && [ -f "$W/target/app/player/install.sh" ] && [ -f "$W/target/port_conf/oppo-usb-music.sc" ] \
    || { echo "package.tgz: the app, the player or the port file missing"; exit 1; }

export SYNOPKG_PKGDEST="$W/target" SYNOPKG_PKGVAR="$W/var" SYNOPKG_TEMP_LOGFILE="$W/msg" OUM_PORT="${TEST_PORT:-18098}" \
       PUSH_PORT=14360 OPPO_HOST=192.0.2.1 PI_HOST=192.0.2.2
S="$W/x/scripts"
# a music folder it may not read: the Package Center says what to do
wizard_music_dir=/nonexistent/music sh "$S/postinst"
grep -q "System internal user" "$W/msg" || { echo "no message for an unreadable music folder"; cat "$W/msg"; exit 1; }
: >"$W/msg"
wizard_music_dir="$W/music" sh "$S/postinst"
[ ! -s "$W/msg" ] || { echo "a message for a readable music folder:"; cat "$W/msg"; exit 1; }
sh "$S/postupgrade"
grep -qx "OUM_MUSIC=$W/music" "$W/var/settings" || { echo "the wizard's answer not kept at the upgrade"; exit 1; }

sh "$S/start-stop-status" start || { echo "the start failed"; cat "$W/msg" "$W/var/oppo-usb-music.log"; exit 1; }
sh "$S/start-stop-status" status || { echo "not running after the start"; cat "$W/var/oppo-usb-music.log"; exit 1; }
i=0; until curl -fs -o /dev/null "http://127.0.0.1:$OUM_PORT/api/library"; do
    i=$((i + 1)); [ "$i" -lt 30 ] || { echo "the app does not answer"; cat "$W/var/oppo-usb-music.log"; exit 1; }
    sleep 1
done
curl -fs "http://127.0.0.1:$OUM_PORT/api/library" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["error"] is None, d["error"]'
sh "$S/start-stop-status" stop
st=0; sh "$S/start-stop-status" status || st=$?
[ "$st" = 3 ] || { echo "status after the stop: $st (3 expected)"; exit 1; }
! curl -fs -o /dev/null "http://127.0.0.1:$OUM_PORT/" || { echo "the app still answers after the stop"; exit 1; }
[ -d "$W/var/data" ] || { echo "no data folder"; exit 1; }
echo "Synology package: OK"
