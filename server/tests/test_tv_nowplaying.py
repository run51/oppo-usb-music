"""The data of the player's own music page (stock now-playing): GET /api/tv/nowplaying (answer format, 204 cases, version, cover file
name) and the page's keys (POST /api/tv/key, section "stock-nowplaying"). A fake USB player stands in for MPD.
Run: python3 -I server/tests/test_tv_nowplaying.py"""
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402

S = T.S


class FakePi:
    USB_INPUT = 5

    def __init__(self, **st):
        self.st = {"state": "PLAY", "title": "So What", "info": {"title": "So What", "artist": "Miles Davis", "album": "Kind of Blue"},
                   "position": 61.4, "duration": 545.0, "now": {"kind": "audio"}, "album": None}
        self.st.update(st)
        self.calls = []

    def status(self, oppo=True):
        self.calls.append(("status", oppo))
        return dict(self.st)

    def key(self, name):
        self.calls.append(("key", name))

    def seek(self, position):
        self.calls.append(("seek", round(position, 1)))


class NowPlayingBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        S.TvNowPlaying.covers.clear()
        self.pi = FakePi()
        self.patches = [mock.patch.object(S, "PI", self.pi), mock.patch.object(S, "CONFIGURED", False),
                        mock.patch.object(S.TvScene, "act", lambda what, fn, *a: fn(*a))]      # actions run at once
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def request(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers={"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r, data

    def np(self):
        r, data = self.request("GET", "/api/tv/nowplaying")
        return r, data.decode("utf-8")

    def lines(self):
        r, text = self.np()
        self.assertEqual(r.status, 200, text)
        return dict(l.split(" ", 1) for l in text.splitlines())


class Answer(NowPlayingBase):
    def test_format(self):
        r, text = self.np()
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "text/plain; charset=utf-8"))
        rows = text.splitlines()
        self.assertTrue(re.fullmatch(r"np [A-Za-z0-9]{1,39}", rows[0]), rows[0])
        self.assertEqual(rows[1:], ["time 61 545 1", "title So What", "artist Miles Davis", "album Kind of Blue"])
        self.assertTrue(all(call == ("status", False) for call in self.pi.calls))            # nothing is asked of the OPPO

    def test_paused_counts_as_playing_here(self):
        self.pi.st["state"] = "PAUSE"
        self.assertEqual(self.lines()["time"], "61 545 0")

    def test_one_line_texts(self):
        self.pi.st["info"] = {"title": "A\r\nB\tC", "artist": "  X \n Y ", "album": "Z"}
        self.pi.st["title"] = "A\r\nB\tC"
        text = self.np()[1]
        self.assertEqual(text.splitlines()[2:5], ["title A B C", "artist X Y", "album Z"])
        self.assertNotIn("\r", text)

    def test_no_empty_lines_and_a_title_when_nothing_is_known(self):
        self.pi.st.update(title=None, info={"title": None, "artist": "Someone", "album": None})
        self.assertEqual(self.np()[1].splitlines()[2:], ["artist Someone"])
        self.pi.st.update(info={})
        self.assertEqual(self.np()[1].splitlines()[2:], ["title OPPO Music"])

    def test_radio(self):
        self.pi.st.update(title="Take Five", position=3600.0, duration=None,
                          now={"kind": "radio", "station": {"name": "Jazz FM"}, "artist": "Brubeck", "title": "Take Five"})
        got = self.lines()
        self.assertEqual((got["time"], got["title"], got["artist"], got.get("album")), ("3600 0 1", "Brubeck - Take Five", "Jazz FM", None))
        self.pi.st["now"] = {"kind": "radio", "station": {"name": "Jazz FM"}, "artist": None, "title": None}
        got = self.lines()
        self.assertEqual((got["title"], got["artist"]), ("Jazz FM", "Jazz FM"))

    def test_elapsed_never_beyond_the_duration(self):
        self.pi.st["position"] = 900.0
        self.assertEqual(self.lines()["time"], "545 545 1")


class NothingPlays(NowPlayingBase):
    def test_stopped_is_204(self):
        for state in ("STOP", None):
            self.pi.st["state"] = state
            r, data = self.request("GET", "/api/tv/nowplaying")
            self.assertEqual((r.status, data), (204, b""))

    def test_no_usb_player_is_204(self):
        with mock.patch.object(S, "PI", None):
            self.assertEqual(self.request("GET", "/api/tv/nowplaying")[0].status, 204)

    def test_player_known_on_another_input_is_204(self):
        fake = mock.Mock(status={"source": {"id": 9, "name": "HDMI"}}, status_at=time.time())
        with mock.patch.object(S, "CONFIGURED", True), mock.patch.object(S, "OPPO", fake):
            self.assertEqual(self.request("GET", "/api/tv/nowplaying")[0].status, 204)
        fake.status = {"source": {"id": 5, "name": "USB DAC"}}
        with mock.patch.object(S, "CONFIGURED", True), mock.patch.object(S, "OPPO", fake):
            self.assertEqual(self.request("GET", "/api/tv/nowplaying")[0].status, 200)
        fake.status_at = time.time() - 120            # an old answer is not believed, and the player is not asked
        fake.status = {"source": {"id": 9}}
        with mock.patch.object(S, "CONFIGURED", True), mock.patch.object(S, "OPPO", fake):
            self.assertEqual(self.request("GET", "/api/tv/nowplaying")[0].status, 200)
        fake.get_status.assert_not_called()


class Cover(NowPlayingBase):
    def setUp(self):
        super().setUp()
        self.made = []
        self.name = "c-0123456789abcdef.jpg"
        self.album = {"id": "a" * 12, "artist": "Alb Artist", "title": "Alb Title", "cover": "x.jpg"}
        for p in (mock.patch.object(S.LIB, "album", lambda i: self.album if i == self.album["id"] else None),
                  mock.patch.object(S.TvImages, "cover", self.fake_cover)):
            p.start()
            self.patches.append(p)
        self.pi.st["album"] = {"id": self.album["id"]}

    def fake_cover(self, key, size, shape="", badge=""):
        self.made.append((key, size, shape))
        return os.path.join("/x", self.name)

    def settle(self):
        for _ in range(100):
            with S.TvNowPlaying.lock:
                if not any(e[2] for e in S.TvNowPlaying.covers.values()):
                    return
            time.sleep(0.02)

    def test_cover_comes_once_made_and_changes_the_version(self):
        first = self.lines()
        self.assertNotIn("cover", first)               # made in the background: not in the first answer
        self.settle()
        got = self.lines()
        self.assertEqual(got["cover"], self.name + " /api/tv/img/cover/a%s.jpg?s=636" % ("a" * 12))
        self.assertNotEqual(first["np"], got["np"])
        self.assertEqual(got["artist"], "Alb Artist")              # the library album's own tags, as the TV page shows
        for _ in range(5):                              # stable, and made only once
            self.assertEqual(self.lines(), got)
        self.assertEqual(self.made, [("a" + "a" * 12, 636, "")])
        self.assertLessEqual(len(self.name), 39)
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9._-]+", self.name))

    def test_another_picture_another_name_another_version(self):
        self.lines()
        self.settle()
        before = self.lines()
        self.name = "c-fedcba9876543210.jpg"
        S.TvNowPlaying.covers.clear()
        self.lines()
        self.settle()
        after = self.lines()
        self.assertNotEqual(before["cover"].split()[0], after["cover"].split()[0])
        self.assertNotEqual(before["np"], after["np"])

    def test_version_follows_the_track_and_not_the_clock(self):
        self.lines()
        self.settle()
        a = self.lines()["np"]
        self.pi.st["position"] = 70.0
        self.assertEqual(self.lines()["np"], a)
        self.pi.st.update(title="Blue in Green", info={"title": "Blue in Green", "artist": "Miles Davis", "album": "Kind of Blue"})
        self.assertNotEqual(self.lines()["np"], a)
        self.assertLessEqual(len(self.lines()["np"]), 39)

    def test_no_cover_when_the_picture_cannot_be_made(self):
        with mock.patch.object(S.TvImages, "cover", lambda *a, **k: None):
            self.lines()
            self.settle()
            self.assertNotIn("cover", self.lines())

    def test_logo_shape_is_kept_in_the_url(self):
        self.pi.st.update(album=None, now={"kind": "radio", "station": {"id": "st1", "name": "FM", "logo": "/x"}, "artist": None, "title": None})
        self.lines()
        self.settle()
        self.assertTrue(self.lines()["cover"].endswith("/api/tv/img/cover/rst1.jpg?s=636&f=logo"))


def have_pillow():
    sys.path[:0] = [p for p in (os.environ.get("PIL_FOR_TESTS"),) if p]
    try:
        from PIL import Image  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(have_pillow(), "Pillow needed (PIL_FOR_TESTS: a folder that has it)")
class RealCover(unittest.TestCase):
    def test_baseline_jpeg_636_named_by_content(self):
        from PIL import Image
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "src.png")
        Image.new("RGB", (900, 700), (200, 30, 30)).save(src)
        S.Thumbs.PIL = Image
        S.Thumbs.ready.set()
        old = S.TvImages.DIR
        S.TvImages.DIR = os.path.join(tmp, "tv")
        try:
            with mock.patch.object(S.TvImages, "source", lambda key, size=600: src):
                path = S.TvImages.cover("a" + "b" * 12, S.TvNowPlaying.COVER, "")
                again = S.TvImages.cover("a" + "b" * 12, S.TvNowPlaying.COVER, "")
                self.assertEqual(path, again)
                name = os.path.basename(path)
                self.assertTrue(re.fullmatch(r"[A-Za-z0-9._-]{1,39}", name), name)
                with Image.open(path) as im:
                    self.assertEqual((im.format, im.size), ("JPEG", (636, 636)))
                    self.assertNotIn("progressive", im.info)
                    self.assertNotIn("progression", im.info)
                self.assertLess(os.path.getsize(path), 2 * 1024 * 1024)
                os.utime(src, (1, 1))                    # the picture changed: another name
                self.assertNotEqual(os.path.basename(S.TvImages.cover("a" + "b" * 12, 636, "")), name)
        finally:
            S.TvImages.DIR = old


class Keys(NowPlayingBase):
    def key(self, name):
        r, data = self.request("POST", "/api/tv/key", {"key": name, "item": "", "section": "stock-nowplaying"})
        self.assertEqual((r.status, json.loads(data)), (200, {"ok": True}))

    def calls(self):
        return [c for c in self.pi.calls if c[0] != "status"]

    def test_transport(self):
        for name in ("toggle", "next", "prev"):
            self.key(name)
        self.assertEqual(self.calls(), [("key", "toggle"), ("key", "next"), ("key", "prev")])

    def test_seek(self):
        self.key("left")
        self.key("right")
        self.assertEqual(self.calls(), [("seek", 51.4), ("seek", 71.4)])
        self.pi.calls.clear()
        self.pi.st["position"] = 5.0
        self.key("left")
        self.pi.st["position"] = 540.0
        self.key("right")
        self.assertEqual(self.calls(), [("seek", 0.0), ("seek", 544.0)])

    def test_no_seek_where_there_is_nothing_to_seek_in(self):
        self.pi.st.update(duration=None, now={"kind": "radio", "station": {"name": "FM"}})
        self.key("left")
        self.pi.st.update(duration=200.0, now={"kind": "renderer"})
        self.key("right")
        self.pi.st["state"] = "STOP"
        self.key("right")
        self.assertEqual(self.calls(), [])

    def test_other_keys_are_ignored_with_success(self):
        for name in ("ok", "up", "down", "red", "green", "yellow", "blue", "nonsense"):
            self.key(name)
        self.assertEqual(self.calls(), [])

    def test_the_scene_is_not_touched(self):
        with mock.patch.object(S.TvScene, "key") as scene:
            self.key("toggle")
            self.request("POST", "/api/tv/key", {"key": "ok", "item": "tab-1"})
        scene.assert_called_once_with("ok", "tab-1")


if __name__ == "__main__":
    unittest.main()
