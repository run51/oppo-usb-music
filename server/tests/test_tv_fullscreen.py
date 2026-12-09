"""The TV page's full-screen player (TvScene.player_page): what the scene says for a FLAC stereo track and an SACD 5.1 one,
the native / converted badge, FR / EN, and the keys (OK on the Now playing card opens it, Return leaves, left / right change
the track). A fake USB player and library stand in. Run: python3 -I server/tests/test_tv_fullscreen.py
(PIL_FOR_TESTS: a folder that has Pillow)"""
import copy
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402

S = T.S
sys.path[:0] = [p for p in (os.environ.get("PIL_FOR_TESTS"),) if p]
try:
    from PIL import Image
    S.Thumbs.PIL = Image
except ImportError:
    S.Thumbs.PIL = None
S.Thumbs.ready.set()

FLAC = {"id": "a1", "title": "Let There Be Cello", "artist": "2CELLOS", "cover": True, "format": "FLAC", "layouts": ["2.0"],
        "hires": True, "dr": 9, "tracks": [{"title": "Concept2", "duration": 200}]}
SACD = {"id": "a2", "title": "Away From The Sun", "artist": "3 Doors Down", "cover": True, "format": "SACD", "layouts": ["5.1"],
        "hires": True, "dr": 11, "discs": [{"file": "x.iso"}], "tracks": []}


class FakePi:
    def __init__(self, **st):
        self.st = {"state": "PLAY", "track": 3, "tracks": 12, "title": "Concept2", "elapsed": 74, "duration": 128,
                   "album": {"id": "a1"}, "now": {"kind": "audio"}, "signal": "FLAC 24/44.1",
                   "chain": {"pi": {"codec": "PCM", "rate": 44100, "bits": 24, "channels": "2.0", "file": "FLAC"},
                             "dac": {"mode": "PCM", "usbRate": 44100}, "verdict": "native"},
                   "volume": {"control": "denon", "volume": -32.0}}
        self.st.update(st)
        self.keys, self.area = [], "mch"

    def status(self, oppo=True):
        return copy.deepcopy(self.st)

    def key(self, name):
        self.keys.append(name)

    def view(self, *a):
        return {"items": []}


class Lib:
    albums = {"a1": FLAC, "a2": SACD}
    lock = __import__("threading").Lock()

    def album(self, ident):
        return self.albums.get(ident)


class FullScreen(unittest.TestCase):
    def setUp(self):
        self.pi = FakePi()
        for p in (mock.patch.object(S, "PI", self.pi), mock.patch.object(S, "LIB", Lib()),
                  mock.patch.object(S.TvScene, "act", lambda what, fn, *a: fn(*a)),
                  mock.patch.object(S.TvScene, "settle", lambda force=False: None),
                  mock.patch.object(S.TvScene, "spectrum_state", staticmethod(lambda dsd: "dsd" if dsd else "bars")),   # the live feed is not part of these tests
                  mock.patch.object(S.TvScene, "pixel_shift", staticmethod(lambda now: (0, 0))),   # (tested in test_tv_autofull)
                  mock.patch.object(S.TvScene, "sacd_areas", staticmethod(lambda page: {"mch": "5.1", "now": "mch"} if page["id"] == "a2" else None))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(setattr, S.TvScene, "look", S.TvScene.look)
        S.TvScene.look = "D"                          # the default look (the look tests are in test_tv_spectrum_style)
        pa = mock.patch.object(S.TvImages, "accent", staticmethod(lambda key: None))
        pa.start()
        self.addCleanup(pa.stop)
        self.saved = copy.deepcopy(S.TvScene.state)
        S.TvScene.state.update(section="home", focus="now-card", stack=[], rows={}, q="")
        self.addCleanup(S.TvScene.state.update, self.saved)

    def scene(self, lang="en"):
        text, _ = S.TvScene.build(lang)
        return text

    def txts(self, lang="en"):
        return [l.split(" ", 9)[9] for l in self.scene(lang).splitlines() if l.startswith("txt ")]

    def shape_texts(self):
        cv = S.TvCanvas()
        cls = S.TvScene
        cls.lang = "en"
        cls.player_page(cv, self.pi.status(), Lib.albums["a1"], cls.T["en"])
        return [sh[3] for sh in cv.shapes if sh[0] == "txt"], cv

    def open(self):
        S.TvScene.key("ok", "now-card")

    def test_card_has_an_item_and_ok_opens_the_player(self):
        self.assertIn("item 1356 168 508 360 now-card f", self.scene())
        self.open()
        self.assertEqual(S.TvScene.state["stack"][-1]["t"], "player")
        text = self.scene()
        self.assertIn("item 80 60 460 460 fs n", text)
        self.assertNotIn("now-card", text)
        self.assertIn("focus fs", text)

    def test_amp_off_says_so(self):
        self.pi.st["volume"] = {"control": "denon", "available": False, "volume": None}
        self.open()
        self.assertIn("Denon Off", self.txts())

    def test_flac_stereo_scene(self):
        self.open()
        txts = self.txts()
        self.assertIn("Now playing · Track 3 / 12", txts)
        self.assertIn("Concept2", txts)
        self.assertIn("2CELLOS", txts)
        self.assertIn("Let There Be Cello", txts)
        self.assertIn("{e}", txts)
        self.assertIn("Denon −32 dB", txts)
        self.assertIn("FLAC 24/44.1 · 2.0", txts)         # format, frequency, channels
        self.assertIn("PCM 44.1 kHz · 2.0", txts)
        text = self.scene()
        self.assertEqual(len([l for l in text.splitlines() if l.startswith("img ")]), 1)       # the background only: cover is in it
        self.assertIn("bar 0 80 836 1760 10 ffffffff 5", text)
        self.assertRegex(text, r"time 74 128 1")
        self.assertIn("section home", text)
        bg_get = [l for l in text.splitlines() if l.startswith("get bg-")]
        self.assertEqual(len(bg_get), 1)

    def test_tags_and_modes(self):
        self.open()
        S.TvScene.lang = "en"
        cv = S.TvCanvas()
        S.TvScene.player_page(cv, self.pi.status(), Lib.albums["a1"], S.TvScene.T["en"])
        shown = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        for want in ("FLAC", "24 bits", "44.1 kHz", "Hi-Res", "DR 9", "Stereo 2.0", "Source", "USB player", "OPPO DAC", "Amp", "Native"):
            self.assertIn(want, shown)
        self.assertNotIn("Multichannel 5.1", shown)
        self.assertTrue(any(sh[0] == "pic" for sh in cv.shapes))

    def test_sacd_multichannel(self):
        self.pi.st.update(album={"id": "a2"}, title="The Road I'm On",
                          chain={"pi": {"codec": "DSD", "rate": 2822400, "bits": None, "channels": "5.1", "file": "ISO"},
                                 "dac": {"mode": "DSD", "usbDsd": "DSD64"}, "verdict": "native"})
        self.open()
        S.TvScene.lang = "en"
        cv = S.TvCanvas()
        S.TvScene.player_page(cv, self.pi.status(), Lib.albums["a2"], S.TvScene.T["en"])
        shown = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        for want in ("SACD", "5.1", "DSD64", "Hi-Res", "DR 11", "Multichannel 5.1", "Stereo 2.0", "Native"):
            self.assertIn(want, shown)
        self.assertNotIn("24 BIT", shown)
        txts = self.txts()
        self.assertIn("DSD64 2.8 MHz · 5.1", txts)
        self.assertIn("DSD native · 5.1", txts)

    def test_converted_badge_is_amber(self):
        self.pi.st["chain"]["verdict"] = "converted"
        S.TvScene.lang = "en"
        cv = S.TvCanvas()
        S.TvScene.player_page(cv, self.pi.status(), Lib.albums["a1"], S.TvScene.T["en"])
        shown = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        self.assertIn("Converted", shown)
        self.assertNotIn("Native", shown)
        badge = [sh for sh in cv.shapes if sh[0] == "rr" and sh[6][:3] == (255, 176, 96)]
        self.assertTrue(badge)

    def test_no_badge_while_pending(self):
        self.pi.st["chain"]["verdict"] = "pending"
        shown = []
        S.TvScene.lang = "en"
        cv = S.TvCanvas()
        S.TvScene.player_page(cv, self.pi.status(), Lib.albums["a1"], S.TvScene.T["en"])
        shown = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        self.assertNotIn("Native", shown)
        self.assertNotIn("Converted", shown)

    def test_french(self):
        self.open()
        txts = self.txts("fr")
        self.assertIn("En cours · Piste 3 / 12", txts)
        S.TvScene.lang = "fr"
        cv = S.TvCanvas()
        S.TvScene.player_page(cv, self.pi.status(), Lib.albums["a1"], S.TvScene.T["fr"])
        shown = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        for want in ("44,1 kHz", "Stéréo 2.0", "Lecteur USB", "Ampli", "Natif"):
            self.assertIn(want, shown)

    def test_no_top_banner_on_the_player_page_but_elsewhere(self):
        banner = ("OPPO Music", "Home", "Library", "Tidal", "Radios", "Search", "Player")
        self.open()
        cv = S.TvCanvas()
        S.TvScene.lang = "en"
        S.TvScene.player_page(cv, self.pi.status(), Lib.albums["a1"], S.TvScene.T["en"])
        shown = [sh[3] for sh in cv.shapes if sh[0] == "txt"]
        self.assertNotIn("OPPO Music", shown)
        self.assertNotIn("Player", shown)
        self.assertFalse([sh for sh in cv.shapes if sh[0] == "rr" and sh[1:5] == (40, 30, 1840, 100)])    # the pill
        self.assertTrue(all(sh[2] >= 60 - 30 for sh in cv.shapes if sh[0] in ("rr", "txt", "pic")))           # nothing up in the old band
        self.assertIn("Home", shown)                                 # the bottom hint line keeps the colour keys
        self.assertIn("Look", shown)
        S.TvScene.state["stack"] = []                                # the other pages keep the banner
        S.TvScene.state["focus"] = "now-card"
        seen = []
        real = S.TvCanvas.background
        with mock.patch.object(S.TvCanvas, "background", lambda cv, key: seen.append(list(cv.shapes)) or real(cv, key)):
            S.TvScene.build("en")
        self.assertIn("OPPO Music", [sh[3] for sh in seen[-1] if sh[0] == "txt"])

    def test_colour_keys_still_work_without_the_banner(self):
        for key, section in (("red", "home"), ("green", "library"), ("blue", "radios")):
            self.open()
            S.TvScene.key(key, "fs")
            self.assertEqual(S.TvScene.state["section"], section)
            self.assertEqual(S.TvScene.state["stack"], [])
            S.TvScene.state.update(section="home", focus="now-card", stack=[])
        self.open()
        S.TvScene.key("yellow", "fs")                                # the look, not Tidal
        self.assertEqual(S.TvScene.state["stack"][-1]["t"], "player")
        S.TvScene.key("back", "fs")
        self.assertEqual(S.TvScene.state["stack"], [])

    def test_keys(self):
        self.open()
        S.TvScene.key("right", "fs")
        S.TvScene.key("left", "fs")
        S.TvScene.key("up", "fs")
        S.TvScene.key("down", "fs")
        self.assertEqual(self.pi.keys, ["next", "prev"])
        self.assertEqual(S.TvScene.state["stack"][-1]["t"], "player")      # up / down: nothing
        S.TvScene.key("toggle", "fs")
        self.assertEqual(self.pi.keys[-1], "toggle")
        S.TvScene.key("back", "fs")
        self.assertEqual(S.TvScene.state["stack"], [])
        self.assertEqual(S.TvScene.state["focus"], "now-card")
        self.assertIn("now-card", self.scene())

    def test_back_returns_to_the_album_page(self):
        S.TvScene.state["stack"] = [{"t": "album", "kind": "lib", "id": "a1", "sel": 0, "from": "g-0"}]
        S.TvScene.state["focus"] = "now-card"
        self.open()
        self.assertEqual([p["t"] for p in S.TvScene.state["stack"]], ["album", "player"])
        S.TvScene.key("back", "fs")
        self.assertEqual([p["t"] for p in S.TvScene.state["stack"]], ["album"])

    def test_nothing_playing_no_card_item_and_page_closes(self):
        self.open()
        self.pi.st["state"] = "STOP"
        text = self.scene()
        self.assertEqual(S.TvScene.state["stack"], [])
        self.assertNotIn("now-card", text)
        self.assertNotIn("item 80 190 560 560 fs", text)
        S.TvScene.key("ok", "now-card")                   # no such item: nothing opens
        self.assertEqual(S.TvScene.state["stack"], [])

    def test_limits(self):
        self.open()
        text = self.scene()
        self.assertLess(len(text.encode()), 16 * 1024)
        self.assertLessEqual(len([l for l in text.splitlines() if l.startswith("txt ")]), 64)

    @unittest.skipUnless(S.Thumbs.PIL, "Pillow needed (PIL_FOR_TESTS)")
    def test_background_draws_the_rounded_cover(self):
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "c.png")
        Image.new("RGB", (700, 700), (220, 20, 20)).save(src)
        self.open()
        text = self.scene()
        url = re.search(r"get (bg-\S+) (/api/tv/img/bg/(\S+)\.jpg\?l=(\w+))", text)
        old = S.TvImages.DIR
        S.TvImages.DIR = os.path.join(tmp, "tv")
        try:
            with mock.patch.object(S.TvImages, "source", lambda key, size=600: src):
                path = S.TvImages.background("a1", url.group(4))
            with Image.open(path) as im:
                self.assertEqual(im.size, (1920, 1080))
                r, g, b = im.convert("RGB").getpixel((360, 470))
                self.assertGreater(r, 150)                # the cover itself, inside the rounded square
                self.assertLess(g, 80)
                corner = im.convert("RGB").getpixel((82, 192))
                self.assertLess(corner[0], 120)           # the rounded corner shows the backdrop, not the cover
        finally:
            S.TvImages.DIR = old


if __name__ == "__main__":
    unittest.main()
