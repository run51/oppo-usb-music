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
