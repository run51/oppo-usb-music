# Live spectrum: install, rollback and bench checklist

Everything is off until installed: the server feature needs `SPECTRUM=1`, the Pi needs the files of `player/spectrum/`.
Protocols: `docs/spectrum-protocol.md`. Design and study: `docs/spectrum-study.md`.

## Install (nothing playing, the amplifier at a low volume or off)

On the Pi (as root, repository checked out or copied there):

1. `sudo player/spectrum/install.sh --server-ip <server address> --dry-run` and read it. `--server-ip` (who may read the PCM
   stream) is required the first time; `--any` removes the allow-list (not recommended); a re-run without either keeps the
   previous choice. The unit runs as MPD's real user (read from its systemd unit), and the script checks that `/var/lib/mpd`
   is writable by it.
2. `sudo player/spectrum/install.sh --server-ip <server address>`: backs up `mpd.conf`, appends the disabled `spectrum`
   fifo output, installs and starts `oppo-spectrum-forward.service`, restarts MPD (refuses if MPD or any ALSA stream is
   playing; `--no-restart` skips it). If MPD does not come back, the original `mpd.conf` is restored and MPD restarted again. It prints the output's state at the end (`outputenabled: 0`).
3. Check: `systemctl status oppo-spectrum-forward` is active, `journalctl -u oppo-spectrum-forward -n 5` shows the fifo open.

On the server (no container change, no restart): create the empty file `spectrum.on` in the server's data folder (`DATA_DIR`,
`/data` in the container, e.g. `touch <appdata>/oppo-usb-music/data/spectrum.on`). The feed thread runs from boot whenever the
USB player is configured and idles while the feature is off; it looks for the file every 30 s, so within half a minute the log
says `spectrum: enabled`. `SPECTRUM=1` in the environment does the same (and the file is then not needed). Optional
`spectrum.conf` in the data folder, lines `KEY=VALUE` (`delay=0.4` seconds the frames are held back, `idle=5` seconds without
a scene poll before it stops; decimal comma accepted, `#` comments), read each time a run starts: edit it between songs
while calibrating the delay, no restart. `dsd=64` (default `0`) also analyses plain DSD64 files (`.dsf` / `.dff`): MPD converts them to PCM for the fifo output, so
the Pi spends some CPU (measure it during the bench test: `top` on mpd while a DSD64 file plays); SACD images, DSD128 and
more stay un-analysed (the page then says "DSD : pas d'analyse du spectre"). The log says `spectrum: DSD64 analysis on`;
set `dsd=0` to switch it off (looked at every 30 s, the analysis of a DSD stream stops at once). `dsd_gain=6` (dB, default 6, -12..+24, decimal comma accepted) raises the levels of DSD streams only,
because MPD's DSD-to-PCM conversion comes out about 6 dB lower than a PCM file; edit it while a DSD file plays (looked at every
30 s, applied at once, a log line `spectrum: DSD gain ...` confirms it). Without the player patch that receives UDP port 47281, nothing visible happens;
the datagrams are dropped by the player.

## Rollback

* Server: remove `spectrum.on` (and `spectrum.conf`; unset `SPECTRUM` if it was used). Within 30 s the feed stops, closes the
  forwarder connection and switches the output off. While the feature is off, the server still switches MPD's `spectrum`
  output off once at each start and at a clean exit, the server switches MPD's `spectrum` output off if it finds it enabled (nothing is sent when the
  output does not exist), so a leftover enabled output cannot outlive a run.
* Pi: `sudo player/spectrum/rollback.sh` (nothing playing): removes the output block (both markers must be present, else it
  refuses) from `mpd.conf`, stops and removes the unit and forwarder, restarts MPD. The copy of the conf before the
  removal is kept as `mpd.conf.before-spectrum-rollback`, the original as `mpd.conf.before-spectrum`.
* MPD's `state_file` remembers an enabled output across restarts; the server's cleanup above handles that.

## Bench test (with the owner present, Denon on, volume low, USB output)

1. Baseline: play a stereo FLAC, note `top -b -n1` for mpd and `journalctl -u mpd -f` open in a second terminal.
2. Open the TV page, go to the full-screen player. Within a second the server log shows `spectrum: on`. Listen: any
   click, drop-out or silence when the fifo output is enabled mid-song is a failure: roll back, report. Then leave the
   page: `spectrum: off ...` and the output is disabled (`outputenabled: 0`); again nothing audible.
3. With `dsd=64`: play a DSD64 `.dsf` file (spectrum shows; the USB output must stay native DSD: check the player's display; note mpd's CPU), then DSD128 and a SACD image (the sentence, no spectrum).
   Repeat with a 24/96 and a 24/192 FLAC (MPD resamples for the fifo: note mpd's CPU), a 5.1 or 7.1 source (levels
   should look like a stereo source's, not 4 times lower) and a DSD64/DSD256 or SACD track (no spectrum, output stays
   off, mpd's CPU unchanged).
4. CPU: `top -H` of `spectrum-forward.py` (expect about 1 % or less), the server container (`docker stats`) while the page
   is on the full-screen player (the log's "analysed N s of audio in M s of CPU" at each stop gives the ratio; dev machine:
   about 7 % of a core without numpy). Over 25 % of a core on the NAS: lower the cost (a 1024-point FFT) or run the same
   module on the Pi.
5. Delay: play a click track (one click per second); with the TV recording the screen next to the speakers (a phone
   filming both), compare the bar jump with the sound; adjust `SPECTRUM_DELAY` by the difference (bars early: increase),
   edit `delay=` in `spectrum.conf` (read at the next run: leave the page or pause for a few seconds and come back), or do it once on the patch side.
6. Killing the forwarder (`systemctl stop oppo-spectrum-forward`) while the page is on: playback must continue untouched,
   the log says the connection was lost once and the output is disabled within seconds.
7. Page closed, nothing sent: `tcpdump -n udp port 47281` on the server shows nothing while the page is not on the
   full-screen player, 25 packets/s while it is and MPD plays.
