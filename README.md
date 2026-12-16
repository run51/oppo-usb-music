# OPPO USB Music

**Your OPPO UDP-205 as the DAC of a Roon-like music system.** A small USB player (a Raspberry Pi or a mini PC) plays
your library, SACD disc images included, Tidal, Qobuz and internet radio straight into the OPPO's USB DAC input, in
stereo and multichannel, DSD native. A web app, on your phone, tablet or computer, browses everything, shows the whole
signal path down to the OPPO's DAC, and drives the OPPO, the amplifier and the volume. The OPPO's own screen gets a
music page too, and an Android app takes the library with you, to the car included.

![Now playing: a SACD disc image, DSD64 5.1, native from the USB player to the OPPO's DAC](docs/screenshots/desktop-now-playing.jpg)

*Every screenshot below is made from sample data: a made-up library, generated covers and made-up services.*

## What it does

- **Your library, the way it deserves.** FLAC, DSF/DFF, WAV, ALAC, AIFF, WavPack… and **SACD disc images (ISO) played
  as they are**: DSD sent natively to the OPPO, DST decoded losslessly, the multichannel or the stereo area of hybrid
  discs at a tap. Multichannel FLAC up to 7.1, hi-res and DXD marked on the covers. Covers, credits, biographies,
  "appears on", dynamic range (DR) of every track, genres, filters by format, channels, decade, DR or label, and **smart
  lists** (saved rules such as "never played", "added this month" or "DR 12 and up").
- **A new look.** The Onest font, calm translucent panels over the blurred cover, a floating tab bar on phones and a
  side panel on computers; the page takes its colours (backdrop and accent) from the cover of what plays, or of the
  album or artist page you are on. The home page shows what plays, the library and your recent albums.
- **The signal path, honestly.** From the file to the USB player, the OPPO's USB receiver and DAC (ES9038PRO), and the
  amplifier's decoding: native, converted (and how), or muted, as it really happens.
- **Tidal** with your own account: a home of its own (*For you* with your mixes, daily discovery and recent plays, and
  *Staff picks*), a search that opens on genres, moods and decades, your *Collection* (albums, artists, tracks,
  playlists, mixes), new releases of your artists; hi-res FLAC played by the USB player.
- **Qobuz** with your own account (personal use, unofficial: Qobuz has no public programme for individuals): a tab with
  *Home* (new releases, playlists, the ideal discography, artists to follow), *Our picks* (album of the week,
  Qobuzissimes, press awards) and *For you* (built from what you listen to), search, albums, artists, playlists,
  favourites, radios, hi-res FLAC played by the USB player. You sign in once in your browser on Qobuz's own page; the
  server keeps only the token.
- **Internet radio**: the Radio Browser directory plus a checked list of lossless stations (FLAC, up to 24-bit), your
  favourites first.
- **Endless play and radios** from a track, an album or an artist, built from your own library first, learning which
  artists go together from Tidal (and ListenBrainz) in the background.
- **DSP** on the USB player: parametric EQ and upsampling in the source's own family (44.1 kHz to 176.4, 48 to 192),
  with CamillaDSP. DSD always stays native, untouched.
- **Volume, power and the OPPO**: the volume of a Denon amplifier (RS-232 or IP) or the OPPO's own; the amplifier
  goes to its stereo or multichannel input as soon as an album starts; the whole chain on or off in one tap; Pure
  Audio; the OPPO's remote.
- **Phones**: the Android app adds lock-screen controls, the phone's **volume keys** and gapless playback. Optional
  AirPlay, Spotify Connect and UPnP renderers on the USB player play through the same chain.
- **Away from home** (remote access, see below): the app plays your library and your radio stations on the phone, with
  the quality you choose for Wi-Fi and for mobile data, and keeps albums downloaded for when there is no network.
- **On the TV**: with the OPPO's player patch, a *OPPO Music* page on the OPPO's own screen (home, library, Tidal, radios,
  search, what plays, the signal chain) and a full-screen player with an optional live spectrum.
- **In the car, with Android Auto** (Android app): your music on the phone, never the OPPO at home. Tabs *Home*,
  *Downloaded*, *Library* and *Radio stations*, a playback screen with the cover, progress, previous / next, a heart
  and "Radio from this track", and voice ("Hey Google, play <artist> on OPPO USB Music"). Checked in a car on one
  phone and one car; it needs one setting, see below.
- **Roon**: optionally, the USB player also runs Roon Labs' Roon Bridge (downloaded from Roon at install time): it
  appears in Roon as an audio device, and what Roon plays shows up here as the source "Roon" in the signal chain.
  Add the **Roon extension** (Settings › Roon, switch it on) and the page also shows what Roon plays (title, artist,
  album, cover, position, "From Roon") and its buttons (play/pause, previous, next, stop, seek) drive Roon. The first
  time, open Roon › Settings › Extensions and click **Enable** next to "OPPO USB Music"; the authorisation is kept.
  The Core is found automatically on the network; when the server runs in a container (discovery does not cross a
  bridge network), type the Core's address (`host` or `host:port`, 9330 on Roon 2) in Settings › Roon. The zone is the
  output called "OPPO UDP-205 USB DAC 7.1" unless you pick another one. The first activation installs the community
  `roonapi` library into the data folder (needs pip once).
- **Installs itself.** On first opening, an assistant goes through the whole setup:
  - it finds the OPPO and the amplifier on your network and checks the OPPO's IP control;
  - it installs the OPPO's player patch, over the network when the player has SSH, or with a USB stick;
  - for a player not jailbroken yet (multichannel needs it), it guides it through the community's jailbreak with one
    USB stick the Pi prepares: the player's memory backed up first, then the jailbreak and the player patch (the
    community's files, unchanged, checked; unofficial firmware, at your own risk);
  - it installs the Raspberry Pi: finds it, checks it, finds your music share (NFS or SMB) and installs everything in
    about three minutes (MPD with SACD support comes ready-built);
  - it writes the OPPO's USB DAC 7.1 firmware through the Pi in one tap (and can go back to OPPO's own);
  - it ends with a test of the 8 channels, speaker by speaker.

  No terminal, almost nothing to type. The Android app finds the server by itself too.
- **Keeps itself up to date.** The app, the USB player and the OPPO's patch update with one button (the patch even by
  itself, at the OPPO's start), and Settings says when a newer USB DAC firmware is available. The Android app tells
  you with a notification when a new version is out.
- **Nothing of the music lost at the start.** The OPPO keeps its outputs muted for about 3.5 s when a USB stream
  starts: the USB player plays a few seconds of silence first, so the music starts at its very beginning. A pause keeps
  the stream open: playing again is immediate.
- English and French.

## How it fits together

```
 NAS / server (Docker)               USB player (Raspberry Pi 4/5, mini PC…)       OPPO UDP-205
 ┌─────────────────────────┐ network ┌───────────────────────────────┐   USB    ┌──────────────────────┐
 │ OPPO USB Music server   │───────▶ │ MPD (SACD build), CamillaDSP  │────────▶ │ USB DAC 7.1 firmware │──▶ amplifier
 │ library, web app,       │         │ agent; AirPlay, Spotify, UPnP │          │ ES9038PRO DAC        │   (7.1 analog
 │ Tidal, Qobuz, radio     │         │ reads the music, read only    │          │                      │    or XLR)
 └─────────────────────────┘         └───────────────────────────────┘          └──────────────────────┘
        ▲ web app (phone, tablet, computer) and Android app
```

## What you need

- **An OPPO UDP-205** (the UDP-203 has no USB DAC), **jailbroken**. The app then installs the multichannel USB
  firmware [OPPO UDP-205 USB DAC 7.1](https://github.com/run51/oppo-udp205-usb-dac-7.1) and its player patch for
  channels 3–8 (which also brings `vidinfo`, read by the signal path). With **jb_overlay** and its SSH server, the
  patch installs over the network; without, from a USB stick the app prepares.
- **A USB player**: a Raspberry Pi 4 or 5 (2 GB is plenty; give it a heatsink) or any small 64-bit computer, with
  Raspberry Pi OS Lite 64-bit or Debian 13 or later,
  on Ethernet, plugged into the OPPO's USB DAC input.
- **A server for the app**: a Synology (a package is included), or any Docker host that sees your music (a NAS,
  Unraid: a template is included).
- **Your music shared** (NFS or SMB) so the USB player reads the same folder, read only. Most NAS already share over
  SMB; on Unraid, a disk outside the array (Unassigned Devices) needs its Share switch on. SMB is the better choice
  when the disk is NTFS or an Unraid user share: NFS loses files on those now and then. A share that asks for a
  password is typed in once in the assistant (Another share…).
- Optional: a Denon amplifier (RS-232 bridge or IP control), a Tidal or Qobuz account.

## Installation

1. **The server**: on Unraid, in its terminal,
   `wget -qO- https://raw.githubusercontent.com/run51/oppo-usb-music/main/server/install.sh | sh` installs the app
   and adds its Docker template (Docker → Add Container → "oppo-usb-music"); on a Synology, its package (see
   [On a Synology](#on-a-synology)); elsewhere,
   run `python:3.13-alpine` with this repository's `server/` folder on `/app` and its `player/` folder on
   `/app/player`, your music on `/music` and a data folder on `/data` (`python /app/server.py`, port 8098).
2. **Open the page: the setup assistant does the rest.** The OPPO (found on the network, IP control checked, player
   patch installed), your music, the volume, the USB player, the jailbreak when the player is not jailbroken yet, the
   OPPO's USB DAC firmware and the test of the 8 channels. The one thing done outside the app: write Raspberry Pi OS Lite (64-bit) to the Pi's SD card with
   [Raspberry Pi Imager](https://www.raspberrypi.com/software/), choosing a user name and a password and enabling SSH;
   the assistant says when. To install the USB player by hand instead: `player/install.sh`, see
   [`player/README.md`](player/README.md).
3. **The Android app** (optional): the APK comes with each release. It finds the server by itself and tells you of new
   versions.
   - **Android Auto**: the app is not installed from the Play Store, so Android Auto hides it until you allow it. In
     Android Auto's settings on the phone, tap *Version* about ten times (developer mode), open *Developer settings*
     and tick **Unknown sources**. Android Auto can reset it (an update, clearing its data): tick it again if the app
     vanishes from the car. Then reconnect the phone to the car. Details and what is covered: the CHANGELOG.

**Updates**: the app checks GitHub once a day. A new version shows on the home page, in **Settings > Updates** and as
a notification on the Android app; one button updates the app and the USB player (the Android app: a new APK to
download). The OPPO's patch updates itself at the OPPO's start.

### Remote access (the Android app away from home)

Off by default; the app is the only client (nothing is exposed but a read-only library, covers and audio, to phones you paired).

1. **Turn it on**: Settings › Remote access on the page. In a container, publish the remote port (8099, `REMOTE_PORT`) and the pairing port (8100, `REMOTE_PAIR_PORT`) with the same numbers outside; on a Synology the package lists both for DSM's firewall. Never forward the pairing port on your router: it opens for 5 minutes only while a phone pairs, and only for the home network.
2. **Pair each phone at home**: open the page in the Android app, on the home Wi-Fi, and press "Pair this phone". The phone's key stays in its Keystore, and it pins the server's key. Paired phones are listed in the same panel, where you can rename or revoke them.
3. **Reach your home from outside**: the server opens the remote port on the router by itself (UPnP, else PCP or NAT-PMP) and tells you what it found. If your router or provider does not allow it (CGNAT, a second router, UPnP off), forward TCP port 8099 to this server by hand; the panel says which. With a changing address, give a public name (any DDNS name) or let the server keep a DuckDNS name up to date (name and token in the panel).
4. **Pick the quality** in the app: Original, CD quality, Balanced (Opus 320 kbit/s) or Bandwidth saver (Opus 96 kbit/s), for Wi-Fi and for mobile data, or Automatic (steps down when the network cannot keep up). SACD images stream from their stereo area. Conversions need `ffmpeg` on the server (Original of a stereo file needs none).

5. **Keep music on the phone**: a download button on every album (or "Download" in the "…" menus). Downloads are checked (SHA-256), resume after an interruption and have their own quality (CD by default) and storage limit. "Smart downloads" fetch, once a day on Wi-Fi, your favourites, recent plays and a few discoveries within that limit. The **Downloaded** tab, the home shelf and the "Downloaded only" filter work with no server and no connection, and the radio goes on with downloaded tracks.
6. **Radio away from home**: "Start radio" gives an endless selection from your library; the Radio tab plays your favourite and Radio Browser stations. The phone plays MP3, AAC, HLS and Vorbis stations directly; for FLAC stations the server relays the station as a live stream (one per phone, needs `ffmpeg`): Balanced MP3 320 kbit/s, Bandwidth saver MP3 128 kbit/s, FLAC then WAV then MP3 320 for the lossless levels. A station with alternate addresses (Radio Paradise has some built in; others can be added as `mirrors` in `radio-extra.json`) is tried on each when it refuses with "too many clients", also when played at home. Lyrics, album information and artist biographies are looked up by the server for the phone.
7. **When something is wrong**: the app never stays on a blank screen: it shows what failed with a diagnostic you can copy ("Copy diagnostic"); at home it also sends it to the server (`POST /api/phone/diag`, local network only, logged, 5 an hour), away from home at the next connection. A phone you revoked, or that was never paired, says so and offers to pair again.

Memory: a DST SACD conversion keeps about 100 MB in flight; at most 2 run at once (`REMOTE_DST_MAX`). Full details are in the [CHANGELOG](CHANGELOG.md).

### On a Synology

A package for DSM 7 (no Container Manager needed). Add our package source once, and Package Center installs it and
offers each new version like any other package.

1. **Package sources** (Package Center › Settings › Package Sources › Add):
   - ours, `https://run51.github.io/synology-packages/index.json` (it holds all our Synology packages: this app and the
     [Emby OPPO plugin](https://github.com/run51/emby-oppo-remote));
   - [SynoCommunity](https://synocommunity.com), `https://packages.synocommunity.com`, for "Python 3.11", which the
     Package Center installs with the app.

   Then Package Center › Settings › General › **Trust Level: Any publisher** (our package is not signed by Synology,
   so Package Center hides it otherwise).
2. **Package Center › Community › OPPO USB Music › Install**. DSM warns that the publisher is not verified: confirm.
   The one question: your music's shared folder, as File Station shows it in Properties (for example `/volume1/music`).

   Without our package source, the `.spk` attached to each release (`oppo-usb-music-<version>.spk`) installs the same
   way with **Package Center › Manual Install**, but Package Center then never offers its updates (it does not know
   where it came from). Add the source at any time: it recognises the package already installed and offers the next
   versions. The app's own **Settings › Updates** works either way.
3. **Let the app read your music**: DSM 7 gives a package no shared folder by itself. Control Panel › Shared Folder ›
   your music folder › Edit › Permissions › in the list at the top, **System internal user** › `oppo-usb-music`:
   **Read only**. Until then the library says so; the albums appear by themselves once it can read them.
4. **Open** the app from the Package Center, or `http://<your NAS>:8098`: the setup assistant starts.

The app's settings and data stay in the package's own folder: kept by updates (from the app, as anywhere else),
removed with the package. Its ports, 8098 (the page) and 4360 (the OPPO's notifications), are listed for DSM's
firewall as "OPPO USB Music", and 8099 (remote access) and 8100 (pairing, home network only) as separate entries. When a package with ffmpeg is installed (SynoCommunity's for one), the app also measures
the albums' dynamic range.

## Screenshots

The page takes its colours from the cover of what plays (or of the album or artist page you are on), so the tint changes
from one screenshot to the next: here every screenshot plays a different sample album, and the TV renderings follow the
same rule.

On a computer:

| | |
|---|---|
| ![Home](docs/screenshots/desktop-home.jpg) | ![Now playing, with the signal chain](docs/screenshots/desktop-now-playing.jpg) |
| ![Library](docs/screenshots/desktop-library.jpg) | ![SACD album](docs/screenshots/desktop-album-sacd.jpg) |
| ![Artist](docs/screenshots/desktop-artist.jpg) | ![Equalizer](docs/screenshots/desktop-equalizer.jpg) |
| ![Tidal: For you](docs/screenshots/desktop-tidal.jpg) | ![Qobuz: Home](docs/screenshots/desktop-qobuz.jpg) |
| ![Qobuz: For you](docs/screenshots/desktop-qobuz-foryou.jpg) | ![Radio](docs/screenshots/desktop-radio.jpg) |

On a phone:

| | | | |
|---|---|---|---|
| ![Home](docs/screenshots/phone-home.jpg) | ![Now playing](docs/screenshots/phone-now-playing.jpg) | ![Signal path](docs/screenshots/phone-signal-chain.jpg) | ![SACD album](docs/screenshots/phone-album-sacd.jpg) |
| ![Library](docs/screenshots/phone-library.jpg) | ![Tidal](docs/screenshots/phone-tidal.jpg) | ![Qobuz](docs/screenshots/phone-qobuz.jpg) | ![Radio](docs/screenshots/phone-radio.jpg) |
| ![Remote](docs/screenshots/phone-remote.jpg) | ![Equalizer](docs/screenshots/phone-equalizer.jpg) | ![Settings, General: language and updates](docs/screenshots/phone-update.jpg) | |

Away from home (remote access, here on mobile data: the player page with its four-box signal chain and *Converted* badge,
the radio, and the album page under the mini-player whose cover is a disc that turns while the music plays):

| | | |
|---|---|---|
| ![Away from home: now playing, signal chain, Remote 4G pill](docs/screenshots/phone-remote-now.jpg) | ![Away from home: radio](docs/screenshots/phone-remote-radio.jpg) | ![Album page with the mini-player disc](docs/screenshots/phone-mini-disc.jpg) |

On the TV, the OPPO's own page (player patch 1.5: the *OPPO Music* tile of the player's Home menu; renderings of the
scenes the player draws):

| | |
|---|---|
| ![TV page: home and now playing](docs/screenshots/tv-home.jpg) | ![TV page: hybrid SACD, multichannel or stereo](docs/screenshots/tv-album-sacd.jpg) |
| ![TV page: library](docs/screenshots/tv-library.jpg) | ![TV page: Tidal](docs/screenshots/tv-tidal.jpg) |

While music plays, OK on the *Now playing* card opens a full-screen player (it also opens by itself after two minutes
without a key), in three looks on the yellow key. With player patch 1.5.22, a Raspberry Pi playing through MPD and the
[spectrum install](docs/spectrum-install.md), live level bars follow the music (off by default).

The three looks (D, C and G) with the spectrum frozen in the picture (renderings of the scene the player draws, made-up
levels, generated covers; the live bars need player patch 1.5.22 and MPD on the Raspberry Pi):

| | | |
|---|---|---|
| ![Full-screen player, look D](docs/screenshots/tv-fullscreen-d.jpg) | ![Full-screen player, look C](docs/screenshots/tv-fullscreen-c.jpg) | ![Full-screen player, look G](docs/screenshots/tv-fullscreen-g.jpg) |

The first setup, in seven steps (the assistant is played here on made-up answers): the welcome page, the OPPO and its
player patch, the USB DAC firmware written through the Pi, the test of the 8 channels:

| | | | |
|---|---|---|---|
| ![Welcome](docs/screenshots/phone-setup-welcome.jpg) | ![The OPPO and its player patch](docs/screenshots/phone-setup-oppo.jpg) | ![Writing the USB DAC firmware](docs/screenshots/phone-setup-firmware.jpg) | ![Test of the 8 channels](docs/screenshots/phone-setup-channels.jpg) |

Installing the USB player from the app (made-up network and Pi):

| | | |
|---|---|---|
| ![Finding the Pi](docs/screenshots/phone-install-find.jpg) | ![Checks, music share, renderers](docs/screenshots/phone-install-setup.jpg) | ![Installing](docs/screenshots/phone-install-progress.jpg) |

## Credits

- [MPD](https://www.musicpd.org/) and Maxim Anisiutkin's [SACD build](https://github.com/manisiutkin/MPD) (SACD
  and DVD-Audio disc images, DST), with this project's channel-layout patches.
- [CamillaDSP](https://github.com/HEnquist/camilladsp) and its ALSA plugin.
- [roonapi](https://github.com/pavoni/pyroon) (Apache-2.0), the Roon extension client.
- [tidalapi](https://github.com/tamland/python-tidal), [Radio Browser](https://www.radio-browser.info/),
  [MusicBrainz](https://musicbrainz.org/), [ListenBrainz](https://listenbrainz.org/),
  [TheAudioDB](https://www.theaudiodb.com/), [LRCLIB](https://lrclib.net/).
- Fonts: Onest (the page), with Inter, Inter Tight and IBM Plex Mono kept as fallbacks (SIL Open Font License).

## Licence

MIT for this project's code (see `LICENSE`). Not affiliated with OPPO, Denon, Tidal or Qobuz; Tidal and Qobuz are used with your own
account, for your own listening.
