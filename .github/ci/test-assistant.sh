#!/bin/bash
# CI: the settings page's assistant installs a USB player over SSH, then updates it with the app's own key.
# A fake Pi (.github/ci/fakepi), the server in its usual container (python:3.13-alpine) and the MPD packages served the
# way the release serves them, on one Docker network. Driven through the assistant's API, as the page does.
#   bash .github/ci/test-assistant.sh        (the MPD packages in ./pkgs)
set -euo pipefail
OUT=$PWD/assistant-out
mkdir -p "$OUT/music/Music"
(cd pkgs && sha256sum ./*.deb | sed 's# \./# #' >SHA256SUMS)
docker network create oumnet >/dev/null
docker build -q -t oum-fakepi .github/ci/fakepi >/dev/null
docker run -d --name pkgs --network oumnet -v "$PWD/pkgs:/srv:ro" python:3.13-alpine python -m http.server -d /srv 8000 >/dev/null
docker run -d --name fakepi --hostname raspberrypi --network oumnet oum-fakepi >/dev/null
PREFIX=$(docker network inspect oumnet -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' | sed 's#\.[0-9]*/.*##')
PI_IP=$(docker inspect fakepi -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
docker run -d --name server --network oumnet -p 8098:8098 -v "$PWD:/repo:ro" -v "$OUT/music:/music:ro" \
  -e DATA_DIR=/data -e MUSIC_ROOT=/music -e PUSH_PORT=0 -e OPPO_HOST=192.0.2.1 -e SCAN_PREFIXES="$PREFIX" \
  -e MPD_PKG_URL=http://pkgs:8000 python:3.13-alpine python /repo/server/server.py >/dev/null
echo "network $PREFIX.0/24, fake Pi $PI_IP"

api() { if [ -n "${2:-}" ]; then curl -sf -m 60 -X POST -H 'Content-Type: application/json' -d "$2" "http://127.0.0.1:8098/api/$1";
        else curl -sf -m 30 "http://127.0.0.1:8098/api/$1"; fi; }
get() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1]))' "$1"; }
wait_idle() {   # until the assistant is not busy (the server restarts after an install: not answering = busy)
  local i ph
  for i in $(seq 1 "$1"); do
    ph=$(api player/setup 2>/dev/null | get "d['phase']" 2>/dev/null || echo restarting)
    case "$ph" in scanning|connecting|probing|installing|updating|restarting) sleep 5 ;; *) echo "$ph"; return ;; esac
  done
  echo timeout
}
show() { api player/setup | python3 -c '
import json,sys; d=json.load(sys.stdin)
print("  phase:", d["phase"], "| error:", d.get("error"), d.get("message") or "")
for c in d.get("checks") or []: print("  check:", c)
if d.get("steps"): print("  steps:", d.get("steps"), "| done:", d.get("done_steps"), "| times:", d.get("step_times"))
for l in (d.get("log") or [])[-15:]: print("  |", l)'; }

for i in $(seq 1 30); do api settings >/dev/null 2>&1 && break; sleep 2; done
echo "== 1. scan"
api player/scan '{}' >/dev/null
[ "$(wait_idle 30)" = scanned ] || { show; exit 1; }
api player/setup | get "'\n'.join('  %s %s ssh=%s %s' % (x['ip'], x['name'], x['ssh'], x['system']) for x in d['devices'])"
api player/setup | get "'$PI_IP' in [x['ip'] for x in d['devices'] if x['ssh']]" | grep -qx True || { echo "the fake Pi was not found"; exit 1; }

echo "== 2. connect (user pi, password)"
api player/connect "{\"host\":\"$PI_IP\",\"user\":\"pi\",\"password\":\"raspberry-test\"}" >/dev/null
PH=$(wait_idle 60); show
[ "$PH" = ready ] || exit 1

echo "== 3. install"
api player/install '{"music":"nfs://192.0.2.1/music","name":"CI player","airplay":true,"spotify":false,"upnp":false,"updates":true,"server":"http://server:8098"}' >/dev/null
PH=$(wait_idle 360); show
[ "$PH" = done ] || exit 1
echo "-- on the fake Pi"
docker exec fakepi sh -c 'dpkg-query -W -f="mpd-sacd-oppo \${Version}\n" mpd-sacd-oppo; echo "version: $(cat /etc/oppo-usb-music/version)";
  cat /etc/oppo-usb-music/install.conf; grep -c oppo-usb-music /root/.ssh/authorized_keys; grep "^name" /etc/shairport-sync.conf || true; grep -n "@@\|x " /var/log/oppo-usb-music-install.log | tail -5 || true'
docker exec fakepi grep -q "installed: Music Player Daemon" /var/log/oppo-usb-music-install.log || { echo "MPD did not come from the package"; exit 1; }
# the server saves the player's address and restarts a second after the install: wait for it
for i in $(seq 1 30); do [ "$(api settings 2>/dev/null | get "d['settings']['pi_host']" 2>/dev/null)" = "$PI_IP" ] && break; sleep 2; done
api settings | get "'pi_host saved: ' + d['settings']['pi_host']"
api settings | get "d['settings']['pi_host']" | grep -qx "$PI_IP" || { echo "pi_host not saved"; exit 1; }
api updates | get "'player: ' + str(d['player'])"
api updates | get "d['player']['key']" | grep -qx True || { echo "no key for updates"; exit 1; }

echo "== 4. update with the app's key (install.sh --reuse)"
api player/update '{}' >/dev/null
PH=$(wait_idle 240); show
[ "$PH" = done ] || exit 1
docker exec fakepi grep "install.sh --reuse" /var/log/oppo-usb-music-install.log || { echo "the update did not run install.sh --reuse"; exit 1; }
docker logs server >"$OUT/server.log" 2>&1 || true
docker exec fakepi cat /var/log/oppo-usb-music-install.log >"$OUT/player-install.log" 2>&1 || true
echo ASSISTANT-OK
