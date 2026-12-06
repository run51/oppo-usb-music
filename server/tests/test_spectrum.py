import array
import math
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import spectrum  # noqa: E402


def tone(freq, seconds=1.0, rate=44100, channels=2, amp=0.9, only=None):
    out = array.array("h")
    for i in range(int(rate * seconds)):
        v = int(32767 * amp * math.sin(2 * math.pi * freq * i / rate))
        for c in range(channels):
            out.append(v if only is None or c == only else 0)
    return out.tobytes()


class Analyzer(unittest.TestCase):
    def test_edges_are_log_spaced(self):
        e = spectrum.band_edges(40, 40, 16000)
        self.assertEqual(len(e), 41)
        ratios = [e[i + 1] / e[i] for i in range(40)]
        self.assertAlmostEqual(min(ratios), max(ratios), places=6)

    def test_frame_rate_and_size(self):
        a = spectrum.SpectrumAnalyzer()
        frames = a.feed(tone(1000, 2.0))
        self.assertEqual(len(frames), 50)
        self.assertTrue(all(len(f) == 40 for f in frames))

    def test_frames_across_odd_chunks(self):
        a = spectrum.SpectrumAnalyzer()
        data = tone(440, 1.0)
        got = []
        for i in range(0, len(data), 1001):          # chunk boundaries inside sample frames
            got += a.feed(data[i:i + 1001])
        self.assertEqual(len(got), 25)

    def test_tone_lands_in_its_band(self):
        for freq in (100, 1000, 8000):
            a = spectrum.SpectrumAnalyzer()
            last = a.feed(tone(freq, 1.0))[-1]
            top = max(range(40), key=lambda i: last[i])
            self.assertLessEqual(a.edges[top] / 1.3, freq)
            self.assertGreaterEqual(a.edges[top + 1] * 1.3, freq)
            self.assertGreater(last[top], 200)

    def test_silence_is_zero(self):
        a = spectrum.SpectrumAnalyzer()
        self.assertEqual(set(b"".join(a.feed(bytes(4 * 44100)))), {0})

    def test_decay_after_signal_stops(self):
        a = spectrum.SpectrumAnalyzer()
        loud = a.feed(tone(1000, 0.5))[-1]
        after = a.feed(bytes(4 * 44100))
        self.assertGreater(max(after[0]), 0)             # still falling, not cut
        self.assertEqual(max(after[-1]), 0)               # and gone after a second
        self.assertLess(max(after[0]), max(loud))

    def test_attack_is_fast_decay_slower(self):
        a = spectrum.SpectrumAnalyzer()
        up = [max(f) for f in a.feed(tone(1000, 0.2))]
        self.assertGreater(up[3], 200)
        down = [max(f) for f in a.feed(bytes(4 * 11025))]
        self.assertGreater(down[0], down[-1])
        self.assertGreater(down[1], 0)

    def test_multichannel_counts_every_channel(self):
        a = spectrum.SpectrumAnalyzer(channels=8)
        last = a.feed(tone(1000, 1.0, channels=8, only=5))[-1]   # a surround channel only
        self.assertGreater(max(last), 100)

    def test_other_rates(self):
        a = spectrum.SpectrumAnalyzer(rate=48000, channels=1)
        self.assertEqual(len(a.feed(tone(2000, 1.0, 48000, 1))), 25)
        a = spectrum.SpectrumAnalyzer(rate=22050, channels=1)    # edges clipped under Nyquist
        self.assertLess(a.edges[-1], 11025)

    def test_reset(self):
        a = spectrum.SpectrumAnalyzer()
        a.feed(tone(1000, 0.5))
        a.reset()
        self.assertEqual(max(a.level), 0.0)

    def test_pure_python_cost(self):
        a = spectrum.SpectrumAnalyzer()
        data = tone(1000, 2.0)
        t = time.time()
        n = len(a.feed(data))
        self.assertLess((time.time() - t) / n, 0.02)             # well under the 40 ms frame budget


class Ring(unittest.TestCase):
    def frames(self, n, v=1):
        return [bytes([v + i] * 40) for i in range(n)]

    def test_roundtrip_and_since(self):
        r = spectrum.FrameRing()
        r.push(self.frames(5), now=100.0)
        bands, fps, flags, last, fr = spectrum.decode(r.encode(0, now=100.5))
        self.assertEqual((bands, fps, last, len(fr)), (40, 25, 5, 5))
        self.assertTrue(flags & spectrum.FLAG_ACTIVE)
        self.assertFalse(flags & spectrum.FLAG_RESYNC)
        self.assertEqual(fr[0], bytes([1] * 40))
        *_, last2, fr2 = spectrum.decode(r.encode(3, now=100.5))
        self.assertEqual((last2, len(fr2)), (5, 2))
        self.assertEqual(fr2[0], bytes([4] * 40))

    def test_nothing_new_keeps_since(self):
        r = spectrum.FrameRing()
        r.push(self.frames(3), now=100.0)
        *_, last, fr = spectrum.decode(r.encode(3, now=100.5))
        self.assertEqual((last, fr), (3, []))

    def test_delay_holds_frames_back(self):
        r = spectrum.FrameRing()
        r.push(self.frames(5), now=100.0)       # frames dated 99.84 .. 100.0
        *_, last, fr = spectrum.decode(r.encode(0, now=100.0, delay=0.5))
        self.assertEqual(fr, [])
        *_, last, fr = spectrum.decode(r.encode(0, now=101.0, delay=0.5))
        self.assertEqual(len(fr), 5)
        *_, last, fr = spectrum.decode(r.encode(0, now=100.4, delay=0.5))   # only the earliest are due
        self.assertTrue(0 < len(fr) < 5)

    def test_resync_when_frames_were_lost_or_server_restarted(self):
        r = spectrum.FrameRing(keep=10)
        r.push(self.frames(30), now=100.0)
        _, _, flags, last, fr = spectrum.decode(r.encode(5, now=100.5))
        self.assertTrue(flags & spectrum.FLAG_RESYNC)
        self.assertEqual(last, 30)
        _, _, flags, _, fr = spectrum.decode(r.encode(999, now=100.5))
        self.assertTrue(flags & spectrum.FLAG_RESYNC)

    def test_idle_flag_and_limit(self):
        r = spectrum.FrameRing()
        r.push(self.frames(80), now=100.0)
        *_, fr = spectrum.decode(r.encode(0, now=100.0, limit=20))
        self.assertEqual(len(fr), 20)
        _, _, flags, _, _ = spectrum.decode(r.encode(80, now=105.0))
        self.assertFalse(flags & spectrum.FLAG_ACTIVE)

    def test_decode_rejects_garbage(self):
        with self.assertRaises(ValueError):
            spectrum.decode(spectrum.HEADER.pack(40, 2, 25, 1 | 16, 9) + b"x")

    def test_body_size_is_compact(self):
        r = spectrum.FrameRing()
        r.push(self.frames(5), now=100.0)       # 200 ms of polling
        self.assertEqual(len(r.encode(0, now=100.5)), 8 + 5 * 40)


if __name__ == "__main__":
    unittest.main()
