# MPD packages

Run 50888067604, commit 04c91b02ece956e89ffa9fa856fc73e7bd437882, 2026-12-21 20:14 UTC
build: success, install.sh: success, publish: success

```
package:  mpd-sacd-oppo_trixie_amd64.deb
version:  0.25+oppo.11bb8bf685~trixie
sha256:   83d3999a63e04d4050220eb84fe12c943bd281179cf2ad65ff91967d40362df8
size:     748 kB
built on: Debian trixie amd64, meson 1.7.0, g++ (Debian 14.2.0-19) 14.2.0
depends:  libasound2t64 (>= 1.0.27), libavcodec61 (>= 7:7.1.6), libavformat61 (>= 7:7.1.6), libavutil59 (>= 7:7.1.6), libc6 (>= 2.38), libcurl3t64-gnutls (>= 7.18.0), libexpat1 (>= 2.0.1), libflac14 (>= 1.5.0), libfmt10 (>= 10.1.1+ds1), libgcc-s1 (>= 3.0), libicu76 (>= 76.1-1~), libid3tag0 (>= 0.15.1b), libixml11t64 (>= 1:1.14.0), libmpg123-0t64 (>= 1.28.0), libnfs14 (>= 1.9.7), libogg0 (>= 1.1.0), libopus0 (>= 1.1), libpcre2-8-0 (>= 10.22), libsamplerate0 (>= 0.1.7), libsndfile1 (>= 1.0.20), libsoxr0 (>= 0.1.0), libsqlite3-0 (>= 3.5.9), libstdc++6 (>= 14), libsystemd0, libupnp17t64 (>= 1:1.14.0), libvorbis0a (>= 1.2.3), libvorbisenc2 (>= 1.1.2), libwavpack1 (>= 5.0.0), zlib1g (>= 1:1.1.4)
```

```
package:  mpd-sacd-oppo_trixie_arm64.deb
version:  0.25+oppo.11bb8bf685~trixie
sha256:   4d757b14c3c966a0017fd51cd6cc805f247df5e49c4faa3039d4488c0ac367c6
size:     632 kB
built on: Debian trixie arm64, meson 1.7.0, g++ (Debian 14.2.0-19) 14.2.0
depends:  libasound2t64 (>= 1.0.27), libavcodec61 (>= 7:7.1.6), libavformat61 (>= 7:7.1.6), libavutil59 (>= 7:7.1.6), libc6 (>= 2.38), libcurl3t64-gnutls (>= 7.18.0), libexpat1 (>= 2.0.1), libflac14 (>= 1.5.0), libfmt10 (>= 10.1.1+ds1), libgcc-s1 (>= 3.0), libicu76 (>= 76.1-1~), libid3tag0 (>= 0.15.1b), libixml11t64 (>= 1:1.14.0), libmpg123-0t64 (>= 1.28.0), libnfs14 (>= 1.9.7), libogg0 (>= 1.1.0), libopus0 (>= 1.1), libpcre2-8-0 (>= 10.22), libsamplerate0 (>= 0.1.7), libsndfile1 (>= 1.0.20), libsoxr0 (>= 0.1.0), libsqlite3-0 (>= 3.5.9), libstdc++6 (>= 14), libsystemd0, libupnp17t64 (>= 1:1.14.0), libvorbis0a (>= 1.2.3), libvorbisenc2 (>= 1.1.2), libwavpack1 (>= 5.0.0), zlib1g (>= 1:1.1.4)
```

## test-trixie-amd64.log
```
installed: mpd-sacd-oppo 0.25+oppo.11bb8bf685~trixie, 2120 kB
Music Player Daemon 0.25 (4dd6e883d+)
plugins: sacdiso dvdaiso dsdiff dsf flac ffmpeg alsa
running: mpd version: 0.25.0
database update: ok
clean stop: ok
TEST-OK
```

## test-trixie-arm64.log
```
installed: mpd-sacd-oppo 0.25+oppo.11bb8bf685~trixie, 1936 kB
Music Player Daemon 0.25 (4dd6e883d+)
plugins: sacdiso dvdaiso dsdiff dsf flac ffmpeg alsa
running: mpd version: 0.25.0
database update: ok
clean stop: ok
TEST-OK
```

## installer-trixie-amd64.log
```
[1m== CamillaDSP 4.1.3 and its ALSA plugin[0m
   CamillaDSP 4.1.3 (05e9cfc)
   plugin in /usr/lib/x86_64-linux-gnu/alsa-lib, ALSA device "camilladsp"

[1m== AirPlay (shairport-sync)[0m

[1m== Spotify Connect (raspotify)[0m

[1m== UPnP renderer (upmpdcli)[0m

[1m== Starting[0m
   MPD: running (?)
[33m   ! the agent does not answer: journalctl -u oppo-pi-agent[0m

[1m== Done[0m
   OPPO USB Music finds this player by itself (Settings > USB player); its address: 78c726e98c97.local or 172.17.0.2.
   The libraries you tick there are linked into MPD's music folder by the agent and indexed by themselves.
[33m   ! something did not start: see above and /var/log/oppo-usb-music-install.log[0m
   USB player 1.0.39
INSTALLER-OK
```

## installer-trixie-arm64.log
```
[1m== CamillaDSP 4.1.3 and its ALSA plugin[0m
   CamillaDSP 4.1.3 (05e9cfc)
   plugin in /usr/lib/aarch64-linux-gnu/alsa-lib, ALSA device "camilladsp"

[1m== AirPlay (shairport-sync)[0m

[1m== Spotify Connect (raspotify)[0m

[1m== UPnP renderer (upmpdcli)[0m

[1m== Starting[0m
   MPD: running (?)
[33m   ! the agent does not answer: journalctl -u oppo-pi-agent[0m

[1m== Done[0m
   OPPO USB Music finds this player by itself (Settings > USB player); its address: c81704af310b.local or 172.17.0.2.
   The libraries you tick there are linked into MPD's music folder by the agent and indexed by themselves.
[33m   ! something did not start: see above and /var/log/oppo-usb-music-install.log[0m
   USB player 1.0.39
INSTALLER-OK
```

## build-trixie-amd64.log (end)
```
[666/669] Compiling C++ object mpd.p/src_sticker_TagSticker.cxx.o
[667/669] Compiling C++ object mpd.p/src_sticker_CleanupService.cxx.o
[668/669] Compiling C++ object mpd.p/src_command_NeighborCommands.cxx.o
[669/669] Linking target mpd
ninja: Entering directory `build-oppo'
[1/4] Generating GitVersion.cxx with a custom command
[1/2] Installing files
Installing mpd to /tmp/tmp.sXbwiHEqOg/stage/usr/local/bin
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/build-oppo/systemd/system/mpd.socket to /tmp/tmp.sXbwiHEqOg/stage/usr/local/lib/systemd/system
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/build-oppo/systemd/system/mpd.service to /tmp/tmp.sXbwiHEqOg/stage/usr/local/lib/systemd/system
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/build-oppo/systemd/user/mpd.socket to /tmp/tmp.sXbwiHEqOg/stage/usr/local/lib/systemd/user
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/build-oppo/systemd/user/mpd.service to /tmp/tmp.sXbwiHEqOg/stage/usr/local/lib/systemd/user
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/mpd.svg to /tmp/tmp.sXbwiHEqOg/stage/usr/local/share/icons/hicolor/scalable/apps
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/AUTHORS to /tmp/tmp.sXbwiHEqOg/stage/usr/local/share/doc/mpd
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/COPYING to /tmp/tmp.sXbwiHEqOg/stage/usr/local/share/doc/mpd
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/NEWS to /tmp/tmp.sXbwiHEqOg/stage/usr/local/share/doc/mpd
Installing /tmp/tmp.sXbwiHEqOg/MPD-sacd/README.md to /tmp/tmp.sXbwiHEqOg/stage/usr/local/share/doc/mpd
BUILD-OK
package:  mpd-sacd-oppo_trixie_amd64.deb
version:  0.25+oppo.11bb8bf685~trixie
sha256:   83d3999a63e04d4050220eb84fe12c943bd281179cf2ad65ff91967d40362df8
size:     748 kB
built on: Debian trixie amd64, meson 1.7.0, g++ (Debian 14.2.0-19) 14.2.0
depends:  libasound2t64 (>= 1.0.27), libavcodec61 (>= 7:7.1.6), libavformat61 (>= 7:7.1.6), libavutil59 (>= 7:7.1.6), libc6 (>= 2.38), libcurl3t64-gnutls (>= 7.18.0), libexpat1 (>= 2.0.1), libflac14 (>= 1.5.0), libfmt10 (>= 10.1.1+ds1), libgcc-s1 (>= 3.0), libicu76 (>= 76.1-1~), libid3tag0 (>= 0.15.1b), libixml11t64 (>= 1:1.14.0), libmpg123-0t64 (>= 1.28.0), libnfs14 (>= 1.9.7), libogg0 (>= 1.1.0), libopus0 (>= 1.1), libpcre2-8-0 (>= 10.22), libsamplerate0 (>= 0.1.7), libsndfile1 (>= 1.0.20), libsoxr0 (>= 0.1.0), libsqlite3-0 (>= 3.5.9), libstdc++6 (>= 14), libsystemd0, libupnp17t64 (>= 1:1.14.0), libvorbis0a (>= 1.2.3), libvorbisenc2 (>= 1.1.2), libwavpack1 (>= 5.0.0), zlib1g (>= 1:1.1.4)
PACKAGE-OK
```

## build-trixie-arm64.log (end)
```
[666/669] Compiling C++ object mpd.p/src_sticker_TagSticker.cxx.o
[667/669] Compiling C++ object mpd.p/src_sticker_CleanupService.cxx.o
[668/669] Compiling C++ object mpd.p/src_command_NeighborCommands.cxx.o
[669/669] Linking target mpd
ninja: Entering directory `build-oppo'
[1/4] Generating GitVersion.cxx with a custom command
[1/2] Installing files
Installing mpd to /tmp/tmp.RapNrSnNrl/stage/usr/local/bin
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/build-oppo/systemd/system/mpd.socket to /tmp/tmp.RapNrSnNrl/stage/usr/local/lib/systemd/system
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/build-oppo/systemd/system/mpd.service to /tmp/tmp.RapNrSnNrl/stage/usr/local/lib/systemd/system
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/build-oppo/systemd/user/mpd.socket to /tmp/tmp.RapNrSnNrl/stage/usr/local/lib/systemd/user
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/build-oppo/systemd/user/mpd.service to /tmp/tmp.RapNrSnNrl/stage/usr/local/lib/systemd/user
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/mpd.svg to /tmp/tmp.RapNrSnNrl/stage/usr/local/share/icons/hicolor/scalable/apps
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/AUTHORS to /tmp/tmp.RapNrSnNrl/stage/usr/local/share/doc/mpd
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/COPYING to /tmp/tmp.RapNrSnNrl/stage/usr/local/share/doc/mpd
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/NEWS to /tmp/tmp.RapNrSnNrl/stage/usr/local/share/doc/mpd
Installing /tmp/tmp.RapNrSnNrl/MPD-sacd/README.md to /tmp/tmp.RapNrSnNrl/stage/usr/local/share/doc/mpd
BUILD-OK
package:  mpd-sacd-oppo_trixie_arm64.deb
version:  0.25+oppo.11bb8bf685~trixie
sha256:   4d757b14c3c966a0017fd51cd6cc805f247df5e49c4faa3039d4488c0ac367c6
size:     632 kB
built on: Debian trixie arm64, meson 1.7.0, g++ (Debian 14.2.0-19) 14.2.0
depends:  libasound2t64 (>= 1.0.27), libavcodec61 (>= 7:7.1.6), libavformat61 (>= 7:7.1.6), libavutil59 (>= 7:7.1.6), libc6 (>= 2.38), libcurl3t64-gnutls (>= 7.18.0), libexpat1 (>= 2.0.1), libflac14 (>= 1.5.0), libfmt10 (>= 10.1.1+ds1), libgcc-s1 (>= 3.0), libicu76 (>= 76.1-1~), libid3tag0 (>= 0.15.1b), libixml11t64 (>= 1:1.14.0), libmpg123-0t64 (>= 1.28.0), libnfs14 (>= 1.9.7), libogg0 (>= 1.1.0), libopus0 (>= 1.1), libpcre2-8-0 (>= 10.22), libsamplerate0 (>= 0.1.7), libsndfile1 (>= 1.0.20), libsoxr0 (>= 0.1.0), libsqlite3-0 (>= 3.5.9), libstdc++6 (>= 14), libsystemd0, libupnp17t64 (>= 1:1.14.0), libvorbis0a (>= 1.2.3), libvorbisenc2 (>= 1.1.2), libwavpack1 (>= 5.0.0), zlib1g (>= 1:1.1.4)
PACKAGE-OK
```
