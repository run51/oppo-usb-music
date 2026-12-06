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
        self.assertEqual(self.spectrum_lines(), ["spectrum 720 600 1120 216 20 9ccaff 2"])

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

    def test_cover_stays_in_the_background_in_both_styles(self):
        with mock.patch.object(S.TvScene, "now_key", staticmethod(lambda st, album: ("a1", ""))):
            for _ in range(2):
                text = self.scene()
                self.assertEqual([l for l in text.splitlines() if l.startswith("img ")], [l for l in text.splitlines() if l.startswith("img 0 ")])
                self.assertFalse(any("&c=" in l for l in text.splitlines()))
                S.TvScene.key("yellow", "fs")

    def test_style_1_follows_the_pixel_shift_and_keeps_the_layout(self):
        with mock.patch.object(S.TvScene, "pixel_shift", staticmethod(lambda now: (4, -4))):
            self.assertEqual(self.spectrum_lines(), ["spectrum 724 596 1120 216 20 9ccaff 2"])


if __name__ == "__main__":
    unittest.main()
