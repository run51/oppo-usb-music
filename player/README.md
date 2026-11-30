# Raspberry Pi with MPD for OPPO USB Music

A Raspberry Pi (a Pi 4 is enough) plugged by USB into the OPPO UDP-205's USB DAC input, with the multichannel USB
firmware ([OPPO UDP-205 USB DAC 7.1](https://github.com/run51/oppo-udp205-usb-dac-7.1)): MPD plays everything that
OPPO USB Music starts (library files, SACD disc images in either area, Tidal), the OPPO being the DAC. OPPO USB Music only
needs the Pi's address (setting `pi_host`, e.g. `oppo-pi.localdomain`).

## What runs on the Pi

- Raspberry Pi OS Lite (64-bit), Ethernet, SSH.
- The music share mounted read-only, and a folder with links named like OPPO USB Music's libraries, so that MPD's URIs are
  the tracks' paths relative to the music root:

      # /etc/fstab
      192.168.1.20:/volume1/music /mnt/musique nfs ro,soft,nofail,_netdev,x-systemd.automount,vers=4.2 0 0

      sudo install -d -o $USER -g audio /var/lib/mpd /var/lib/mpd/playlists /var/lib/mpd/music
      ln -s "/mnt/musique/Music MCH" "/var/lib/mpd/music/Music MCH"     # one link per library

- MPD, SACD build ([manisiutkin/MPD](https://github.com/manisiutkin/MPD), by the author of foobar2000's SACD decoder)
  with `mpd-oppo.patch`, built by `build-mpd-sacd.sh` (build dependencies: git meson ninja-build g++ pkg-config
  libfmt-dev libasound2-dev libflac-dev libid3tag0-dev libsqlite3-dev libcurl4-gnutls-dev libnfs-dev libupnp-dev
  libsoxr-dev libsystemd-dev libmpg123-dev libvorbis-dev libopus-dev libavformat-dev libavcodec-dev libavutil-dev
  libicu-dev libpcre2-dev libexpat1-dev libsamplerate0-dev libwavpack-dev libsndfile1-dev).
- `mpd.conf` in /usr/local/etc (ALSA output on the OPPO, no software volume, native DSD, never DoP) and `mpd.service`
  in /etc/systemd/system.

A Pi 4 decodes DST multichannel SACD areas with about a third of its CPU; give it a heatsink.

## mpd-oppo.patch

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
