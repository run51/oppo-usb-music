"""The full-screen page's three looks (mock-up layouts D, C, G): yellow cycles them (kept in the data folder), the spectrum line
and the geometry of each, the cover never on the bars, long titles fitted, the bars' accent colour from the cover.
Run: python3 -I server/tests/test_tv_spectrum_style.py"""
import copy
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_tv_fullscreen as F    # noqa: E402

S = F.S
ORIG_ACCENT = S.TvImages.__dict__["accent"]


def inter(a, b):
    """Do two (x, y, w, h) rectangles overlap?"""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


class Looks(unittest.TestCase):
    def setUp(self):
        self.pi = F.FakePi()
        self.accent = None
        for p in (mock.patch.object(S, "PI", self.pi), mock.patch.object(S, "LIB", F.Lib()),
                  mock.patch.object(S.TvScene, "act", lambda what, fn, *a: fn(*a)),
                  mock.patch.object(S.TvScene, "settle", lambda force=False: None),
                  mock.patch.object(S.TvScene, "spectrum_state", staticmethod(lambda dsd: "dsd" if dsd else "bars")),   # the live feed is not part of these tests
                  mock.patch.object(S.TvScene, "pixel_shift", staticmethod(lambda now: (0, 0))),
                  mock.patch.object(S.TvImages, "accent", staticmethod(lambda key: self.accent))):
            p.start()
            self.addCleanup(p.stop)
        self.saved = copy.deepcopy(S.TvScene.state)
        S.TvScene.state.update(section="home", focus="now-card", stack=[], rows={}, q="")
        self.addCleanup(S.TvScene.state.update, self.saved)
        self.addCleanup(setattr, S.TvScene, "look", S.TvScene.look)
        try:
            os.remove(S.TvScene._style_file())
        except OSError:
            pass
        S.TvScene.look = None
        S.TvScene.key("ok", "now-card")

    def scene(self):
        return S.TvScene.build("en")[0]

    def lines(self, prefix):
        return [l for l in self.scene().splitlines() if l.startswith(prefix)]

    def go(self, look):
        S.TvScene.look = look
        return self.scene()

    def geometry(self, look):
        """Rectangles of the cover, the spectrum box and every text / the item of the scene of that look."""
        text = self.go(look)
        spec = [int(v) for v in [l for l in text.splitlines() if l.startswith("spectrum ")][0].split()[1:5]]
        item = [int(v) for v in [l for l in text.splitlines() if l.startswith("item ")][0].split()[1:5]]
        txts = [(int(l.split()[2]), int(l.split()[3]), int(l.split()[4]), int(l.split()[5]), l) for l in text.splitlines() if l.startswith("txt ")]
        return text, spec, item, txts

    def test_default_is_D_and_the_cycle_is_D_C_G(self):
        self.assertEqual(self.lines("spectrum "), ["spectrum 80 544 1760 256 48 9ccaff 2 8"])
        self.assertEqual(S.TvScene.look, "D")
        seen = []
        for _ in range(4):
            S.TvScene.key("yellow", "fs")
            seen.append(S.TvScene.look)
        self.assertEqual(seen, ["C", "G", "D", "C"])
        self.assertEqual(S.TvScene.state["stack"][-1]["t"], "player")      # yellow is no section on that page
        self.assertEqual(S.TvScene.state["section"], "home")

    def test_yellow_elsewhere_is_still_the_tidal_section(self):
        S.TvScene.state["stack"] = []
        S.TvScene.key("yellow", "")
        self.assertEqual(S.TvScene.state["section"], "tidal")

    def test_persistence_and_migration(self):
        S.TvScene.key("yellow", "fs")
        with open(S.TvScene._style_file()) as f:
            self.assertEqual(f.read(), "C")
        S.TvScene.look = None
        self.assertEqual(S.TvScene.load_look(), "C")
        for old in ("0", "1", "junk", "", "x"):
            with open(S.TvScene._style_file(), "w") as f:
                f.write(old)
            self.assertEqual(S.TvScene.load_look(), "D", old)         # the two-style versions' values: the default
        os.remove(S.TvScene._style_file())
        self.assertEqual(S.TvScene.load_look(), "D")

    def test_spectrum_line_of_each_look(self):
        self.assertIn("spectrum 80 544 1760 256 48 9ccaff 2 8", self.go("D"))
        self.assertIn("spectrum 820 280 1020 520 40 9ccaff 2 10", self.go("C"))
        self.assertIn("spectrum 80 544 1760 256 48 9ccaff 3 8", self.go("G"))     # mirrored segmented

    def test_look_G_has_its_centre_line_box(self):
        text = self.go("G")
        boxes = [l for l in text.splitlines() if l.startswith("box ")]
        self.assertEqual(boxes, ["box 0 80 671 1760 3 4d9ccaff"])       # y = 544 + 256 / 2 - 1, inside the spectrum box
        self.accent = "e8a050"
        self.assertIn("box 0 80 671 1760 3 4de8a050", self.go("G").splitlines())
        for look in ("D", "C"):
            self.assertEqual([l for l in self.go(look).splitlines() if l.startswith("box ")], [])
        _, spec, item, _ = self.geometry("G")
        x, y, w, h = 80, 671, 1760, 3
        self.assertTrue(spec[0] <= x and x + w <= spec[0] + spec[2] and spec[1] <= y and y + h <= spec[1] + spec[3])
        gap = max(2, round(2 * S.TvScene.LOOK_PITCH["G"] / 7))
        axis = spec[1] + spec[3] // 2                                    # the patch's centre gap: gap + 2 px each side
        self.assertTrue(axis - (gap + 2) <= y and y + h <= axis + (gap + 2), (axis, gap))
        self.assertFalse(inter(item, (x, y, w, h)))                      # not on the cover
        self.assertIn("bar 1 80 836 1760 10 ffffffff 5", self.go("G"))   # the progress bar takes the next slot
        with mock.patch.object(S.TvScene, "pixel_shift", staticmethod(lambda now: (4, -4))):
            self.assertIn("box 0 84 667 1760 3 4de8a050", self.go("G").splitlines())

    def test_geometry_table(self):
        for look, cover, box in (("D", (80, 60, 460, 460), (80, 544, 1760, 256)), ("C", (60, 60, 720, 720), (820, 280, 1020, 520)),
                                 ("G", (80, 60, 460, 460), (80, 544, 1760, 256))):
            text, spec, item, txts = self.geometry(look)
            self.assertEqual(tuple(item), cover, look)
            self.assertEqual(tuple(spec), box, look)

    def test_cover_never_overlaps_the_bars_nor_the_texts_the_bars(self):
        for look in S.TvScene.LOOKS:
            text, spec, item, txts = self.geometry(look)
            self.assertFalse(inter(item, spec), look)
            for x, y, w, h, line in txts:
                if "{e}" in line or "{r}" in line:
                    continue                                              # the times, under the progress bar
                self.assertFalse(inter((x, y, w, h), spec), (look, line))
                self.assertFalse(inter((x, y, w, h), item), (look, line))
            self.assertLessEqual(spec[1] + spec[3], 836)                  # above the progress bar (y 836)
            self.assertLessEqual(item[1] + item[3], 836)
            self.assertTrue(any(l.startswith("bar ") and " 80 836 1760 10 ffffffff 5" in l for l in text.splitlines()))   # the progress line stays

    def test_clear_space_between_the_bars_and_the_progress_bar_and_times(self):
        """At least 24 px of free space between the spectrum box and the progress bar, and the time labels never touch the
        bars, at every pixel-shift position (the progress bar and the labels shift along with the box)."""
        for look in S.TvScene.LOOKS:
            text, spec, item, txts = self.geometry(look)
            lk = S.TvScene.LAYOUTS[look]
            self.assertEqual(spec[3] % S.TvScene.LOOK_PITCH[look], 0, look)           # whole rows, no partial one
            if lk["spec_style"] == 3:
                self.assertEqual(spec[3] % (2 * S.TvScene.LOOK_PITCH[look]), 0, look)  # whole rows in each mirrored half
            times = [(x, y, w, h) for x, y, w, h, line in txts if "{e}" in line or "{r}" in line]
            self.assertEqual(len(times), 2)
            for dx, dy in S.TvScene.SHIFT:
                box = (spec[0] + dx, spec[1] + dy, spec[2], spec[3])
                progress = (80 + dx, 836 + dy, 1760, 10)
                self.assertGreaterEqual(progress[1] - (box[1] + box[3]), 24, (look, dx, dy))
                for t in times:
                    self.assertFalse(inter((t[0] + dx, t[1] + dy, t[2], t[3]), box), (look, dx, dy))
                    self.assertGreaterEqual(t[1] + dy - (box[1] + box[3]), 24, (look, dx, dy))

    def test_everything_stays_on_screen_with_the_shift_and_the_margins(self):
        for look in S.TvScene.LOOKS:
            lk = S.TvScene.LAYOUTS[look]
            for dx, dy in S.TvScene.SHIFT:
                for name, (x, y, w, h) in (("cover", (lk["cover"][0], lk["cover"][1], lk["cover"][2], lk["cover"][2])), ("spectrum", lk["spec"])):
                    self.assertGreaterEqual(x + dx, 40, (look, name))              # the OLED margins already used (40 px)
                    self.assertGreaterEqual(y + dy, 40, (look, name))
                    self.assertLessEqual(x + w + dx, 1920 - 40, (look, name))
                    self.assertLessEqual(y + h + dy, 836 - 4, (look, name))        # above the progress bar, shift included
            tx, tw = lk["x"], lk["w"]
            self.assertLessEqual(tx + tw + 4, 1920 - 40)

    def test_the_boxes_match_the_patch_rows(self):
        """Patch >= 1.5.22: pitch from LOOK_PITCH, gap = round(2/7 x pitch) (min 2), rows = h // pitch; cost = bars x rows."""
        cells = {}
        for look in S.TvScene.LOOKS:
            lk = S.TvScene.LAYOUTS[look]
            h = lk["spec"][3]
            pitch = S.TvScene.LOOK_PITCH[look]
            self.assertTrue(4 <= pitch <= 20, look)
            gap = max(2, round(2 * pitch / 7))
            rows = h // pitch
            bars = S.TvScene.LOOK_BARS[look]
            cells[look] = (bars, rows, pitch, gap, pitch - gap, bars * rows)
            self.assertGreaterEqual(rows, 3)
            if lk["spec_style"] == 3:
                half = (h // 2) // pitch
                self.assertGreaterEqual(half, 3)                                 # rows per half, mirrored
        self.assertEqual(cells["D"], (48, 32, 8, 2, 6, 1536))
        self.assertEqual(cells["G"], (48, 32, 8, 2, 6, 1536))
        self.assertEqual(cells["C"], (40, 52, 10, 3, 7, 2080))
        for look in S.TvScene.LOOKS:
            self.assertTrue(self.go(look).count(" %d\n" % S.TvScene.LOOK_PITCH[look]) >= 1, look)

    def test_bar_counts_are_one_constant_per_look_within_the_patch_limits(self):
        self.assertEqual(set(S.TvScene.LOOK_BARS), set(S.TvScene.LOOKS))
        for look, n in S.TvScene.LOOK_BARS.items():
            lk = S.TvScene.LAYOUTS[look]
            self.assertTrue(4 <= n <= 48, look)                          # the segmented styles accept 4..48 bars (patch 1.5.21)
            slot = lk["spec"][2] / n
            self.assertGreaterEqual(slot, 8)                             # slots of at least 8 px
            gap = max(2, min(12, round(slot * 3 / 20)))
            self.assertGreaterEqual(slot - gap, 4, look)                 # a distinct bar of at least 4 px between two gaps
            self.assertIn("%d %s %d %d" % (n, "9ccaff", lk["spec_style"], S.TvScene.LOOK_PITCH[look]), self.go(look))
            self.assertGreaterEqual(lk["spec"][3], 64)
        with mock.patch.dict(S.TvScene.LOOK_BARS, {"D": 16}):
            self.assertIn("spectrum 80 544 1760 256 16 9ccaff 2 8", self.go("D"))      # tuning it is that one number

    def test_dsd_shows_a_sentence_not_an_empty_box(self):
        """A DSD stream is not analysed: no spectrum line (nor the G centre line), a plain sentence in the bars' area."""
        self.pi.st["chain"]["pi"]["codec"] = "DSD"
        for look, (bx, by, bw, bh) in (("D", (80, 544, 1760, 256)), ("C", (820, 280, 1020, 520)), ("G", (80, 544, 1760, 256))):
            S.TvScene.look = look
            text = self.scene()
            self.assertFalse([l for l in text.splitlines() if l.startswith(("spectrum ", "box "))], look)
            cv = S.TvCanvas()
            S.TvScene.lang = "en"
            S.TvScene.player_page(cv, self.pi.status(), F.Lib.albums["a1"], S.TvScene.T["en"])
            caps = [sh for sh in cv.shapes if sh[0] == "txt" and sh[3] == "DSD: no spectrum analysis"]
            self.assertEqual(len(caps), 1, look)
            self.assertEqual((caps[0][1], caps[0][2]), (bx + bw // 2, by + bh // 2))        # in the middle of the spectrum's area
            self.assertTrue(inter((bx, by, bw, bh), (caps[0][1] - 1, caps[0][2] - 1, 2, 2)))
            S.TvScene.lang = "fr"
            cv = S.TvCanvas()
            S.TvScene.player_page(cv, self.pi.status(), F.Lib.albums["a1"], S.TvScene.T["fr"])
            self.assertIn("DSD : pas d'analyse du spectre", [sh[3] for sh in cv.shapes if sh[0] == "txt"])
        self.pi.st["chain"]["pi"]["codec"] = "PCM"                                     # a PCM track starts: the bars are back
        S.TvScene.look = "G"
        text = self.scene()
        self.assertIn("spectrum 80 544 1760 256 48 9ccaff 3 8", text)
        self.assertIn("box 0 80 671 1760 3 4d9ccaff", text)

    def test_feed_states_down_and_off(self):
        for state, caption in (("down", "Spectrum analysis unavailable"), ("off", None)):
            with mock.patch.object(S.TvScene, "spectrum_state", staticmethod(lambda dsd, st=state: st)):
                for look in S.TvScene.LOOKS:
                    S.TvScene.look = look
                    text = self.scene()
                    self.assertFalse([l for l in text.splitlines() if l.startswith(("spectrum ", "box "))])
                    cv = S.TvCanvas()
                    S.TvScene.lang = "en"
                    S.TvScene.player_page(cv, self.pi.status(), F.Lib.albums["a1"], S.TvScene.T["en"])
                    caps = [sh[3] for sh in cv.shapes if sh[0] == "txt" and "pectrum" in sh[3]]
                    self.assertEqual(caps, [caption] if caption else [])
        S.TvScene.look = "D"
        self.assertIn("spectrum ", self.scene())

    def test_pills_and_mode_stay_above_the_bars_and_right_of_the_cover(self):
        for look in S.TvScene.LOOKS:
            S.TvScene.look = look
            cv = S.TvCanvas()
            S.TvScene.lang = "en"
            S.TvScene.player_page(cv, self.pi.status(), F.Lib.albums["a1"], S.TvScene.T["en"])
            lk = S.TvScene.LAYOUTS[look]
            cx, cy, size, _ = lk["cover"]
            for sh in cv.shapes:
                if sh[0] == "rr" and sh[2] > 140 and sh[3] < 70 and sh[2] != 924 and sh[2] < 500 and sh[1] >= lk["x"] - 1:
                    rect = (sh[1], sh[2], sh[3], sh[4])
                    self.assertFalse(inter(rect, (cx, cy, size, size)), (look, sh[:5]))
                    self.assertFalse(inter(rect, lk["spec"]), (look, sh[:5]))

    def test_long_titles_are_fitted_not_clipped(self):
        long = "Arctic_Monkeys-Do_I_Wanna_Know-SMR"
        font, shown = S.TvScene.fit(long, 1300, (("b2", 66), ("b1", 50), ("b0", 41)))
        self.assertEqual(shown, long)
        self.assertIn(font, ("b2", "b1", "b0"))
        huge = "Very long title " * 12
        font, shown = S.TvScene.fit(huge, 1080, (("b2", 66), ("b1", 50), ("b0", 41)))
        self.assertEqual(font, "b0")
        self.assertTrue(shown.endswith("…") and len(shown) < len(huge))
        self.assertLessEqual(S.TvImages.measure(shown, 41) * 1.06, 1080 + 41)
        self.assertEqual(S.TvScene.fit("", 100, (("b2", 66),)), ("b2", ""))
        self.pi.st["title"] = long + "_" + "x" * 80
        for look in S.TvScene.LOOKS:
            for line in self.go(look).splitlines():
                if line.startswith("txt 1 "):
                    self.assertTrue(line.split(" ", 9)[9].endswith("…") or len(line.split(" ", 9)[9]) < 90)

    def test_hint_texts_mention_the_key(self):
        for lang, word in (("fr", "Jaune : look"), ("en", "Yellow: look")):
            self.assertIn(word, S.TvScene.T[lang]["h_player"])
        cv = S.TvCanvas()
        S.TvScene.lang = "en"
        S.TvScene.hints(cv, S.TvScene.T["en"], "x", "spectrum")
        texts = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        self.assertIn("Look", texts)
        self.assertNotIn("Tidal", texts)

    def test_cover_is_baked_per_look_into_the_background(self):
        keys = {}
        for look in S.TvScene.LOOKS:
            S.TvScene.look = look
            cv = S.TvCanvas()
            S.TvScene.lang = "en"
            with mock.patch.object(S.TvScene, "now_key", staticmethod(lambda st, album: ("a1", ""))):
                S.TvScene.player_page(cv, self.pi.status(), F.Lib.albums["a1"], S.TvScene.T["en"])
            pics = [sh for sh in cv.shapes if sh[0] == "pic"]
            self.assertEqual(len(pics), 1)
            keys[look] = (cv.layout_id(), pics[0][1:])
            self.assertFalse([l for l in cv.lines if l.startswith("img ")])      # no separate cover image
        self.assertEqual(keys["D"], keys["G"])                                   # G is D with other bars: the same background
        self.assertNotEqual(keys["D"][0], keys["C"][0])                          # C has its own cover size and place: its own image
        self.assertEqual(keys["C"][1], (60, 60, 720, 28))

    def test_scene_carries_the_accent_colour(self):
        self.assertIn("48 9ccaff 2", self.go("D"))
        self.accent = "e8a050"
        self.assertIn("spectrum 80 544 1760 256 48 e8a050 2 8", self.go("D"))
        self.assertIn("spectrum 820 280 1020 520 40 e8a050 2 10", self.go("C"))

    def test_accent_from_pixels(self):
        f = S.TvImages.accent_from_pixels
        self.assertIsNone(f([]))
        self.assertIsNone(f([(128, 128, 128)] * 50))                  # grey: the default colour
        self.assertIsNone(f([(0, 0, 0)] * 50))
        self.assertIsNone(f([(20, 18, 22)] * 50))                     # near black
        blue = f([(10, 30, 200)] * 100)
        r, g, b = (int(blue[i:i + 2], 16) for i in (0, 2, 4))
        self.assertTrue(b > r and b > g and b > 180)                  # a blue, brightened to read on dark
        red = f([(200, 20, 20)] * 100)
        self.assertTrue(int(red[0:2], 16) > int(red[2:4], 16) + 60)
        # saturated pixels outweigh a big grey area (weight = saturation squared)
        mixed = f([(120, 120, 120)] * 500 + [(30, 200, 60)] * 40)
        self.assertTrue(int(mixed[2:4], 16) > int(mixed[0:2], 16))
        self.assertEqual(len(mixed), 6)

    def test_accent_is_lazy_and_never_blocks(self):
        S.TvImages.accents.clear()
        with mock.patch.object(S.TvImages, "accent", ORIG_ACCENT):
            self.assertIsNone(S.TvImages.accent(""))
            self.assertIsNone(S.TvImages.accent("a1"))                # first call: the default colour, a thread works
            import time
            for _ in range(50):
                if S.TvImages.accents.get("a1") is not None and not S.TvImages.accent_lock.locked():
                    time.sleep(0.02)
                    break
                time.sleep(0.02)
            self.assertIn("a1", S.TvImages.accents)                   # remembered (here: no cover file, so the default)
            self.assertIsNone(S.TvImages.accent("a1"))
        S.TvImages.accents.clear()

    def test_pixel_shift_keeps_the_look(self):
        with mock.patch.object(S.TvScene, "pixel_shift", staticmethod(lambda now: (4, -4))):
            self.assertIn("spectrum 84 540 1760 256 48 9ccaff 2 8", self.go("D"))
            self.assertIn("spectrum 824 276 1020 520 40 9ccaff 2 10", self.go("C"))


if __name__ == "__main__":
    unittest.main()
