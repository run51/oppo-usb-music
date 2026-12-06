"""TvScene.reopen_after_switch: a playback that switches the player to its USB input (phone, web UI) opens the OPPO Music page.
Run: python3 -I server/tests/test_reopen_after_switch.py"""
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402

S = T.S


class FakePi:
    USB_INPUT = 5
    oppo_on_usb = S.PiPlayer.oppo_on_usb
    st = {}


class ReopenAfterSwitch(unittest.TestCase):
    def setUp(self):
        self.keys = []
        self.oppo = mock.Mock()
        self.oppo.powered.return_value = True
        self.oppo.remote_key.side_effect = self.keys.append
        self.src = {"id": 2}
        self.oppo.source.side_effect = lambda **k: self.src
        for p in (mock.patch.object(S, "PI", FakePi()), mock.patch.object(S, "CONFIGURED", True),
                  mock.patch.object(S, "OPPO", self.oppo), mock.patch.object(S.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        S.TvScene.reopen_at = 0
        S.TvScene.scene_polled_at = 0     # the page is closed unless a test says otherwise
        S.TvScene.reopen_polled_at = 0    # no patched player listens unless a test says otherwise

    def wait(self):
        end = time.time() + 2
        while time.time() < end and not self.keys:
            time.sleep(0.01)
        time.sleep(0.05)

    def test_switch_from_other_input_page_closed(self):
        order = []
        self.oppo.set_source.side_effect = lambda *a: order.append(("switch", S.TvScene.reopen_at > 0))
        S.PI.oppo_on_usb(reopen=True)
        self.wait()
        time.sleep(0.2)
        self.assertEqual(self.keys, [])                       # player patch 1.5.9: no SETUP key
        self.assertEqual(order, [("switch", True)])           # the reopen is pending BEFORE the switch

    def test_switch_from_other_input_page_open(self):
        S.TvScene.scene_polled_at = time.time()               # open or just left: same, never the SETUP key
        S.PI.oppo_on_usb(reopen=True)
        self.wait()
        time.sleep(0.2)
        self.assertEqual(self.keys, [])
        self.assertGreater(S.TvScene.reopen_at, 0)

    def test_not_a_playback_switch(self):
        S.PI.oppo_on_usb()                  # power-on or DAC flashing: no reopen
        self.wait()
        self.assertEqual(self.keys, [])

    def test_already_usb_idle(self):
        self.src = {"id": 5}              # Home on screen, nothing plays: the page may be closed
        S.PI.st = {"state": "stop"}
        S.TvScene.reopen_polled_at = time.time()          # a patched player (OMUSIC on) is listening
        S.PI.oppo_on_usb(reopen=True)
        self.wait()
        self.assertEqual(self.keys, ["SET"])

    def test_already_usb_idle_no_patched_player(self):
        self.src = {"id": 5}              # nobody polls /api/tv/reopen: SETUP would open Setup's real menu
        S.PI.st = {"state": "stop"}
        S.PI.oppo_on_usb(reopen=True)
        self.wait()
        time.sleep(0.2)
        self.assertEqual(self.keys, [])

    def test_already_usb_idle_page_open(self):
        self.src = {"id": 5}
        S.PI.st = {"state": "stop"}
        S.TvScene.reopen_polled_at = time.time()
        S.TvScene.scene_polled_at = time.time()           # the page is on screen: SETUP would cover it
        S.PI.oppo_on_usb(reopen=True)
        self.wait()
        time.sleep(0.2)
        self.assertEqual(self.keys, [])

    def test_resume_from_pause_is_not_a_start(self):
        self.src = {"id": 5}
        S.PI.st = {"state": "pause"}
        S.TvScene.reopen_polled_at = time.time()
        S.PI.oppo_on_usb(reopen=True)
        self.wait()
        time.sleep(0.2)
        self.assertEqual(self.keys, [])

    def test_chain_twice_one_start(self):
        S.PI.st = {"state": "stop"}
        S.TvScene.reopen_polled_at = time.time()
        S.PI.oppo_on_usb(reopen=True)              # switches: reopen pending, no key
        self.src = {"id": 5}
        S.PI.oppo_on_usb(reopen=True)              # second call of the same start: already USB, idle -> still no key
        self.wait()
        time.sleep(0.2)
        self.assertEqual(self.keys, [])

    def test_already_usb(self):
        self.src = {"id": 5}
        S.PI.st = {"state": "play"}       # already playing: the page is where the owner left it
        S.PI.oppo_on_usb(reopen=True)
        self.wait()
        self.assertEqual(self.keys, [])
        self.assertEqual(S.TvScene.reopen_at, 0)

    def test_switch_failure(self):
        self.oppo.set_source.side_effect = RuntimeError("source_failed")
        with self.assertRaises(RuntimeError):
            S.PI.oppo_on_usb(reopen=True)
        self.wait()
        self.assertEqual(self.keys, [])
        self.assertEqual(S.TvScene.reopen_at, 0)

    def test_not_configured(self):
        with mock.patch.object(S, "CONFIGURED", False):
            self.assertFalse(S.TvScene.reopen_after_switch(2))

    def test_tv_page_playback_sends_set_once(self):
        done = []
        S.TvScene.act_play("play", lambda: (S.PI.oppo_on_usb(reopen=True), done.append(1)))
        end = time.time() + 2
        while time.time() < end and not done:
            time.sleep(0.01)
        self.wait()
        time.sleep(0.2)
        self.assertEqual(self.keys, ["SET"])

    def test_sleep_before_set_is_2_5s(self):
        waits = []
        self.src = {"id": 5}
        S.PI.st = {"state": "stop"}
        S.TvScene.reopen_polled_at = time.time()
        with mock.patch.object(S.time, "sleep", waits.append):
            S.PI.oppo_on_usb(reopen=True)
            self.wait()
        self.assertIn(2.5, waits)


class SaverWake(unittest.TestCase):
    """Player patch 1.5.12: the screen saver is over OMUSIC, the input is already USB. A playback START makes `reopen <token>`
    pending (no SETUP key) when the page has not been polled for a few seconds."""
    def setUp(self):
        self.keys = []
        self.oppo = mock.Mock()
        self.oppo.powered.return_value = True
        self.oppo.remote_key.side_effect = self.keys.append
        self.oppo.source.side_effect = lambda **k: {"id": 5}
        for p in (mock.patch.object(S, "PI", FakePi()), mock.patch.object(S, "CONFIGURED", True),
                  mock.patch.object(S, "OPPO", self.oppo), mock.patch.object(S.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        S.TvScene.reopen_at = 0
        S.TvScene.scene_polled_at = time.time() - 8      # the saver: the page is not polled
        S.TvScene.reopen_polled_at = 0
        S.PI.st = {"state": "play"}                      # a track plays (the saver came while it played) and a new one starts

    def start(self):
        S.PI.oppo_on_usb(reopen=True, wake=True)
        time.sleep(0.1)

    def test_start_under_the_saver_flags_reopen_without_setup(self):
        self.start()
        self.assertGreater(S.TvScene.reopen_at, 0)
        self.assertLess(time.time() - S.TvScene.reopen_at, 2)
        self.assertEqual(self.keys, [])
        self.oppo.set_source.assert_not_called()

    def test_idle_start_keeps_the_setup_logic(self):
        S.PI.st = {"state": "stop"}
        S.TvScene.reopen_polled_at = time.time()
        self.start()
        time.sleep(0.2)
        self.assertEqual(self.keys, ["SET"])             # unchanged: reopen_after_switch(idle) still owns this case

    def test_page_polling_normally_is_not_woken(self):
        S.TvScene.scene_polled_at = time.time() - 1
        self.start()
        self.assertEqual(S.TvScene.reopen_at, 0)
        self.assertEqual(self.keys, [])

    def test_not_a_start_is_not_woken(self):
        S.PI.oppo_on_usb(reopen=True, wake=False)        # resume, channel test
        self.assertEqual(S.TvScene.reopen_at, 0)
        S.PI.oppo_on_usb()                               # power-on, DAC flashing
        self.assertEqual(S.TvScene.reopen_at, 0)

    def test_token_changes_per_start_and_twice_per_start_is_one(self):
        self.start()
        first = S.TvScene.reopen_at
        self.start()                                     # the chain runs twice per start
        self.assertEqual(S.TvScene.reopen_at, first)
        S.TvScene.reopen_at -= 10                        # a later start
        old = int(S.TvScene.reopen_at)
        self.start()
        self.assertNotEqual(int(S.TvScene.reopen_at), old)

    def test_expires_after_30_s(self):
        self.start()
        self.assertLess(time.time() - S.TvScene.reopen_at, 30)
        S.TvScene.reopen_at -= 31
        self.assertGreaterEqual(time.time() - S.TvScene.reopen_at, 30)    # GET /api/tv/reopen and the scene say 204 / no line

    def test_transport_keys(self):
        pi = mock.Mock()
        pi.renderer.return_value = None
        for name, state, wake in (("next", "play", None), ("prev", "play", None), ("toggle", "pause", False),
                                  ("play", "pause", False), ("toggle", "stop", True), ("play", "stop", True)):
            pi.reset_mock()
            pi.fresh.return_value = ({"state": state}, None, None)
            S.PiPlayer.key(pi, name)
            if wake is None:
                pi.ensure_chain.assert_not_called()      # next / previous of a running track: no chain, no reopen
            else:
                pi.ensure_chain.assert_called_once_with(wake=wake)

    def test_ensure_chain_passes_start(self):
        pi = mock.MagicMock()
        S.PiPlayer.ensure_chain(pi)
        pi.oppo_on_usb.assert_called_once_with(reopen=True, wake=True)


class ReopenEndpoint(unittest.TestCase):
    def setUp(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        self.hc = http.client
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        p = mock.patch.object(S, "PI", FakePi())
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(setattr, S.TvScene, "reopen_at", S.TvScene.reopen_at)

    def get(self):
        c = self.hc.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        c.request("GET", "/api/tv/reopen")
        r = c.getresponse()
        return r.status, r.read(), r.getheader("Cache-Control")

    def test_window(self):
        S.TvScene.reopen_at = time.time() - 5
        st, body, cc = self.get()
        self.assertEqual((st, cc), (200, "no-store"))
        self.assertEqual(body, b"reopen %d" % int(S.TvScene.reopen_at))
        S.TvScene.reopen_at = time.time() - 31
        st, body, cc = self.get()
        self.assertEqual((st, body, cc), (204, b"", "no-store"))
        S.TvScene.reopen_at = 0
        self.assertEqual(self.get()[0], 204)

    def test_not_configured(self):
        with mock.patch.object(S, "PI", None):
            st, body, _ = self.get()
        self.assertEqual(st, 409)
        self.assertIn(b"not_configured", body)


if __name__ == "__main__":
    unittest.main()
