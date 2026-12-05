# USB player assistant

Run 47530261007, commit 056be66eb72c950ec3622313118a1d005fb68ba9, 2026-12-05 14:25 UTC

```
Unable to find image 'python:3.13-alpine' locally
3.13-alpine: Pulling from library/python
881fc932939e: Pulling fs layer
ce6949f6b532: Pulling fs layer
f9abc654947e: Pulling fs layer
17af2db0edc9: Pulling fs layer
ce6949f6b532: Verifying Checksum
ce6949f6b532: Download complete
f9abc654947e: Verifying Checksum
f9abc654947e: Download complete
881fc932939e: Download complete
881fc932939e: Pull complete
ce6949f6b532: Pull complete
17af2db0edc9: Verifying Checksum
17af2db0edc9: Download complete
f9abc654947e: Pull complete
17af2db0edc9: Pull complete
Digest: sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e
Status: Downloaded newer image for python:3.13-alpine
network 172.18.0.0/24, fake Pi 172.18.0.3
== 1. scan
  172.18.0.3 fakepi ssh=True Debian
  172.18.0.1 ip-172-18-0-1 ssh=True Ubuntu
== 2. connect (user pi, password)
  phase: ready | error: None 
  check: {'id': 'system', 'ok': True, 'model': 'raspberrypi', 'os': 'Debian GNU/Linux 13 (trixie)', 'arch': 'amd64', 'why': None}
  check: {'id': 'dac', 'ok': False, 'name': '', 'warn': True}
  check: {'id': 'admin', 'ok': True, 'why': None}
== 3. install
  phase: done | error: None 
  check: {'id': 'system', 'ok': True, 'model': 'raspberrypi', 'os': 'Debian GNU/Linux 13 (trixie)', 'arch': 'amd64', 'why': None}
  check: {'id': 'dac', 'ok': False, 'name': '', 'warn': True}
  check: {'id': 'admin', 'ok': True, 'why': None}
  steps: ['check', 'packages', 'share', 'mpd', 'agent', 'dsp', 'airplay', 'start', 'done'] | done: ['check', 'packages', 'share', 'mpd', 'agent', 'dsp', 'airplay', 'start', 'done'] | times: {'check': 0, 'packages': 7, 'share': 0, 'mpd': 12, 'agent': 0, 'dsp': 1, 'airplay': 2, 'start': 3, 'done': 0}
-- on the fake Pi
mpd-sacd-oppo 0.25+oppo.11bb8bf685~trixie
version: 1.0.29-beta
# OPPO USB Music: the options of the last install (install.sh --reuse)
SERVER=http://server:8098
MUSIC=nfs://192.0.2.1/music
SMB_USER=''
NAME=CI\ player
AIRPLAY=1
SPOTIFY=0
UPNP=0
ROON=0
DSP=1
1
3:   Debian GNU/Linux 13 (trixie), amd64
pi_host saved: 172.18.0.3
player: {'version': '1.0.29-beta', 'host': '172.18.0.3', 'installed_by_app': True, 'key': True, 'behind': False, 'options': {'airplay': True, 'spotify': False, 'upnp': False, 'roon': False, 'name': 'CI player'}}
== 4. update with the app's key (install.sh --reuse)
  phase: done | error: None 
  check: {'id': 'system', 'ok': True, 'model': 'raspberrypi', 'os': 'Debian GNU/Linux 13 (trixie)', 'arch': 'amd64', 'why': None}
  check: {'id': 'dac', 'ok': False, 'name': '', 'warn': True}
  check: {'id': 'admin', 'ok': True, 'why': None}
  steps: ['check', 'packages', 'share', 'mpd', 'agent', 'dsp', 'airplay', 'start', 'done'] | done: ['check', 'packages', 'share', 'mpd', 'agent', 'dsp', 'airplay', 'start', 'done'] | times: {'check': 0, 'packages': 1, 'share': 0, 'mpd': 0, 'agent': 0, 'dsp': 0, 'airplay': 1, 'start': 3, 'done': 0}
  | == The agent (port 8095)
  | == CamillaDSP 4.1.3 and its ALSA plugin
  |    CamillaDSP 4.1.3 (05e9cfc)
  |    plugin in /usr/lib/x86_64-linux-gnu/alsa-lib, ALSA device "camilladsp"
  | == AirPlay (shairport-sync)
  |    raspotify: off
  |    upmpdcli: off
  | == Starting
  |    MPD: running (?)
  |    ! the agent does not answer: journalctl -u oppo-pi-agent
  | == Done
  |    OPPO USB Music finds this player by itself (Settings > USB player); its address: raspberrypi.local or 172.18.0.3.
  |    The libraries you tick there are linked into MPD's music folder by the agent and indexed by themselves.
  |    ! something did not start: see above and /var/log/oppo-usb-music-install.log
  |    USB player 1.0.29-beta
---- Sat Dec  5 14:24:59 UTC 2026 install.sh --reuse --yes
ASSISTANT-OK
```
