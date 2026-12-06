"""The full-screen page's spectrum styles: yellow cycles them (kept in the data folder), the scene's spectrum line carries the
style, style 1 sends the cover as its own image over the bars. Run: python3 -I server/tests/test_tv_spectrum_style.py"""
import copy
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_tv_fullscreen as F    # noqa: E402

S = F.S


class Style(unittest.TestCase):
    def setUp(self):
        self.pi = F.FakePi()
        for p in (mock.patch.object(S, "PI", self.pi), mock.patch.object(S, "LIB", F.Lib()),
                  mock.patch.object(S.TvScene, "act", lambda what, fn, *a: fn(*a)),
                  mock.patch.object(S.TvScene, "settle", lambda force=False: None),
                  mock.patch.object(S.TvScene, "pixel_shift", staticmethod(lambda now: (0, 0)))):
            p.start()
            self.addCleanup(p.stop)
        self.saved = copy.deepcopy(S.TvScene.state)
        S.TvScene.state.update(section="home", focus="now-card", stack=[], rows={}, q="")
        self.addCleanup(S.TvScene.state.update, self.saved)
        self.addCleanup(setattr, S.TvScene, "spectrum_style", S.TvScene.spectrum_style)
        try:
            os.remove(S.TvScene._style_file())
        except OSError:
            pass
        S.TvScene.spectrum_style = None
        S.TvScene.key("ok", "now-card")

    def scene(self):
        return S.TvScene.build("en")[0]

    def spectrum_lines(self):
        return [l for l in self.scene().splitlines() if l.startswith("spectrum ")]

    def test_default_is_the_zidoo_look(self):
        self.assertEqual(self.spectrum_lines(), ["spectrum 80 340 1760 490 16 50ffffff 1"])

    def test_yellow_cycles_and_style_0_is_the_old_line(self):
        S.TvScene.key("yellow", "fs")
        self.assertEqual(S.TvScene.spectrum_style, 0)
        self.assertEqual(self.spectrum_lines(), ["spectrum 720 600 1120 216 40 9ccaff"])
        S.TvScene.key("yellow", "fs")
        self.assertEqual(S.TvScene.spectrum_style, 1)
        self.assertEqual(S.TvScene.state["stack"][-1]["t"], "player")      # the page stays: yellow is not a section there
        self.assertEqual(S.TvScene.state["section"], "home")

    def test_yellow_elsewhere_is_still_the_tidal_section(self):
        S.TvScene.state["stack"] = []
        S.TvScene.key("yellow", "")
        self.assertEqual(S.TvScene.state["section"], "tidal")

    def test_style_is_kept_in_the_data_folder(self):
        S.TvScene.key("yellow", "fs")
        with open(S.TvScene._style_file()) as f:
            self.assertEqual(f.read(), "0")
        S.TvScene.spectrum_style = None
        self.assertEqual(S.TvScene.load_style(), 0)
        with open(S.TvScene._style_file(), "w") as f:
            f.write("junk")
        self.assertEqual(S.TvScene.load_style(), 1)

    def test_hint_texts_mention_the_key(self):
        for lang, word in (("fr", "Jaune"), ("en", "Yellow")):
            self.assertIn(word, S.TvScene.T[lang]["h_player"])

    def test_footer_legend_names_the_yellow_key(self):
        cv = S.TvCanvas()
        S.TvScene.lang = "en"
        S.TvScene.hints(cv, S.TvScene.T["en"], "x", "spectrum")
        texts = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        self.assertIn("Spectrum", texts)
        self.assertNotIn("Tidal", texts)

    def test_cover_crop_image_only_in_style_1_over_the_bars(self):
        with mock.patch.object(S.TvScene, "now_key", staticmethod(lambda st, album: ("a1", ""))):
            text = self.scene()
            imgs = [l for l in text.splitlines() if l.startswith("img ") and not l.startswith("img 0 ")]
            self.assertEqual(len(imgs), 1)
            self.assertTrue(imgs[0].startswith("img 1 80 190 560 560 bgc-"))
            self.assertTrue(any(l.startswith("get bgc-") and "&c=80,190,560,560" in l for l in text.splitlines()))
            S.TvScene.key("yellow", "fs")
            text0 = self.scene()
            self.assertFalse([l for l in text0.splitlines() if l.startswith("img ") and not l.startswith("img 0 ")])

    def test_crop_follows_the_pixel_shift(self):
        with mock.patch.object(S.TvScene, "now_key", staticmethod(lambda st, album: ("a1", ""))), \
                mock.patch.object(S.TvScene, "pixel_shift", staticmethod(lambda now: (4, -4))):
            text = self.scene()
        self.assertIn("img 1 84 186 560 560 bgc-", text)
        self.assertIn("spectrum 84 336 1760 490 16 50ffffff 1", text)

    def test_crop_of_a_background(self):
        if not S.Thumbs.PIL:
            self.skipTest("no Pillow")
        S.TvImages.layouts["t"] = []
        with mock.patch.object(S.TvImages, "background", lambda key, layout: self.png()):
            out = S.TvImages.background_crop("k", "t", (80, 190, 560, 560))
            self.assertTrue(out and os.path.exists(out))
            self.assertIsNone(S.TvImages.background_crop("k", "t", (1900, 0, 560, 560)))

    def png(self):
        os.makedirs(S.TvImages.DIR, exist_ok=True)
        path = os.path.join(S.TvImages.DIR, "test-bg.jpg")
        S.Thumbs.PIL.new("RGB", (1920, 1080), (10, 20, 30)).save(path, "JPEG")
        return path


if __name__ == "__main__":
    unittest.main()
