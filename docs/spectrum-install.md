# Live spectrum: install, rollback and bench checklist

Everything is off until installed: the server feature needs `SPECTRUM=1`, the Pi needs the files of `player/spectrum/`.
Protocols: `docs/spectrum-protocol.md`. Design and study: `docs/spectrum-study.md`.

## Install (nothing playing, the amplifier at a low volume or off)

On the Pi (as root, repository checked out or copied there):

1. `sudo player/spectrum/install.sh --server-ip <server address> --dry-run` and read it.
2. `sudo player/spectrum/install.sh --server-ip <server address>`: backs up `mpd.conf`, appends the disabled `spectrum`
   fifo output, installs and starts `oppo-spectrum-forward.service`, restarts MPD (refuses if MPD or any ALSA stream is
   playing; `--no-restart` skips it). It prints the output's state at the end (`outputenabled: 0`).
3. Check: `systemctl status oppo-spectrum-forward` is active, `journalctl -u oppo-spectrum-forward -n 5` shows the fifo open.

On the server: set `SPECTRUM=1` (and optionally `SPECTRUM_DELAY`) in the container's environment and restart the container
(when nothing plays). The log says `spectrum: on for the TV full-screen player`. Without the player patch that receives
UDP port 47281, nothing visible happens; the datagrams are dropped by the player.

## Rollback

* Server: unset `SPECTRUM` (or `0`), restart the container. The feed was never started, MPD's output stays off.
* Pi: `sudo player/spectrum/rollback.sh` (nothing playing): removes the output from `mpd.conf`, stops and removes the unit
  and forwarder, restarts MPD. The original conf is kept as `mpd.conf.before-spectrum`.
* If MPD ever remembers the output as enabled (its `state_file` stores it) the server disables it at its next start; or
  `mpc enable`/`disable` by id, or the rollback.

## Bench test (with the owner present, Denon on, volume low, USB output)

1. Baseline: play a stereo FLAC, note `top -b -n1` for mpd and `journalctl -u mpd -f` open in a second terminal.
2. Open the TV page, go to the full-screen player. Within a second the server log shows `spectrum: on`. Listen: any
   click, drop-out or silence when the fifo output is enabled mid-song is a failure: roll back, report. Then leave the
   page: `spectrum: off ...` and the output is disabled (`outputenabled: 0`); again nothing audible.
3. Repeat with a 24/96 and a 24/192 FLAC (MPD resamples for the fifo: note mpd's CPU), a 5.1 or 7.1 source (levels
   should look like a stereo source's, not 4 times lower) and a DSD64/DSD256 or SACD track (no spectrum, output stays
   off, mpd's CPU unchanged).
4. CPU: `top -H` of `spectrum-forward.py` (expect about 1 % or less), the server container (`docker stats`) while the page
   is on the full-screen player (the log's "analysed N s of audio in M s of CPU" at each stop gives the ratio; dev machine:
   about 7 % of a core without numpy). Over 25 % of a core on the NAS: lower the cost (a 1024-point FFT) or run the same
   module on the Pi.
5. Delay: play a click track (one click per second); with the TV recording the screen next to the speakers (a phone
   filming both), compare the bar jump with the sound; adjust `SPECTRUM_DELAY` by the difference (bars early: increase),
   restart the container each time, or do it once on the patch side.
6. Killing the forwarder (`systemctl stop oppo-spectrum-forward`) while the page is on: playback must continue untouched,
   the log says the connection was lost once and the output is disabled within seconds.
7. Page closed, nothing sent: `tcpdump -n udp port 47281` on the server shows nothing while the page is not on the
   full-screen player, 25 packets/s while it is and MPD plays.
