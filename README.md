# OPPO USB Music

**Your OPPO UDP-205 as the DAC of a Roon-like music system.** A small USB player (a Raspberry Pi or a mini PC) plays
your library, SACD disc images included, Tidal and internet radio straight into the OPPO's USB DAC input, in stereo
and multichannel, DSD native. A web app, on your phone, tablet or computer, browses everything, shows the whole signal
path down to the OPPO's DAC, and drives the OPPO, the amplifier and the volume.

![Now playing: a SACD disc image, DSD64 5.1, native from the USB player to the OPPO's DAC](docs/screenshots/desktop-now-playing.jpg)

## What it does

- **Your library, the way it deserves.** FLAC, DSF/DFF, WAV, ALAC, AIFF… and **SACD disc images (ISO) played as they
  are**: DSD sent natively to the OPPO, DST decoded losslessly, the multichannel or the stereo area of hybrid discs at
  a tap. Multichannel FLAC up to 7.1. Covers, credits, biographies, "appears on", dynamic range (DR) of every track,
  genres, and filters by format, channels, decade, DR or label.
- **The signal path, honestly.** From the file to the USB player, the OPPO's USB receiver and DAC (ES9038PRO), and the
  amplifier's decoding: native, converted (and how), or muted, as it really happens.
- **Tidal** with your own account: mixes, new releases of your artists, favourites, search; hi-res FLAC played by the
  USB player.
- **Internet radio**: the Radio Browser directory plus a checked list of lossless stations (FLAC, up to 24-bit), your
  favourites first.
- **Endless play and radios** from a track, an album or an artist, built from your own library first, learning which
  artists go together from Tidal (and ListenBrainz) in the background.
- **DSP** on the USB player: parametric EQ and upsampling in the source's own family (44.1 kHz to 176.4, 48 to 192),
  with CamillaDSP. DSD always stays native, untouched.
- **Volume, power and the OPPO**: the volume of a Denon amplifier (RS-232 or IP) or the OPPO's own; the whole chain on
  or off in one tap; Pure Audio; the OPPO's remote.
- **Phones**: the Android app adds lock-screen controls and the phone's **volume keys**. Optional AirPlay, Spotify
  Connect and UPnP renderers on the USB player play through the same chain.
- **Installs itself.** Prepare the Raspberry Pi's SD card with Raspberry Pi Imager, plug the Pi in, then in the app:
  *Install a USB player*. The app finds the Pi on your network, checks it, finds your music share and installs
  everything in about five minutes (MPD with SACD support comes ready-built). The Android app finds the server by
  itself too: no terminal, no address to type.
- **Keeps itself up to date.** The app checks for new versions once a day and says so on the home page; one button
  updates the app and the USB player.
- English and French.

## How it fits together

```
 NAS / server (Docker)               USB player (Raspberry Pi 4/5, mini PC…)       OPPO UDP-205
 ┌─────────────────────────┐ network ┌───────────────────────────────┐   USB    ┌──────────────────────┐
 │ OPPO USB Music server   │───────▶ │ MPD (SACD build), CamillaDSP  │────────▶ │ USB DAC 7.1 firmware │──▶ amplifier
 │ library, web app, Tidal │         │ agent; AirPlay, Spotify, UPnP │          │ ES9038PRO DAC        │   (7.1 analog
 │ radio, control          │         │ reads the music, read only    │          │                      │    or XLR)
 └─────────────────────────┘         └───────────────────────────────┘          └──────────────────────┘
        ▲ web app (phone, tablet, computer) and Android app
```

## What you need

- **An OPPO UDP-205** (the UDP-203 has no USB DAC) running the multichannel USB firmware
  [OPPO UDP-205 USB DAC 7.1](https://github.com/run51/oppo-udp205-usb-dac-7.1), and its player patch for channels
  3–8 (jailbroken player). The patch also brings `vidinfo`, which the signal path reads.
- **A USB player**: a Raspberry Pi 4 or 5 (2 GB is plenty; give it a heatsink) or any small 64-bit computer, with
  Raspberry Pi OS Lite 64-bit or Debian 13 or later,
  on Ethernet, plugged into the OPPO's USB DAC input.
- **A server for the app**: any Docker host that sees your music (a NAS, Unraid: a template is included).
- **Your music shared read-only** (NFS or SMB) so the USB player reads the same folder.
- Optional: a Denon amplifier (RS-232 bridge or IP control), a Tidal account.

## Installation

1. **The OPPO**: install the USB DAC firmware and the player patch from the
   [firmware's release](https://github.com/run51/oppo-udp205-usb-dac-7.1/releases/latest) (all-in-one zip).
2. **The server**: on Unraid, in its terminal,
   `wget -qO- https://raw.githubusercontent.com/run51/oppo-usb-music/main/server/install.sh | sh` installs the app
   and adds its Docker template (Docker → Add Container → "oppo-usb-music"); elsewhere,
   run `python:3.13-alpine` with this repository's `server/` folder on `/app` and its `player/` folder on
   `/app/player`, your music on `/music` and a data folder on `/data` (`python /app/server.py`, port 8098). Then open
   the page: the settings are there.
3. **The USB player**: with [Raspberry Pi Imager](https://www.raspberrypi.com/software/), write Raspberry Pi OS Lite
   (64-bit) to the SD card, choosing a user name and a password and enabling SSH; plug the Pi into your network and
   into the OPPO's USB DAC input and switch it on. Then, in the app: **Settings > USB player > Install a USB player**.
   The app finds the Pi on the network, checks it, finds your music share and installs everything (about five
   minutes, MPD with SACD support comes ready-built). To do it by hand instead: `player/install.sh`, see
   [`player/README.md`](player/README.md).
4. **The Android app** (optional): the APK comes with each release.

**Updates**: the app checks GitHub once a day. A new version shows on the home page and in **Settings > Updates**,
where one button updates the app and the USB player (the Android app: a new APK to download).

## Screenshots

| | |
|---|---|
| ![Home](docs/screenshots/desktop-home.jpg) | ![SACD album](docs/screenshots/desktop-album-sacd.jpg) |
| ![Library](docs/screenshots/desktop-library.jpg) | ![Artist](docs/screenshots/desktop-artist.jpg) |
| ![Tidal](docs/screenshots/desktop-tidal.jpg) | ![Radio](docs/screenshots/desktop-radio.jpg) |

On a phone:

| | | | |
|---|---|---|---|
| ![Home](docs/screenshots/phone-home.jpg) | ![Now playing](docs/screenshots/phone-now-playing.jpg) | ![Signal path](docs/screenshots/phone-signal-chain.jpg) | ![SACD album](docs/screenshots/phone-album-sacd.jpg) |
| ![Library](docs/screenshots/phone-library.jpg) | ![Radio](docs/screenshots/phone-radio.jpg) | ![Remote](docs/screenshots/phone-remote.jpg) | ![Equalizer](docs/screenshots/phone-equalizer.jpg) |

Installing the USB player from the app, and updates:

| | | | |
|---|---|---|---|
| ![Finding the Pi](docs/screenshots/phone-install-find.jpg) | ![Checks, music share, renderers](docs/screenshots/phone-install-setup.jpg) | ![Installing](docs/screenshots/phone-install-progress.jpg) | ![A new version](docs/screenshots/phone-update.jpg) |

## Credits

- [MPD](https://www.musicpd.org/) and Maxim Anisiutkin's [SACD build](https://github.com/manisiutkin/MPD) (SACD
  and DVD-Audio disc images, DST), with this project's channel-layout patches.
- [CamillaDSP](https://github.com/HEnquist/camilladsp) and its ALSA plugin.
- [tidalapi](https://github.com/tamland/python-tidal), [Radio Browser](https://www.radio-browser.info/),
  [MusicBrainz](https://musicbrainz.org/), [ListenBrainz](https://listenbrainz.org/),
  [TheAudioDB](https://www.theaudiodb.com/), [LRCLIB](https://lrclib.net/).
- Fonts: Inter, Inter Tight, IBM Plex Mono (SIL Open Font License).

## Licence

MIT for this project's code (see `LICENSE`). Not affiliated with OPPO, Denon or Tidal; Tidal is used with your own
account, for your own listening.
