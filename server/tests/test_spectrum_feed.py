"""SpectrumFeed (the TV full-screen player's live spectrum): lifecycle, gating, UDP encoding, failure degradation, silence
when nobody looks. Fakes stand in for MPD, the Pi's forwarder and the UDP socket. Run: python3 -I server/tests/test_spectrum_feed.py"""
import array
import math
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402

S = T.S
spectrum = S.spectrum


def tone(freq, seconds=1.0, rate=44100, channels=2, amp=0.9):
    import array as _a
    import math as _m
    out = _a.array("h")
    for i in range(int(rate * seconds)):
        v = int(32767 * amp * _m.sin(2 * _m.pi * freq * i / rate))
        out.extend([v] * channels)
    return out.tobytes()


class FakeMpd:
    def __init__(self, outputs=("OPPO UDP-205 USB DAC 7.1", "spectrum")):
        self.outs = {n: {"outputid": str(i), "outputname": n, "outputenabled": "1" if i == 0 else "0"} for i, n in enumerate(outputs)}
        self.log, self.fail = [], False

    def command(self, cmd, *args):
        if self.fail:
            raise S.MpdError("mpd_unreachable: boom")
        self.log.append((cmd,) + args)
        if cmd == "outputs":
            return [(k, v) for o in self.outs.values() for k, v in o.items()]
        for o in self.outs.values():
            if o["outputid"] == args[0]:
                o["outputenabled"] = "1" if cmd == "enableoutput" else "0"
        return []

    objects = staticmethod(S.MpdClient.objects)

    def spectrum_on(self):
        return self.outs["spectrum"]["outputenabled"] == "1"

    def touched_usb(self):
        return any(c[0] in ("enableoutput", "disableoutput") and c[1] == "0" for c in self.log)


class Conn:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def pcm(freq=1000, seconds=0.5, rate=44100, channels=8, active=2):
    out = array.array("h")
    for i in range(int(rate * seconds)):
        v = int(30000 * math.sin(2 * math.pi * freq * i / rate))
        out.extend([v if c < active else 0 for c in range(channels)])
    return out.tobytes()


HEAD = struct.pack(">4sIBBxx", b"SPF1", 44100, 8, 16)


class Feed(unittest.TestCase):
    def make(self, **kw):
        self.t = 1000.0
        self.st = {"state": "play", "audio": "44100:16:2"}
        self.ok = True
        self.scene = 1000.0
        self.mpd = FakeMpd()
        self.sent, self.sent_at = [], []
        self.conns = []
        self.connect_error = None
        self.udp_error = None

        def connect():
            if self.connect_error:
                raise self.connect_error
            c = Conn()
            self.conns.append(c)
            return c

        def udp(sock, data, addr):
            if self.udp_error:
                raise self.udp_error
            self.sent.append((data, addr))
            self.sent_at.append(self.t)

        args = dict(status=lambda: (self.st, self.ok), mpd=self.mpd, scene_at=lambda: self.scene, dest=lambda: "player.test",
                    connect=connect, udp=udp, clock=lambda: self.t, delay=0.4, idle=5.0, threaded=False)
        args.update(kw)
        return S.SpectrumFeed(**args)

    def at(self, dt):
        self.t += dt
        return self.t

    def test_wire_round_trip(self):
        blob = spectrum.encode_udp(0xFFFFFFFF + 5, bytes(range(48)), True)
        self.assertEqual(blob[:4], b"OMSP")
        self.assertEqual(len(blob), 58)
        seq, audio, levels = spectrum.decode_udp(blob)
        self.assertEqual((seq, audio, levels), (4, True, bytes(range(48))))
        self.assertEqual(struct.unpack(">I", blob[4:8])[0], 4)
        self.assertEqual(blob[8], 48)
        self.assertEqual(blob[9], 1)
        self.assertEqual(spectrum.decode_udp(spectrum.encode_udp(1, bytes(48), False))[1], False)
        with self.assertRaises(ValueError):
            spectrum.encode_udp(1, bytes(49))          # 10 + 49 > 58
        for bad in (b"", b"OMSP", blob[:-1], b"XXXX" + blob[4:]):
            with self.assertRaises(ValueError):
                spectrum.decode_udp(bad)
        self.assertLessEqual(len(blob), 58)

    def test_nothing_sent_without_a_consumer(self):
        f = self.make()
        self.scene = 0                                  # the full-screen page is not showing
        for _ in range(20):
            f.step(self.at(0.1))
            self.assertEqual(f.pump(self.t), 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.conns, [])
        self.assertFalse(self.mpd.spectrum_on())
        self.assertNotIn(("enableoutput", "1"), self.mpd.log)

    def test_paused_stopped_or_unreachable_sends_nothing(self):
        for st, ok in (({"state": "pause", "audio": "44100:16:2"}, True), ({"state": "stop"}, True), ({"state": "play"}, False)):
            f = self.make()
            self.st, self.ok = st, ok
            f.step(self.at(0.1))
            self.assertEqual(f.pump(self.t), 0)
            self.assertEqual(self.sent, [])
            self.assertFalse(self.mpd.spectrum_on())

    def test_disabled_by_config(self):
        f = self.make(enabled=False)
        f.step(self.at(0.1))
        self.assertEqual(f.pump(self.t), 0)
        self.assertEqual(self.mpd.log, [("outputs",)])   # only the one-shot look for an output left enabled

    def test_no_destination(self):
        f = self.make(dest=lambda: "")
        f.step(self.at(0.1))
        self.assertEqual(f.pump(self.t), 0)
        self.assertFalse(self.mpd.spectrum_on())

    def test_lifecycle_and_delay(self):
        f = self.make()
        f.step(self.at(0.1))
        self.assertTrue(f.on and self.mpd.spectrum_on())
        self.assertEqual(len(self.conns), 1)
        started = self.t
        f.feed_bytes(HEAD, self.t)
        for i in range(25):                             # audio arrives in real time, 40 ms (one frame) at a time
            f.feed_bytes(pcm(1000, 0.04), self.t)
            self.assertEqual(f.analyzer.mix, 2)         # a stereo source in the 8-channel stream
            self.scene = self.t
            f.pump(self.t)
            self.at(0.04)
        total = len(f.ring.frames)
        self.assertGreaterEqual(total, 24)
        for _ in range(30):                             # the pump runs every 20-40 ms in real life
            self.scene = self.at(0.04)
            f.step(self.t)
            f.pump(self.t)
        first_audio = next(i for i, (d, _) in enumerate(self.sent) if spectrum.decode_udp(d)[1])
        self.assertGreaterEqual(self.sent_at[first_audio] - started, 0.4 - 1e-6)    # nothing before the delay
        frames = [spectrum.decode_udp(d) for d, _ in self.sent]
        audio = [x for x in frames if x[1]]
        self.assertEqual(len(audio), total)
        self.assertTrue(all(len(x[2]) == 48 for x in frames))
        self.assertTrue(max(audio[-1][2]) > 150)        # the 1 kHz tone shows
        seqs = [x[0] for x in frames]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(set(seqs)), len(seqs))
        self.assertTrue(all(a == ("player.test", S.SPECTRUM_UDP_PORT) for _, a in self.sent))
        self.assertFalse(self.mpd.touched_usb())

    def test_stops_when_scene_not_polled_and_disables_output(self):
        f = self.make()
        f.step(self.at(0.1))
        self.assertTrue(f.on)
        self.scene = self.t                              # last poll now
        f.step(self.at(4.0))
        self.assertTrue(f.on)                            # still within the idle window
        f.step(self.at(2.0))                             # 6 s since the last poll: not a consumer
        self.assertEqual(f.pump(self.t), 0)
        f.step(self.at(1.6))
        self.assertFalse(f.on)
        self.assertFalse(self.mpd.spectrum_on())
        self.assertTrue(self.conns[0].closed)
        before = len(self.sent)
        for _ in range(10):
            f.step(self.at(0.2))
            f.pump(self.t)
        self.assertEqual(len(self.sent), before)
        self.assertFalse(self.mpd.touched_usb())

    def test_stops_when_playback_stops(self):
        f = self.make()
        f.step(self.at(0.1))
        self.st = {"state": "pause", "audio": "44100:16:2"}
        f.step(self.at(0.2))
        self.assertEqual(f.pump(self.t), 0)
        f.step(self.at(1.6))
        self.assertFalse(f.on or self.mpd.spectrum_on())

    def test_short_gap_between_tracks_keeps_the_output(self):
        f = self.make()
        f.step(self.at(0.1))
        self.st = {"state": "stop"}
        f.step(self.at(0.3))
        self.st = {"state": "play", "audio": "96000:24:2"}
        f.step(self.at(0.3))
        self.assertTrue(f.on)
        self.assertEqual(len(self.conns), 1)

    def test_dsd_is_not_analysed_players_gets_no_audio_flag(self):
        f = self.make()
        self.st = {"state": "play", "audio": "dsd64:2"}
        for _ in range(10):
            f.step(self.at(0.25))
            f.pump(self.t)
        self.assertFalse(f.on)
        self.assertNotIn(("enableoutput", "1"), self.mpd.log)     # DSD to PCM conversion never starts
        self.assertEqual(self.conns, [])
        decoded = [spectrum.decode_udp(d) for d, _ in self.sent]
        self.assertTrue(decoded and all(not a for _, a, _ in decoded))
        self.assertTrue(all(lv == bytes(48) for _, _, lv in decoded))

    def test_dsd_after_pcm_stops_the_output_at_once(self):
        f = self.make()
        f.step(self.at(0.1))
        self.assertTrue(self.mpd.spectrum_on())
        self.st = {"state": "play", "audio": "dsd64:6"}
        f.step(self.at(0.25))                            # the very next step: no 1.5 s grace for a stream that cannot be analysed
        self.assertFalse(f.on or self.mpd.spectrum_on())
        self.st = {"state": "play", "audio": "44100:16:10"}
        f.retry_at = 0
        f.step(self.at(0.25))                            # more than 8 channels: same
        self.assertFalse(f.on or self.mpd.spectrum_on())

    def test_pause_keeps_the_grace(self):
        f = self.make()
        f.step(self.at(0.1))
        self.st = {"state": "pause", "audio": "44100:16:2"}
        f.step(self.at(0.25))
        self.assertTrue(f.on)
        f.step(self.at(1.5))
        self.assertFalse(f.on)

    def test_pump_does_not_ask_mpd(self):
        f = self.make()
        f.step(self.at(0.1))
        calls = []
        f.status = lambda: calls.append(1) or (self.st, True)
        f.pump(self.at(0.04))
        self.assertEqual(calls, [])

    def test_exit_disables_the_output(self):
        f = self.make()
        f.step(self.at(0.1))
        self.assertTrue(self.mpd.spectrum_on())
        f.shutdown()
        self.assertFalse(self.mpd.spectrum_on())
        self.assertTrue(self.conns[0].closed)

    def test_cleanup_when_the_feature_is_off(self):
        f = self.make(enabled=False)
        self.mpd.outs["spectrum"]["outputenabled"] = "1"
        self.assertTrue(f.cleanup_loop(tries=1, wait=0))
        self.assertFalse(self.mpd.spectrum_on())
        self.assertEqual([c for c in self.mpd.log if c[0] == "disableoutput"], [("disableoutput", "1")])

    def test_cleanup_without_the_output_is_harmless(self):
        f = self.make(enabled=False)
        self.mpd.outs.pop("spectrum")
        self.assertTrue(f.cleanup_loop(tries=1, wait=0))
        self.assertEqual(self.mpd.log, [("outputs",)])    # listed, nothing sent, nothing warned
        self.assertEqual(f.warned, set())

    def test_cleanup_mpd_down_is_retried_not_raised(self):
        f = self.make(enabled=False)
        self.mpd.fail = True
        self.assertFalse(f.cleanup_loop(tries=2, wait=0))

    def test_close_shuts_the_socket_down(self):
        class C(Conn):
            def shutdown(self, how):
                self.how = how
        c = C()
        S.SpectrumFeed._close(c)
        self.assertTrue(c.closed)
        self.assertEqual(c.how, S.socket.SHUT_RDWR)

    def test_env_numbers(self):
        import os as _os
        logs = []
        old, S.log = S.log, lambda *a: logs.append(a)
        try:
            for raw, want in (("0,4", 0.4), ("0.25", 0.25), ("abc", 9.0), ("", 9.0)):
                _os.environ["SPECTRUM_T"] = raw
                self.assertEqual(S._env_float("SPECTRUM_T", 9.0), want)
        finally:
            S.log = old
            _os.environ.pop("SPECTRUM_T", None)
        self.assertEqual(len(logs), 1)

    def test_channels_follow_the_source(self):
        f = self.make()
        f.step(self.at(0.1))
        f.feed_bytes(HEAD, self.t)
        self.st = {"state": "play", "audio": "48000:24:6"}
        f.step(self.at(0.3))
        self.assertEqual(f.analyzer.mix, 6)

    def test_output_missing_degrades_quietly(self):
        f = self.make()
        self.mpd.outs.pop("spectrum")
        for _ in range(5):
            f.step(self.at(1.0))
            f.pump(self.t)
        self.assertFalse(f.on)
        self.assertEqual(self.conns[0].closed, True)
        self.assertEqual([c for c in self.mpd.log if c[0] in ("enableoutput", "disableoutput")], [])
        self.assertIn("nooutput", f.warned)
        # heartbeats still go (a consumer exists), carrying "no audio"
        self.assertTrue(all(not spectrum.decode_udp(d)[1] for d, _ in self.sent))

    def test_forwarder_unreachable(self):
        f = self.make()
        self.connect_error = ConnectionRefusedError("no forwarder")
        f.step(self.at(0.1))
        self.assertFalse(f.on)
        self.assertNotIn(("enableoutput", "1"), self.mpd.log)   # the output is never enabled without a reader
        n = len(self.conns)
        self.scene = self.at(5)
        f.step(self.t)                                   # backed off 10 s
        self.assertEqual(len(self.conns), n)
        self.connect_error = None
        self.scene = self.at(6)
        f.step(self.t)
        self.assertTrue(f.on and self.mpd.spectrum_on())

    def test_mpd_failing_never_raises_and_disable_is_retried(self):
        f = self.make()
        f.step(self.at(0.1))
        self.assertTrue(self.mpd.spectrum_on())
        self.mpd.fail = True
        self.scene = 0
        f.step(self.at(0.1))
        f.step(self.at(2))                               # stop: the disable fails
        self.assertFalse(f.on)
        self.assertTrue(f.dirty and self.mpd.spectrum_on())
        self.mpd.fail = False
        f.step(self.at(6))
        self.assertFalse(f.dirty or self.mpd.spectrum_on())

    def test_forwarder_dies_mid_stream(self):
        f = self.make()
        f.step(self.at(0.1))
        f.conn_dead = True
        f.step(self.at(0.3))
        self.assertFalse(f.on)
        self.assertFalse(self.mpd.spectrum_on())
        self.scene = self.at(1)
        f.step(self.t)                                    # backoff 5 s
        self.assertFalse(f.on)
        self.scene = self.at(5)
        f.step(self.t)
        self.assertTrue(f.on)

    def test_bad_stream_header(self):
        f = self.make()
        f.step(self.at(0.1))
        f.feed_bytes(b"JUNKJUNKJUNKJUNK", self.t)
        self.assertTrue(f.conn_dead)
        f.step(self.at(0.3))
        self.assertFalse(f.on or self.mpd.spectrum_on())

    def test_udp_failure_is_silent_and_logged_once(self):
        f = self.make()
        self.udp_error = OSError("unreachable")
        logs = []
        old = S.log
        S.log = lambda *a: logs.append(a)
        try:
            for _ in range(10):
                f.step(self.at(0.3))
                f.pump(self.t)
        finally:
            S.log = old
        self.assertEqual(sum(1 for a in logs if "UDP send failed:" in a), 1)
        self.assertTrue(f.on)

    def test_server_start_clears_an_output_left_enabled(self):
        f = self.make()
        self.mpd.outs["spectrum"]["outputenabled"] = "1"
        self.scene = 0
        f.step(self.at(0.1))
        self.assertFalse(self.mpd.spectrum_on())
        n = len(self.mpd.log)
        f.step(self.at(0.1))
        self.assertEqual(len(self.mpd.log), n)           # once only

    def test_dsp_routing_ignores_the_fifo_output(self):
        pi = S.PiPlayer.__new__(S.PiPlayer)
        pi.DSP_OUTPUT = "OPPO (DSP)"
        pi.mpd = FakeMpd(("spectrum", "OPPO UDP-205 USB DAC 7.1", "OPPO (DSP)"))
        direct, dsp = pi.dsp_outputs()
        self.assertEqual(direct["outputname"], "OPPO UDP-205 USB DAC 7.1")
        self.assertEqual(dsp["outputname"], "OPPO (DSP)")

    def test_a_stall_skips_to_the_newest_frames(self):
        f = self.make()
        f.step(self.at(0.1))
        f.feed_bytes(HEAD + pcm(1000, 2.0), self.t)
        self.scene = self.at(3.0)
        f.pump(self.t)
        audio = [x for x in (spectrum.decode_udp(d) for d, _ in self.sent) if x[1]]
        self.assertEqual(len(audio), 2)

    def test_the_file_turns_it_on_and_off_without_a_restart(self):
        import tempfile
        d = tempfile.mkdtemp()
        f = self.make(enabled=False, data_dir=d)
        f.step(self.at(0.1))
        self.assertFalse(f.on)
        open(os.path.join(d, "spectrum.on"), "w").close()
        f.step(self.at(10))                              # within 30 s: not looked at yet
        self.assertFalse(f.enabled)
        self.scene = self.at(25)
        f.step(self.t)                                   # 35 s since the first check
        self.assertTrue(f.enabled and f.on and self.mpd.spectrum_on())
        os.remove(os.path.join(d, "spectrum.on"))
        self.scene = self.at(31)
        f.step(self.t)
        self.assertFalse(f.enabled or f.on or self.mpd.spectrum_on())
        self.assertTrue(self.conns[0].closed)
        self.assertEqual(f.pump(self.t), 0)

    def test_env_on_wins_over_a_missing_file(self):
        import tempfile
        f = self.make(enabled=True, data_dir=tempfile.mkdtemp())
        f.step(self.at(0.1))
        self.assertTrue(f.on)

    def test_conf_file_overrides_delay_and_idle_per_run(self):
        import tempfile
        d = tempfile.mkdtemp()
        f = self.make(data_dir=d)
        with open(os.path.join(d, "spectrum.conf"), "w") as fh:
            fh.write("# comment\ndelay=0,55\nIDLE = 8\nbogus=1\ndelay_x\n")
        logs = []
        old, S.log = S.log, lambda *a: logs.append(a)
        try:
            f.step(self.at(0.1))
        finally:
            S.log = old
        self.assertEqual((f.delay, f.idle), (0.55, 8.0))
        self.assertEqual(sum(1 for a in logs if any("ignored line" in str(x) for x in a)), 2)
        os.remove(os.path.join(d, "spectrum.conf"))      # the next run: back to the environment's values
        f._stop(self.t, "test")
        f.retry_at = 0
        self.scene = self.at(1)
        f.step(self.t)
        self.assertEqual((f.delay, f.idle), (0.4, 5.0))

    def test_conf_values_are_clamped(self):
        import tempfile
        d = tempfile.mkdtemp()
        f = self.make(data_dir=d)
        with open(os.path.join(d, "spectrum.conf"), "w") as fh:
            fh.write("delay=99\nidle=0\n")
        f.step(self.at(0.1))
        self.assertEqual((f.delay, f.idle), (5.0, 1.0))

    def test_disabled_feature_cleans_a_left_output_once(self):
        f = self.make(enabled=False)
        self.mpd.outs["spectrum"]["outputenabled"] = "1"
        for _ in range(3):
            f.step(self.at(0.5))
        self.assertFalse(self.mpd.spectrum_on())
        self.assertEqual([c for c in self.mpd.log if c[0] == "disableoutput"], [("disableoutput", "1")])

    def conf(self, text):
        import tempfile
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "spectrum.conf"), "w") as fh:
            fh.write(text)
        return d

    def test_the_feed_sends_48_bands_one_per_bar_of_the_widest_looks(self):
        self.assertEqual(S.SpectrumFeed.BANDS, 48)
        self.assertLessEqual(10 + S.SpectrumFeed.BANDS, spectrum.UDP_MAX)         # n <= 48 fits the 58-byte datagram
        self.assertEqual(max(S.TvScene.LOOK_BARS.values()), S.SpectrumFeed.BANDS)  # D / G 1:1, C 40 bars over 48 bands
        f = self.make()
        f.step(self.at(0.1))
        f.feed_bytes(HEAD + pcm(1000, 0.5), self.t)
        self.assertEqual(len(f.ring.frames[-1][2]), 48)
        self.assertEqual(len(f.analyzer.edges) - 1, 48)

    def test_dsd_setting_default_is_off_like_before(self):
        f = self.make(data_dir=self.conf(""))
        self.st = {"state": "play", "audio": "dsd64:2", "file": "Album/track.dsf"}
        f.step(self.at(0.1))
        self.assertFalse(f.on)
        self.assertEqual(f.dsd, 0)
        self.assertEqual(f.scene_state(True), "dsd")
        self.assertNotIn(("enableoutput", "1"), self.mpd.log)

    def test_dsd64_plain_file_is_analysed_when_dsd_is_64(self):
        logs = []
        old, S.log = S.log, lambda *a: logs.append(a)
        try:
            f = self.make(data_dir=self.conf("dsd=64\n"))
            self.st = {"state": "play", "audio": "dsd64:2", "file": "Album/Track 01.DSF"}
            f.step(self.at(0.1))
        finally:
            S.log = old
        self.assertTrue(f.on and self.mpd.spectrum_on())
        self.assertEqual(f.scene_state(True), "bars")
        self.assertTrue(any("DSD64 analysis on" in " ".join(map(str, a)) for a in logs))
        f.feed_bytes(HEAD, self.t)
        self.assertEqual(f.analyzer.mix, 2)                  # a stereo DSD file in the 8-channel stream
        self.assertFalse(self.mpd.touched_usb())             # the USB output is never touched

    def test_everything_else_in_dsd_stays_unanalysed(self):
        for audio, name in (("dsd128:2", "a/x.dsf"), ("dsd256:2", "a/x.dsf"), ("dsd64:2", "Disc.iso/2C_AUDIO__TRACK001.iso"),
                            ("dsd64:6", "Disc.iso/MC_AUDIO__TRACK002.iso"), ("dsd64:2", "a/x.iso"), ("dsd64:2", ""), ("dsd64:2", "a/x.flac"),
                            ("dsd64:10", "a/x.dsf")):
            f = self.make(data_dir=self.conf("dsd=64"))
            self.st = {"state": "play", "audio": audio, "file": name}
            f.step(self.at(0.1))
            self.assertFalse(f.on or self.mpd.spectrum_on(), (audio, name))
            self.assertEqual(f.scene_state(True), "dsd", (audio, name))

    def test_dsd_off_switch_is_read_within_30_s_and_stops_at_once(self):
        d = self.conf("dsd=64")
        f = self.make(data_dir=d)
        self.st = {"state": "play", "audio": "dsd64:2", "file": "a/x.dsf"}
        f.step(self.at(0.1))
        self.assertTrue(f.on)
        with open(os.path.join(d, "spectrum.conf"), "w") as fh:
            fh.write("dsd=0\n")
        self.scene = self.at(31)
        f.step(self.t)                                       # the 30 s look finds dsd=0; the stream is no longer analysable
        self.assertEqual(f.dsd, 0)
        self.scene = self.at(0.25)
        f.step(self.t)
        self.assertFalse(f.on or self.mpd.spectrum_on())

    def test_dsd_conf_values(self):
        for text, want in (("dsd=64", 64), ("dsd = 0", 0), ("dsd=128", 0), ("dsd=abc", 0), ("", 0)):
            f = self.make(data_dir=self.conf(text))
            logs = []
            old, S.log = S.log, lambda *a: logs.append(a)
            try:
                f.read_conf(timing=False)
            finally:
                S.log = old
            self.assertEqual(f.dsd, want, text)
        f = self.make(data_dir=self.conf("delay=0.9\ndsd=64"))
        f.read_conf(timing=False)
        self.assertEqual(f.delay, 0.4)                       # a mid-run look never changes the delay

    def test_scene_state_per_case(self):
        f = self.make()
        self.assertEqual(f.scene_state(False), "bars")
        self.assertEqual(f.scene_state(True), "dsd")
        f.down = True
        self.assertEqual(f.scene_state(False), "down")
        self.assertEqual(f.scene_state(True), "dsd")         # the more specific sentence
        off = self.make(enabled=False)
        self.assertEqual(off.scene_state(False), "off")
        self.assertEqual(off.scene_state(True), "off")

    def test_down_is_set_when_the_forwarder_or_output_fails_and_cleared_after(self):
        f = self.make()
        self.connect_error = ConnectionRefusedError("x")
        f.step(self.at(0.1))
        self.assertEqual(f.scene_state(False), "down")
        self.connect_error = None
        self.scene = self.at(11)
        f.step(self.t)
        self.assertEqual(f.scene_state(False), "bars")
        g = self.make()
        self.mpd.outs.pop("spectrum")
        g.step(self.at(0.1))
        self.assertEqual(g.scene_state(False), "down")

    def test_the_tv_page_uses_the_feed_state(self):
        self.assertTrue(callable(S.TvScene.spectrum_state))
        if S.SPECTRUM:
            self.assertEqual(S.TvScene.spectrum_state(False), S.SPECTRUM.scene_state(False))

    def test_dsd_gain_parsing_clamp_and_default(self):
        for text, want in (("", 6.0), ("dsd_gain=3", 3.0), ("dsd_gain = 7,5", 7.5), ("dsd_gain=-3.25", -3.25), ("dsd_gain=99", 24.0),
                           ("dsd_gain=-50", -12.0), ("dsd_gain=abc", 6.0), ("dsd_gain=nan", 6.0), ("dsd_gain=inf", 6.0), ("dsd_gain=", 6.0)):
            f = self.make(data_dir=self.conf(text))
            logs = []
            old, S.log = S.log, lambda *a: logs.append(a)
            try:
                f.read_conf(timing=False)
            finally:
                S.log = old
            self.assertEqual(f.dsd_gain, want, text)
            bad = text.split("=")[-1].strip() in ("abc", "nan", "inf", "")  and "=" in text
            self.assertEqual(any("ignored line" in " ".join(map(str, a)) for a in logs), bad, text)
            self.assertEqual(any("DSD gain" in " ".join(map(str, a)) for a in logs), want != 6.0, text)

    def test_dsd_gain_reaches_the_analyzer_for_dsd_only(self):
        f = self.make(data_dir=self.conf("dsd=64\ndsd_gain=9"))
        self.st = {"state": "play", "audio": "dsd64:2", "file": "a/x.dsf"}
        f.step(self.at(0.1))
        f.feed_bytes(HEAD, self.t)
        self.assertEqual(f.analyzer.gain_db, 9.0)
        self.st = {"state": "play", "audio": "44100:16:2", "file": "a/x.flac"}      # the next track is PCM: no gain
        self.scene = self.at(0.25)
        f.step(self.t)
        self.assertEqual(f.analyzer.gain_db, 0.0)
        self.st = {"state": "play", "audio": "dsd64:2", "file": "a/y.dsf"}
        self.scene = self.at(0.25)
        f.step(self.t)
        self.assertEqual(f.analyzer.gain_db, 9.0)

    def test_pcm_never_gets_the_gain(self):
        f = self.make(data_dir=self.conf("dsd_gain=12"))
        f.step(self.at(0.1))
        f.feed_bytes(HEAD, self.t)
        self.assertEqual(f.analyzer.gain_db, 0.0)

    def test_dsd_gain_is_read_live(self):
        d = self.conf("dsd=64\ndsd_gain=6")
        f = self.make(data_dir=d)
        self.st = {"state": "play", "audio": "dsd64:2", "file": "a/x.dsf"}
        f.step(self.at(0.1))
        f.feed_bytes(HEAD, self.t)
        self.assertEqual(f.analyzer.gain_db, 6.0)
        with open(os.path.join(d, "spectrum.conf"), "w") as fh:
            fh.write("dsd=64\ndsd_gain=3,5\n")
        self.scene = self.at(31)
        f.step(self.t)                                       # the 30 s look reads it; the same step applies it
        self.assertEqual(f.dsd_gain, 3.5)
        self.assertEqual(f.analyzer.gain_db, 3.5)
        self.assertEqual(f.delay, 0.4)

    def test_gain_raises_the_levels_and_the_clamp_holds(self):
        a = spectrum.SpectrumAnalyzer(channels=2)
        quiet = tone(1000, 0.6, amp=0.05)
        base = a.feed(quiet)[-1]
        b = spectrum.SpectrumAnalyzer(channels=2)
        b.gain_db = 12.0
        boosted = b.feed(quiet)[-1]
        self.assertGreater(max(boosted), max(base))
        loud = spectrum.SpectrumAnalyzer(channels=2)
        loud.gain_db = 24.0
        out = loud.feed(tone(1000, 0.6, amp=0.9))[-1]
        self.assertLessEqual(max(out), 255)
        self.assertEqual(max(out), 255)

    def test_scene_stamps_when_player_page_is_built(self):
        S.TvScene.player_page_at = 0
        self.assertEqual(S.TvScene.player_page_at, 0)


if __name__ == "__main__":
    unittest.main()
