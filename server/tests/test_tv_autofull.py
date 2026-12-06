"""The TV page's automatic full-screen player (TV_AUTOFULL_S), its OLED pixel shift, and the reopen hook's behaviour with a
patch (?v=1514+) that opens the page by itself. Run: python3 -I server/tests/test_tv_autofull.py"""
import copy
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_tv_fullscreen as F    # noqa: E402

S = F.S


class Clock:
    t = 1_800_000_000.0

    def __call__(self):
        return self.t


class AutoFull(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.pi = F.FakePi()
        for p in (mock.patch.object(S, "PI", self.pi), mock.patch.object(S, "LIB", F.Lib()),
                  mock.patch.object(S.TvScene, "act", lambda what, fn, *a: fn(*a)),
                  mock.patch.object(S.TvScene, "spectrum_state", staticmethod(lambda dsd: "dsd" if dsd else "bars")),   # the live feed is not part of these tests
                  mock.patch.object(S.TvScene, "settle", lambda force=False: None),
                  mock.patch.object(S.time, "time", self.clock),
                  mock.patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("TV_AUTOFULL_S", None)
        self.addCleanup(setattr, S.TvScene, "look", S.TvScene.look)
        S.TvScene.look = "D"                          # the default look (the look tests are in test_tv_spectrum_style)
        pa = mock.patch.object(S.TvImages, "accent", staticmethod(lambda key: None))
        pa.start()
        self.addCleanup(pa.stop)
        self.saved = copy.deepcopy(S.TvScene.state)
        S.TvScene.state.update(section="home", focus="now-card", stack=[], rows={}, q="")
        self.addCleanup(S.TvScene.state.update, self.saved)
        S.TvScene.last_key_at = S.TvScene.last_build_at = S.TvScene.idle_base = 0

    def poll(self, dt=1.0):
        self.clock.t += dt
        return S.TvScene.build("en")[0]

    def top(self):
        st = S.TvScene.state["stack"]
        return st[-1] if st else None

    def run_quiet(self, seconds):
        for _ in range(int(seconds)):
            self.poll(1)

    def test_opens_after_120_s_without_a_key_and_return_goes_back(self):
        self.poll()
        self.run_quiet(118)
        self.assertIsNone(self.top())
        self.run_quiet(3)
        self.assertEqual(self.top()["t"], "player")
        self.assertTrue(self.top()["auto"])
        self.assertEqual(self.top()["from"], "now-card")
        self.assertIn("focus fs", self.poll())
        S.TvScene.key("back", "fs")                       # Return: back to where it was
        self.assertIsNone(self.top())
        self.assertEqual(S.TvScene.state["section"], "home")
        self.assertEqual(S.TvScene.state["focus"], "now-card")
        self.run_quiet(60)                                # the timer restarts from the key
        self.assertIsNone(self.top())
        self.run_quiet(61)
        self.assertEqual(self.top()["t"], "player")

    def test_a_key_resets_the_timer(self):
        self.poll()
        self.run_quiet(100)
        S.TvScene.key("right", "now-card")
        self.run_quiet(100)
        self.assertIsNone(self.top())
        self.run_quiet(25)
        self.assertEqual(self.top()["t"], "player")

    def test_a_key_in_the_auto_page_makes_it_a_normal_one(self):
        self.poll()
        self.run_quiet(125)
        S.TvScene.key("right", "fs")
        self.assertNotIn("auto", self.top())
        self.pi.st["state"] = "PAUSE"
        self.run_quiet(60)
        self.assertEqual(self.top()["t"], "player")       # not auto: it stays

    def test_never_when_paused_or_stopped(self):
        self.pi.st["state"] = "PAUSE"
        self.poll()
        self.run_quiet(300)
        self.assertIsNone(self.top())
        self.pi.st["state"] = "STOP"
        self.run_quiet(300)
        self.assertIsNone(self.top())

    def test_disabled_by_zero_and_custom_seconds(self):
        os.environ["TV_AUTOFULL_S"] = "0"
        self.poll()
        self.run_quiet(400)
        self.assertIsNone(self.top())
        os.environ["TV_AUTOFULL_S"] = "10"
        S.TvScene.last_key_at = self.clock.t
        self.run_quiet(5)
        self.assertIsNone(self.top())
        self.run_quiet(6)
        self.assertEqual(self.top()["t"], "player")
        os.environ["TV_AUTOFULL_S"] = "junk"
        self.assertEqual(S.TvScene.autofull_seconds(), 120.0)

    def test_nothing_while_the_page_is_not_polled(self):
        self.poll()
        self.clock.t += 600                               # closed for ten minutes (no polls): nothing builds, nothing opens
        self.assertIsNone(self.top())
        self.poll()                                       # reopened: the quiet time starts now, not 600 s ago
        self.assertIsNone(self.top())
        self.run_quiet(119)
        self.assertIsNone(self.top())

    def test_already_on_the_player_does_not_stack_again(self):
        S.TvScene.key("ok", "now-card")
        n = len(S.TvScene.state["stack"])
        self.run_quiet(300)
        self.assertEqual(len(S.TvScene.state["stack"]), n)
        self.assertNotIn("auto", self.top())

    def test_auto_page_on_a_paused_track_goes_back_after_30_s(self):
        self.poll()
        self.run_quiet(125)
        self.assertTrue(self.top()["auto"])
        self.pi.st["state"] = "PAUSE"
        self.run_quiet(25)
        self.assertEqual(self.top()["t"], "player")
        self.pi.st["state"] = "PLAY"                      # playing again: the timer is dropped
        self.run_quiet(10)
        self.pi.st["state"] = "PAUSE"
        self.run_quiet(25)
        self.assertEqual(self.top()["t"], "player")
        self.run_quiet(10)
        self.assertIsNone(self.top())
        self.assertEqual(S.TvScene.state["focus"], "now-card")

    def test_auto_page_leaves_when_the_music_stops(self):
        self.poll()
        self.run_quiet(125)
        self.pi.st["state"] = "STOP"
        self.poll()
        self.assertIsNone(self.top())

    def test_pixel_shift_moves_everything_but_the_background(self):
        S.TvScene.state["stack"] = [{"t": "player", "from": "now-card"}]
        base = S.TvCanvas()
        S.TvScene.lang = "en"
        S.TvScene.player_page(base, self.pi.status(), F.Lib.albums["a1"], S.TvScene.T["en"])
        moved = S.TvCanvas()
        S.TvScene.player_page(moved, self.pi.status(), F.Lib.albums["a1"], S.TvScene.T["en"])
        S.TvScene.shift(moved, 4, -4)
        self.assertEqual(len(base.shapes), len(moved.shapes))
        for a, b in zip(base.shapes, moved.shapes):
            if a[0] == "line":
                self.assertEqual((b[1] - a[1], b[2] - a[2], b[3] - a[3], b[4] - a[4]), (4, -4, 4, -4))
            else:
                self.assertEqual((b[1] - a[1], b[2] - a[2]), (4, -4))
        self.assertIn("spectrum 84 536 1760 280 48 9ccaff 2 8", moved.lines)
        self.assertIn("item 84 56 460 460 fs n", moved.items)
        self.assertTrue(any(l.startswith("txt 0 584 62 ") for l in moved.lines))
        self.assertEqual(len(base.lines), len(moved.lines))
        self.assertEqual(S.TvScene.pixel_shift(0), (0, 0))
        steps = {S.TvScene.pixel_shift(60 * i) for i in range(9)}
        self.assertEqual(len(steps), 9)
        self.assertTrue(all(abs(dx) <= 4 and abs(dy) <= 4 for dx, dy in steps))

    def test_scene_at_a_shifted_minute_keeps_the_background_slot(self):
        S.TvScene.state["stack"] = [{"t": "player", "from": "now-card"}]
        self.clock.t = 60 * 9 * 1000 + 60                 # step 1 of the cycle: (4, 0)
        text = S.TvScene.build("en")[0]
        self.assertIn("img 0 0 0 1920 1080 ", text)
        self.assertIn("item 84 60 460 460 fs n", text)


class SelfOpeningPatch(unittest.TestCase):
    def setUp(self):
        self.keys = []
        self.oppo = mock.Mock()
        self.oppo.remote_key.side_effect = self.keys.append
        pi = mock.Mock(USB_INPUT=5)
        for p in (mock.patch.object(S, "PI", pi), mock.patch.object(S, "CONFIGURED", True),
                  mock.patch.object(S, "OPPO", self.oppo), mock.patch.object(S.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        S.TvScene.reopen_at = S.TvScene.scene_polled_at = 0
        S.TvScene.reopen_polled_at = time.time()
        S.TvScene.reopen_patch_v, S.TvScene.reopen_patch_v_at = 0, 0

    def run_it(self):
        self.assertTrue(S.TvScene.reopen_after_switch(5, idle=True))
        time.sleep(0.3)

    def test_patch_1514_recent_flags_without_setup(self):
        S.TvScene.reopen_patch_v, S.TvScene.reopen_patch_v_at = 1514, time.time() - 2
        self.run_it()
        self.assertEqual(self.keys, [])
        self.assertGreater(S.TvScene.reopen_at, 0)

    def test_newer_patch_too(self):
        S.TvScene.reopen_patch_v, S.TvScene.reopen_patch_v_at = 1600, time.time()
        self.run_it()
        self.assertEqual(self.keys, [])

    def test_older_patch_keeps_the_setup_key(self):
        S.TvScene.reopen_patch_v, S.TvScene.reopen_patch_v_at = 1512, time.time()
        self.run_it()
        self.assertEqual(self.keys, ["SET"])

    def test_no_version_keeps_the_setup_key(self):
        self.run_it()
        self.assertEqual(self.keys, ["SET"])

    def test_stale_version_keeps_the_setup_key(self):
        S.TvScene.reopen_patch_v, S.TvScene.reopen_patch_v_at = 1514, time.time() - 30
        self.run_it()
        self.assertEqual(self.keys, ["SET"])


class ReopenVersionEndpoint(unittest.TestCase):
    def setUp(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        self.hc = http.client
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        p = mock.patch.object(S, "PI", mock.Mock())
        p.start()
        self.addCleanup(p.stop)

    def get(self, query=""):
        c = self.hc.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request("GET", "/api/tv/reopen" + query)
        r = c.getresponse()
        r.read()
        return r.status

    def test_version_is_recorded(self):
        self.get("?v=1514")
        self.assertEqual(S.TvScene.reopen_patch_v, 1514)
        self.assertLess(time.time() - S.TvScene.reopen_patch_v_at, 3)
        self.get()
        self.assertEqual(S.TvScene.reopen_patch_v, 0)       # an old patch sends none
        self.get("?v=abc")
        self.assertEqual(S.TvScene.reopen_patch_v, 0)


if __name__ == "__main__":
    unittest.main()
