# OPPO USB Music

A music server and a USB player that turn the OPPO UDP-205 into the DAC of a Roon-like system: the library (FLAC,
DSF, SACD disc images played natively, multichannel), Tidal, internet radio, a signal path view, parametric EQ and
upsampling, volume, power and Pure Audio control, from a web page and an Android app.

- `server/`: the web app (one Python file, no dependencies to install by hand) in a Docker container, next to the
  music (NAS, Unraid…).
- `player/`: the USB player, a small Linux computer (Raspberry Pi 4 or 5, mini PC…) plugged into the OPPO's USB DAC
  input: MPD with native SACD disc images and our channel-layout patches, an agent, CamillaDSP, and optional AirPlay,
  UPnP and Spotify Connect renderers.
- `android/`: the Android app (lock-screen controls, the phone's volume keys).

The OPPO runs the multichannel USB firmware [OPPO UDP-205 USB DAC 7.1](https://github.com/run51/oppo-udp205-usb-dac-7.1).

## Screenshots

The library, the playing screen with its signal path (here a SACD disc image, DSD64 5.1, native from the USB player
to the OPPO's DAC), the artist and album pages, Tidal, internet radio and the parametric EQ.

| | |
|---|---|
| ![Home](docs/screenshots/desktop-home.jpg) | ![Now playing](docs/screenshots/desktop-now-playing.jpg) |
| ![SACD album](docs/screenshots/desktop-album-sacd.jpg) | ![Library](docs/screenshots/desktop-library.jpg) |
| ![Artist](docs/screenshots/desktop-artist.jpg) | ![Tidal](docs/screenshots/desktop-tidal.jpg) |
| ![Radio](docs/screenshots/desktop-radio.jpg) | ![Equalizer](docs/screenshots/desktop-equalizer.jpg) |

On a phone:

| | | | |
|---|---|---|---|
| ![Home](docs/screenshots/phone-home.jpg) | ![Now playing](docs/screenshots/phone-now-playing.jpg) | ![Signal path](docs/screenshots/phone-signal-chain.jpg) | ![SACD album](docs/screenshots/phone-album-sacd.jpg) |
| ![Library](docs/screenshots/phone-library.jpg) | ![Radio](docs/screenshots/phone-radio.jpg) | ![Remote](docs/screenshots/phone-remote.jpg) | ![Equalizer](docs/screenshots/phone-equalizer.jpg) |

Work in progress: installation guide to come.
