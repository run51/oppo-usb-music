# Live spectrum: wire protocols

Two small protocols carry the TV full-screen player's live spectrum. Constants are in `server/server.py`
(`SPECTRUM_UDP_PORT`, `SPECTRUM_FWD_PORT`, `SPECTRUM_OUTPUT`) and `server/spectrum.py`.

```
MPD (Pi)  --fifo "spectrum", 44100:16:8-->  forwarder (Pi, TCP 47282)  --PCM-->  server (analysis, delay ring)
server  --UDP datagrams, 25/s, port 47281-->  the player's patch (draws the bars)
```

## 1. Server to player: UDP datagrams (the patch receives these)

* Destination: the player's address (the server's `oppo_host` setting), UDP port **47281** (fixed). The patch binds it
  with a non-blocking socket and drains it each tick (keep only the newest datagram; older ones are obsolete).
* One datagram per frame, 25 per second while audio is analysed. All integers big endian. At most 58 bytes (the patch takes 14..58, so up to 48 bands; the server sends 48 and the patch spreads them over the scene's bars: a bar shows the loudest of its bands when there are more bands than bars).

| offset | size | field |
|---|---|---|
| 0 | 4 | magic, ASCII `OMSP` |
| 4 | 4 | `seq` (u32), +1 for every datagram sent (frames and heartbeats alike), wraps at 2^32 |
| 8 | 1 | `n`, number of bands (48 today; 4..48 fits the size limit) |
| 9 | 1 | `flags`: bit0 = audio flowing; other bits 0 (ignore unknown bits) |
| 10 | n | levels, one byte per band, low to high frequency (40 Hz .. 16 kHz, log spaced), 0..255 |

Total length is exactly `10 + n`; drop anything else (wrong magic or length). Total for 48 bands: 58 bytes.

Meaning of the flag:

* bit0 = 1: levels are a live analysis, already delayed to match the sound (the patch draws them as they come).
* bit0 = 0: nothing is analysed (levels are all 0). Sent as a **heartbeat about every 200-250 ms** while a consumer exists, so the
  player knows the server is there. Reasons: the stream is DSD (not analysed by design), the analysis has not started
  yet or the forwarder/output is unavailable. The bars should decay to flat.

When the server sends nothing at all (page not on the full-screen player, MPD paused or stopped, a renderer (AirPlay,
Roon, Spotify, Tidal) playing, feature off), the datagrams simply stop.

Bands and bars: the server sends 48 bands (40 Hz to 16 kHz, log spaced); the scene's `spectrum` line asks for `LOOK_BARS` bars
(D 48, G 48, C 40; patch 1.5.21 or newer: styles 1..3 take 4..48 bars). The patch spreads the bands over the bars: D and G one
band per bar, C the loudest of one or two bands per bar (a bar shows the loudest of its bands when there are more bands than
bars, one band covers several bars when there are fewer). The lowest bands (below about 250 Hz) lie between the same few FFT
bins (21.5 Hz each at the 2048-point FFT), so neighbouring low bars are interpolated and look alike without being identical; a
4096-point FFT would separate them better at about twice the analysis CPU (not done). **Deploy this server build only together with patch 1.5.21**: an older patch (1.5.20
and before) accepts at most 24 bars in the segmented styles and, given more, does not draw the spectrum at all (the line is
ignored; in look G the centre-line box would still be drawn alone).

Segment pitch: the `spectrum` line ends with a pitch in px (`LOOK_PITCH`: D 8, G 8, C 10), e.g. `spectrum 80 544 1760 256 48 <colour> 2 8`.
Patch **1.5.22 or newer** reads it: gap = round(2/7 x pitch) (at least 2 px), slice = the rest, rows = box height // pitch
(D and G 32 rows of 6 + 2 px, C 52 rows of 7 + 3 px; boxes end at y 800 to leave 32 px above the progress bar; G mirrored, centre gap 2 x (gap + 2) around the axis, which holds the
3 px centre-line box). Patch 1.5.21 still draws the line (its `spec_parse` reads the style only and ignores a further field), but
with its own thicker rule (pitch h / 14), so the blocks look as before; patch 1.5.20 and before is as described above
(more than 24 bars: not drawn). Install the server and patch 1.5.22 together to get the thin blocks.

Recommended behaviour in the patch (cosmetic, the patch's choice):

* datagram with bit0 set within the last 0.3 s: draw the bars from the last datagram;
* only bit0 = 0 datagrams recently: bars decay (about 100 ms per step) to a flat baseline; or draw nothing;
* no datagram for 1.5 s: let the bars decay and then hide the box (the page looks like it did before the feature).
  Never keep the last frozen bars on screen.
* `seq` is for diagnostics and reordering (accept `seq` if `(seq - last) mod 2^32` is in 1..2^31); equal or older: drop.
* The scene's `spectrum x y w h bands colour` line (see `player/omenu/scene.md`) only says where the box is.

The server sends only while the TV page is open and polling the scene **and** that scene is the full-screen player **and**
MPD plays (MPD's state is `play`; the server does not check whether a renderer holds the DAC at the same time: it relies on MPD not
playing then). It stops 5 s after the last scene poll (`SPECTRUM_IDLE`).

## 2. Pi forwarder to server: TCP stream (server side reads it; the patch does not use it)

TCP port **47282** on the Pi (the address of the USB player setting `pi_host`). One client at a time (the server). 12-byte
header, then raw PCM until either side closes:

| offset | size | field |
|---|---|---|
| 0 | 4 | `SPF1` |
| 4 | 4 | sample rate (u32 BE), 44100 |
| 8 | 1 | channels, 8 |
| 9 | 1 | bits per sample, 16 (signed little endian, interleaved) |
| 10 | 2 | zero |

The forwarder drains MPD's fifo at all times (data is thrown away without a client). Who may connect is the install's
`--allow` list (`--server-ip`); without a list, any client on the network can read it (`--any`).

## 3. Server settings

Turned on by `SPECTRUM=1` in the environment **or** the empty file `spectrum.on` in the data folder (checked every 30 s). Values:
the environment variables below, overridden by the lines `delay=` / `idle=` of `spectrum.conf` in the data folder (read at the
start of each run).

| variable / conf key | default | meaning |
|---|---|---|
| `SPECTRUM` | `0` | `1` turns the feature on (as does the file `spectrum.on`) |
| `SPECTRUM_DELAY` / `delay` | `0.4` | seconds the frames are held back to match the sound (0..5; calibrate with a click track) |
| `SPECTRUM_IDLE` / `idle` | `5` | seconds without a scene poll on the full-screen page before it stops (1..600) |
| `dsd` (conf only) | `0` | `64`: also analyse plain DSD64 files; `0`: never (DSD128+, SACD images and every other DSD are never analysed). Looked at every 30 s and at each run start, so `dsd=0` is an easy off switch |
| `dsd_gain` (conf only) | `6.0` | dB added to the levels of DSD streams only (MPD's DSD-to-PCM conversion comes out about 6 dB under a PCM file's); -12..+24, decimal comma accepted, a bad value is ignored with a log line (the default stays). Looked at every 30 s and at each run start, applied at once: tune it while a DSD file plays. PCM is never touched, the level mapping's clamp (0..255) is unchanged |

## 4. What plays what

| source | spectrum |
|---|---|
| MPD, PCM (files, casts through upmpdcli, Tidal/radio through MPD) | yes |
| MPD, DSD64 plain files (`.dsf` / `.dff`) | only with `dsd=64` in `spectrum.conf` (default `0`): MPD converts the DSD to 44.1 kHz PCM for the fifo output (some CPU on the Pi), the USB output stays native DSD; otherwise as the next row |
| MPD, other DSD (DSD128 and more, SACD images `.iso`: sacdiso, zones, DST) and DSD with `dsd=0` | no (the fifo output is not enabled: no conversion cost); datagrams with bit0 = 0; the scene drops its `spectrum` line (and the G centre line) and shows a sentence in the bars' area: "DSD : pas d'analyse du spectre" / "DSD: no spectrum analysis" |
| Analysis unavailable (forwarder or output failed) | the scene shows "Analyse du spectre indisponible" / "Spectrum analysis unavailable" instead of the bars until the next successful start; feature off: no `spectrum` line, nothing drawn |
| AirPlay, Roon, Spotify, Tidal Connect | no (they open the DAC directly); no datagrams, the box stays hidden |

MPD's channel handling for the fifo (44100:16:8): MPD converts every source to the output's format; a source with fewer
channels is padded with silence (so the server only averages, in amplitude, the first N channels, N taken from MPD's `audio` status), a
source with more than 8 channels is not analysed. The conversion rules were not verified on the bench (see the checklist).
