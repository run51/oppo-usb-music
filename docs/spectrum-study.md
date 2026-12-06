# Live spectrum for the TV full-screen Player page: study and plan

Status: study plus a tested building block (`server/spectrum.py`, `server/tests/test_spectrum.py`). Nothing is wired to
playback, nothing was changed on the Pi.

## 1. Facts found (read-only inspection)

Measured or read on the Pi (Raspberry Pi, 4 cores, aarch64, 1.8 GB RAM, load about 0.0, Python 3.13.5, gcc present,
no numpy, no ffmpeg/sox):

* MPD 0.25 (SACD build) runs `/usr/local/bin/mpd --systemd /usr/local/etc/mpd.conf`. Outputs: `OPPO UDP-205 USB DAC 7.1`
  (alsa, `hw:CARD=O71,DEV=0`, `dop no`, all `auto_*` off, so bit-perfect and native DSD) enabled; `OPPO (DSP)` (alsa,
  `camilladsp`) disabled. No fifo/httpd output today. The server's `MpdClient` already talks to port 6600.
* AirPlay (shairport-sync, alsa `hw:CARD=O71,DEV=0`), Spotify (raspotify), Tidal Connect and Roon Bridge (RAATServer)
  open the DAC directly; they never go through MPD. `oppo-pi-agent` (port 8095) arbitrates who holds the DAC and reports
  the source (`PiPlayer.agent`, `source` "roon", "airplay"...). Android casts go through upmpdcli to MPD (so they are
  MPD playback).
* The USB DAC card has no capture side (only playback), so nothing can be recorded from it.
* `snd-aloop` exists in the kernel modules (not loaded). `/proc/asound/card3/pcm0p/sub0` reads "closed" when idle,
  and holds the live hw_params while playing (could be used to read the real format; not tried: nothing playing).
* Pure-python analysis cost, measured: one frame (2048-point FFT + 40 bands, 25 fps) takes 2.6 ms on this dev box and
  14.4 ms on the Pi (about 36 % of one Pi core at 25 fps; about half with a 1024 FFT). 8-channel input costs the
  same (channels are averaged before the FFT).

Not measured (nothing may play): MPD fifo CPU while converting DSD or resampling, real ALSA buffer delay, behaviour of
enabling an output during playback.

## 2. Options

| | Real audio | Latency | CPU | Risk to playback |
|---|---|---|---|---|
| A. MPD fifo output, analysis on the Pi | yes, MPD paths only | low (ring on Pi) | 36 % of a Pi core, plus MPD conversion | MPD restart needed once; analysis next to the player |
| B. MPD fifo output, forwarded as raw PCM to the server container, analysis there (**recommended**) | yes, MPD paths only | fifo -> LAN -> server, tens of ms | Pi: only the forwarder (tiny, about 176 KB/s stereo); server about 2.6 ms/frame on a PC, to be re-measured on the NAS | same as A, Pi stays idle; analysis problems cannot touch the Pi |
| C. MPD `httpd` output (WAV/FLAC over HTTP) | yes | adds encoder buffering (seconds on browsers' defaults, tunable) | encoder cost on the Pi | worse: more moving parts than a fifo |
| D. Synthetic, audio-reactive (MPD elapsed + a per-track loudness profile) | no, fake | none | none | none |
| E. Renderers (AirPlay, Roon, Spotify, Tidal) via an ALSA tee (`multi` to hw + snd-aloop) | yes | unknown | moderate | real: changes the bit-perfect path of every renderer, sync/xrun risk. Not recommended now |

D is only worth it as a fallback: it needs a loudness profile per track (decoding every file once, server side) and
would look plausible but not follow the music; avoid presenting it as a spectrum.

## 3. Recommendation

Option B for MPD playback (library files, SACD images, casts via upmpdcli), and no spectrum for renderers (the page
shows its normal view) in the first version. If the NAS CPU cannot afford about 3-4 times the dev-box cost, move the
same module to the Pi (option A: the code is identical, only the place where `feed()` runs changes) or use a 1024 FFT.

### Why a fifo, and what MPD does with it

* Add a third output to `mpd.conf`: type `fifo`, path `/run/mpd/spectrum.fifo`, `format "44100:16:N"`, `enabled "no"`.
  All enabled outputs receive the same decoded stream; each converts to its own format. The ALSA output keeps its
  settings (`auto_*` off), so bit-perfect and native DSD playback on the USB output are untouched. The fifo output is
  non-blocking: with no reader it discards data, so it cannot stall the ALSA output.
* Keep it disabled and let the server enable it (`enableoutput`) only while the TV Player page is open and MPD plays,
  and disable it otherwise, so DSD decimation/resampling only costs CPU when someone looks. Whether enabling an output
  mid-song is seamless for the other output must be verified once on the bench with the owner present (MPD is designed
  for it, but this is a SACD fork; unverified).
* Multichannel: set the fifo `format` to 8 channels (`44100:16:8`) so nothing is dropped; MPD pads missing channels
  with silence. The analyzer averages all channels. If MPD's N->2 conversion turned out to keep only the front pair, 8
  channels still avoids that. 705 KB/s on the LAN, only while the page is open.
* DSD/SACD: MPD converts DSD to PCM itself for an output that does not take DSD, then resamples to 44.1 kHz. That is
  real analysis, at a CPU cost to measure on the Pi (DSD256 is the worst case). If it proves too heavy, skip analysis
  for DSD and show nothing (flag `active` = 0). 44.1 kHz limits the display to about 16 kHz, enough for a display.
* Changing `mpd.conf` needs an MPD restart: do it only when nothing plays (the existing restart guard applies), by the
  owner, never from a polling loop.

### Latency alignment

The fifo receives audio when MPD hands it to the outputs, ahead of what the DAC plays: MPD's ALSA output fills a
buffer (MPD's default `buffer_time` is 500 ms, `period_time` 125 ms; our conf sets neither) and the USB DAC adds its
own FIFO (a few ms to tens of ms). So frames lead the sound by roughly 0.1-0.6 s. `FrameRing.encode(delay=...)` holds
frames back until `arrival + delay`; the delay is one setting (default 0.4 s), calibrated on the TV with a click track
by the owner, and could later be derived from the ALSA `avail`/delay value. The player helper's own polling
delay (about 0.2 s batches) and the video path of the TV are inside the same calibration.

## 4. Transport (player side)

`GET /api/tv/spectrum?since=<seq>` (same auth as the other `/api/tv/*` routes), `application/octet-stream`, polled every
200 ms (5 frames per answer, a few hundred bytes). No streaming: busybox `curl`/`wget` per poll is robust, and a
dropped request only costs one batch (the next `since` catches up, up to 50 frames).

Body: 8-byte header then `count * bands` bytes (0..255, one frame after another):

| byte | meaning |
|---|---|
| 0 | bands (40) |
| 1 | count of frames in this body |
| 2 | frames per second (25) |
| 3 | flags: bit0 audio flowing, bit1 resync (frames after `since` were lost or the server restarted), high nibble = format version (1) |
| 4-7 | sequence of the last frame (u32 big endian); pass it back as `since`. Equal to `since` when nothing new |

A shell helper can read it with `od -An -tu1` (busybox has `od`); a text variant (`&fmt=txt`: space-separated
decimals, one frame per line, first line the header numbers) is trivial to add if `od` is missing on the player.
Sequence numbers start at 1; `since=0` means "give me the latest frames".

## 5. Implementation plan

1. (done here) `server/spectrum.py`: `SpectrumAnalyzer` (Hann window, 2048-point FFT, 40 log bands from 40 Hz to
   16 kHz, bass bands interpolated between bins, dB mapping with a -70 dB floor, fast attack and slow decay), `FrameRing`
   (numbered frames, delay, resync, limit), `decode` for tests. numpy is used when present, pure python otherwise.
   18 unit tests.
2. Pi (owner present, nothing playing): add the disabled fifo output to `mpd.conf`, restart MPD, create a tiny forwarder
   service (reads the fifo, serves raw PCM on a TCP port; started only on demand) in `player/agent/`.
3. Server: `PiPlayer` connects to the forwarder while the TV Player page was polled in the last seconds and MPD plays
   (the page poll is the "someone is looking" signal); enables/disables the output; feeds `SpectrumAnalyzer` ->
   `FrameRing`; new route `/api/tv/spectrum`. Stop and drop the connection two seconds after the last poll.
4. Player page: a `TvScene` bar widget fed by a helper loop (shell + curl), drawn only while the Player page is visible.
5. Bench: DSD64/DSD256, 7.1 PCM 192 kHz, and 16/44.1 FLAC: record Pi CPU, MPD underruns (none expected), and calibrate
   the delay. Abort criterion: any audible glitch or ALSA underrun on the USB output.
6. Renderers later, if wanted: either a Roon/AirPlay-specific tap (shairport can write a pipe, but not alongside alsa)
   or the snd-aloop tee, each on its own bench.

## 6. Open questions for the owner

* Accept an MPD restart (nothing playing) to add the fifo output, and a small forwarder service on the Pi?
* Is a spectrum for MPD playback only (no AirPlay/Roon/Spotify/Tidal) acceptable for the first version?
* DSD: analyse it (more Pi CPU) or show no spectrum for DSD?
* Bar style: 40 bars, peak-hold caps? (cosmetic; the data allow either)
* What NAS model runs the server (CPU)? Decides server-side versus Pi-side analysis.
