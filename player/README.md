# The USB player

A small 64-bit Linux computer (a Raspberry Pi 4 or 5 is enough, or a mini PC) plugged by USB into the OPPO UDP-205's
USB DAC input, with the multichannel USB firmware
([OPPO UDP-205 USB DAC 7.1](https://github.com/run51/oppo-udp205-usb-dac-7.1)). MPD plays everything OPPO USB Music
starts (library files, SACD disc images in either area, Tidal, radio), the OPPO being the DAC.

## Installation

The simplest: from the app, **Settings > USB player > Install a USB player** (the app logs in to the Pi over SSH
and runs `install.sh` there, step by step). By hand:

On a fresh Raspberry Pi OS Lite (64-bit) or Debian 13 or later, on Ethernet, with SSH (MPD 0.25 needs a C++23
compiler: Debian 12 / Raspberry Pi OS bookworm is too old):

    sudo apt install -y git
    git clone https://github.com/run51/oppo-usb-music.git
    cd oppo-usb-music/player
    sudo ./install.sh --server http://192.168.1.20:8098 --music nfs://192.168.1.20/volume1/music

Then, in OPPO USB Music: Settings > USB player > the address the installer prints, Test, Save.

| Option | |
|---|---|
| `--server URL` | OPPO USB Music's address |
| `--music URL` | the music share, read only: `nfs://host/export/path` or `smb://host/share[/path]` |
| `--smb-user NAME` | SMB user (its password is asked; without it the share is mounted as a guest) |
| `--name NAME` | the name AirPlay, Spotify and UPnP show (default: OPPO UDP-205) |
| `--airplay` `--spotify` `--upnp` | optional renderers: shairport-sync, raspotify, upmpdcli |
| `--roon` | Roon Bridge (Roon Labs), so that Roon can play to the OPPO: see [Roon](#roon) (`--no-roon` removes it again) |
| `--no-dsp` | no CamillaDSP |
| `--mpd-deb FILE` | install this MPD package instead of downloading it |
| `--yes` | no questions |

What it installs:

- the music share in `/etc/fstab`, mounted on `/mnt/music` on first use;
- MPD with SACD and DVD-Audio disc images, with this project's patch: the prebuilt package for the player's Debian
  release and architecture (`mpd-sacd-oppo`, from the `mpd-packages` release), or, when there is none, built here
  from source (`build-mpd-sacd.sh`, about 30 to 60 minutes on a Raspberry Pi 4); `mpd.conf` in `/usr/local/etc` and
  its service, run as the `mpd` user;
- the agent (port 8095), which links OPPO USB Music's libraries into MPD's music folder, hands the DAC over between
  MPD and the renderers, and tells the server;
- CamillaDSP 4.1.3 and its ALSA plugin (`dsp/`): the parametric EQ and the upsampling, used only for the tracks that
  need them; DSD always goes straight to the OPPO;
- the renderers asked for.

Run it again to update, or to add a renderer: what is there is kept or refreshed (`REBUILD_MPD=1` builds MPD here
again).
Its log is `/var/log/oppo-usb-music-install.log`.

## Roon

`--roon` (Settings › USB player › Roon (Roon Bridge) in the app) makes the player an output of Roon. Roon cannot stream
to the OPPO itself, so Roon Labs' own **Roon Bridge** runs on the player and plays to the OPPO's USB DAC like the other
sources. It is not bundled or redistributed: install.sh downloads Roon's official installer at install time, from
Roon's download server (`https://download.roonlabs.net/builds/roonbridge-installer-linuxarmv8.sh`, `...-linuxx64.sh` on
an amd64 computer; the page it comes from: <https://kb.roonlabs.com/LinuxInstall>) and runs it without questions. That
installer puts Roon Bridge in `/opt/RoonBridge`, its identity and settings in `/var/roon`, and a systemd service
`roonbridge` (as root; it updates itself). install.sh first installs what Roon's `check.sh` asks for (bzip2, libasound2,
libstdc++, ICU). Turning the option off stops and removes the service and `/opt/RoonBridge` (as Roon's own
uninstaller does, and only if this installer put it there); `/var/roon` is kept, so the zone comes back unchanged.
Roon publishes no checksum of the installer: its integrity rests on HTTPS.

Then, in Roon: Settings › Audio, the player appears under "Roon Bridge" (named after the player's host name); enable it
and give it a name.

**Sharing the DAC.** The USB link takes one player at a time and the DAC is opened exclusively (no mixing). Roon Bridge
(`RAATServer`) opens the device only while a Roon zone plays on it, and gives no sign before. The agent therefore
works the other way round: it sees RAATServer as the owner of the DAC (`owner_pid` in
`/proc/asound/<card>/pcm0p/sub0/status`) and reports the source `roon` to OPPO USB Music, with the stream's format
read from `hw_params`; and whenever **anything else** takes the DAC (OPPO USB Music about to play with MPD, an AirPlay,
Spotify or Tidal session starting) it **stops Roon Bridge** (a Roon zone playing on it ends and the device leaves Roon's
list), so that Roon never meets a busy device. Roon Bridge is started again when the DAC has been idle for 8 seconds.
In short: the newest player wins, and Roon is available when nobody else uses the DAC. Things to know:

- MPD paused keeps the DAC open (so that playing again is immediate): Roon stays away until MPD is stopped or ends.
- Roon starting while MPD plays does not work (Roon Bridge is not there: it is stopped as MPD starts).
- After Roon Bridge is started again, Roon sees the device again within a few seconds; a zone stopped by a hand-over
  stays stopped, press play in Roon.

**Formats.** Roon asks ALSA what the device accepts: Roon Bridge logs it when the device appears
(`/var/roon/RoonBridge/Logs/RAATServer_log.txt`, lines `supports PCM format`, `supports DSD format ... (Native)` or
`(Encapsulated)` = DoP). What the OPPO's USB receiver offers (multichannel firmware 3.x, see its repository,
`app_oppo205_mch`): PCM 32-bit 8 channels up to 192 kHz, PCM 32-bit stereo up to 768 kHz, PCM 24-bit 5.1 up to 384 kHz,
raw DSD stereo up to DSD512, raw DSD 5.1 up to DSD128, raw DSD 7.1 up to DSD128 (the board has six DSD lines).
The Linux kernel's snd-usb-audio flags OPPO devices (vendor 0x22D9) for **native DSD**: every raw alternate setting
appears as `DSD_U32_BE`, so Roon can use **native DSD** (no DoP needed); DoP also works on the PCM formats. Our MPD
uses native DSD, never DoP (`dop "no"` in `mpd.conf`). In Roon: Settings › Audio › the device › Device setup, set
DSD playback to native DSD, and the channel layout to the channels the DAC takes (up to 7.1 as PCM). What is **not**
known without a test on a Pi is whether RAAT lists every one of these formats (it probes what ALSA reports) and how it
picks the 5.1 or 7.1 alternate: the first test must check `aplay -l`, `cat /proc/asound/card*/stream0` (the formats
per alternate), the RAATServer log lines above, and `cat /proc/asound/O71/pcm0p/sub0/hw_params` while a track plays.
The agent shows what it finds there as the signal chain (PCM rate and channels, raw DSD as native DSD, PCM while the
DAC reads DSD as DoP).

## The MPD packages

GitHub Actions builds them (`.github/workflows/mpd-packages.yml`) whenever the build changes: `mpd-deb.sh` in a clean
Debian container for each release and architecture, then a test that installs the package in another clean
container and runs it, and install.sh is run with it in a third one. The package's version carries the id of the build (`mpd-pkg-id.sh`: a hash of
`build-mpd-sacd.sh`, `mpd-oppo.patch` and `mpd-build-deps.txt`), and the installer only takes a package whose id is
its own. To make one yourself, as root on the player or in a container: `sh mpd-deb.sh out`.

A Pi 4 decodes DST multichannel SACD areas with about a third of its CPU; give it a heatsink.

## mpd-oppo.patch

Applied to [manisiutkin/MPD](https://github.com/manisiutkin/MPD) (by the author of foobar2000's SACD decoder):

1. ALSA: the channel count is chosen before the sample format (a multichannel USB DAC offers different formats per
   channel count), and when the exact count is not offered, the smallest larger one instead of the nearest one (4.0
   went to stereo, 7.1 24-bit to 6 channels).
2. Channel conversion by position: 3, 4 and 5 channels go into their places in 5.1 / 7.1 (FL FR FC LFE RL RR SL SR),
   silence elsewhere (MPD copied them to the first positions, or mixed them to mono).
3. SACD areas of 3 to 5 channels are decoded as 5.1 (silent LFE, DSD silence), as the conversion of DSD channels in
   MPD's output slowed playback down.

## Notes

- An update of MPD's database while it plays can stop the current song: OPPO USB Music only asks for one while nothing
  plays.
- SACD tracks are `<image>.iso/2C_AUDIO__TRACKnnn.iso` (stereo area) and `<image>.iso/MC_AUDIO__TRACKnnn.iso`
  (multichannel area).
