# USB player assistant

Run 49106754857, commit 9940fc58a96fd930aa67f7b612a4728907a84a57, 2026-12-13 12:00 UTC

```
Unable to find image 'python:3.13-alpine' locally
3.13-alpine: Pulling from library/python
916b0eb93fde: Pulling fs layer
d912a9fc9da0: Pulling fs layer
1ee4583cbc05: Pulling fs layer
6b44e06d39a7: Pulling fs layer
6b44e06d39a7: Waiting
d912a9fc9da0: Verifying Checksum
d912a9fc9da0: Download complete
916b0eb93fde: Verifying Checksum
916b0eb93fde: Download complete
1ee4583cbc05: Verifying Checksum
1ee4583cbc05: Download complete
916b0eb93fde: Pull complete
6b44e06d39a7: Download complete
d912a9fc9da0: Pull complete
1ee4583cbc05: Pull complete
6b44e06d39a7: Pull complete
Digest: sha256:b47659d21a60135f52f162f9a9234784dcef99bdbaf6cd57c8486bfd0eddb29d
Status: Downloaded newer image for python:3.13-alpine
network 172.18.0.0/24, fake Pi 172.18.0.3
== 1. scan
  172.18.0.3 fakepi ssh=True Debian
  172.18.0.1 runnervmdxvd2 ssh=True Ubuntu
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
  steps: ['check', 'packages', 'share', 'mpd', 'agent', 'dsp', 'airplay', 'start', 'done'] | done: ['check', 'packages', 'share', 'mpd', 'agent', 'dsp', 'airplay', 'start', 'done'] | times: {'check': 0, 'packages': 11, 'share': 0, 'mpd': 16, 'agent': 0, 'dsp': 1, 'airplay': 3, 'start': 3, 'done': 0}
-- on the fake Pi
mpd-sacd-oppo 0.25+oppo.11bb8bf685~trixie
version: 1.0.38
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
player: {'version': '1.0.38', 'host': '172.18.0.3', 'installed_by_app': True, 'key': True, 'behind': False, 'options': {'airplay': True, 'spotify': False, 'upnp': False, 'roon': False, 'name': 'CI player'}}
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
  |    USB player 1.0.38
---- Sun Dec 13 12:00:42 UTC 2026 install.sh --reuse --yes
ASSISTANT-OK
```
