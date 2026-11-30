# Changelog

## Unreleased

- First-setup assistant: finds the OPPO and the amplifier on the network, checks the OPPO's IP control and player patch, then the USB player
- The OPPO's player patch from the app: installed over the network on a jailbroken OPPO with SSH, or as a ready USB stick; it then updates itself from OPPO USB Music
- The OPPO's USB DAC firmware written by the USB player: the USB DAC 7.1 (8 channels) or back to OPPO's own 1.18, with each step shown and a recovery when the chip does not come back
- Test of the 8 channels: a short beep on each speaker, from the assistant

## 1.0.0-beta — 2026-11-30

First public version: the OPPO UDP-205 as the DAC of a music system, through its USB DAC input.

- Library: FLAC, DSF/DFF, WAV, ALAC, AIFF… and SACD disc images played as they are (DSD native, DST decoded), multichannel up to 7.1
- The signal path from the file to the OPPO's DAC and the amplifier, as it really happens
- Tidal with your own account, internet radio (lossless stations first), endless play and radios learnt from your listening
- DSP on the USB player: parametric EQ and upsampling in the source's own family; DSD always untouched
- Volume (Denon or the OPPO's own), the whole chain on or off in one tap, Pure Audio, the OPPO's remote
- Install the USB player from the app: it finds the Raspberry Pi, checks it, finds your music share and installs everything
- MPD with SACD support comes ready-built (Debian 13 / Raspberry Pi OS, arm64 and amd64)
- Updates from the app: a new version shows on the home page, one button updates the app and the USB player
- Android app: lock-screen controls, the phone's volume keys, finds the server by itself
- English and French
