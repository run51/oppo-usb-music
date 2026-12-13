"""The USB DAC firmware notice in /api/updates ('dac' block): installed (the USB player's agent) against the latest
release's firmware (DacFirmware's kept meta). Fakes only: no network, no player.
Run: python3 server/tests/test_dac_notice.py"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="oum-dacnotice-test-")
os.environ.update(DATA_DIR=os.path.join(TMP, "data"), MUSIC_ROOT=os.path.join(TMP, "music"))
os.makedirs(os.environ["MUSIC_ROOT"], exist_ok=True)
sys.path.insert(0, os.path.dirname(HERE))
import server as S            # noqa: E402

OURS = {"product": "OPPO UDP-205 USB DAC 7.1", "version": "3.40", "multichannel": True}
STOCK = {"product": "OPPO UDP-205 USB AUDIO 2.0 DAC", "version": "1.18", "multichannel": False}


class FakePi:
    def __init__(self, dac):
        self.renderers = {} if dac is None else {"usb_dac": dac}


class DacNotice(unittest.TestCase):
    def setUp(self):
        self.pi, self.cached, self.seen = S.PI, S.DacFirmware.cached, S.Updates.dac_seen
        S.Updates.dac_seen = None
        self.latest("3.42")

    def tearDown(self):
        S.PI, S.DacFirmware.cached, S.Updates.dac_seen = self.pi, self.cached, self.seen

    def latest(self, v):
        meta = {"mch": {"version": v}} if v else None
        S.DacFirmware.cached = classmethod(lambda cls: meta)

    def view(self, dac, **kw):
        S.PI = FakePi(dac)
        return S.Updates.view()["dac"]

    def test_behind(self):
        d = self.view(OURS)
        self.assertEqual((d["version"], d["latest"], d["behind"], d["multichannel"], d["known"]), ("3.40", "3.42", True, True, True))
        json.dumps(d)

    def test_up_to_date(self):
        self.assertFalse(self.view(dict(OURS, version="3.42"))["behind"])
        self.assertFalse(self.view(dict(OURS, version="3.43"))["behind"])

    def test_numeric_compare(self):
        self.assertEqual(S.dac_version_key("3.9"), (3, 9))
        self.assertGreater(S.dac_version_key("3.42"), S.dac_version_key("3.40"))
        self.assertGreater(S.dac_version_key("3.42"), S.dac_version_key("3.9"))
        self.assertTrue(self.view(dict(OURS, version="3.09"))["behind"])      # 3.09 -> 3.42
        self.latest("3.9")
        self.assertFalse(self.view(OURS)["behind"])                              # 3.9 is older than 3.40
        self.assertIsNone(S.dac_version_key("abc"))

    def test_not_ours_or_unknown(self):
        d = self.view(STOCK)
        self.assertEqual((d["behind"], d["version"], d["ours"], d["multichannel"], d["known"]), (False, None, False, False, True))
        S.Updates.dac_seen = None
        d = self.view(None)
        self.assertEqual((d["behind"], d["version"], d["known"]), (False, None, False))
        d = self.view(dict(OURS, product="Something else 7.1"))
        self.assertFalse(d["behind"])

    def test_no_meta_or_bad_version(self):
        self.latest(None)
        d = self.view(OURS)
        self.assertEqual((d["behind"], d["latest"]), (False, None))
        self.latest("dev")
        self.assertFalse(self.view(OURS)["behind"])
        self.latest("3.42")
        self.assertFalse(self.view(dict(OURS, version="?"))["behind"])

    def test_remembered_while_off(self):
        self.assertTrue(self.view(OURS)["behind"])
        d = self.view(None)                                   # the OPPO is off: the last description stays
        self.assertTrue(d["behind"])

    def test_no_player(self):
        S.PI = None
        S.Updates.dac_seen = dict(OURS)
        d = S.Updates.view()["dac"]
        self.assertFalse(d["behind"])
        self.assertFalse(d["known"])

    def test_cached_never_blocks(self):
        S.DacFirmware.cached = self.cached
        meta0 = S.DacFirmware.__dict__["meta"]
        S.DacFirmware.meta = classmethod(lambda cls: None)
        calls = []
        orig = S.DacFirmware.refresh
        S.DacFirmware.refresh = classmethod(lambda cls: calls.append(1))
        try:
            S.DacFirmware.kicked = 0
            self.assertIsNone(S.DacFirmware.cached())          # no kept meta: answered at once (refresh in background)
            import time
            time.sleep(0.2)
            self.assertEqual(len(calls), 1)
            self.assertIsNone(S.DacFirmware.cached())          # not kicked again within the hour
            time.sleep(0.1)
            self.assertEqual(len(calls), 1)
        finally:
            S.DacFirmware.refresh = orig
            S.DacFirmware.meta = meta0



class FakeDenon:
    def __init__(self, connected=True, power="ON", mute=False):
        self.state = {"connected": connected, "power": power, "mute": mute, "volume": -35.0}
        self.sent = []

    def send(self, *cmds):
        self.sent.extend(cmds)


class AmpMute(unittest.TestCase):
    """The Denon is muted for the firmware write and given back after: only what the write muted, never the volume."""

    def setUp(self):
        self.vc, self.cached = S.VOLUME_CONTROL, S.DacFirmware.cached
        S.DacFirmware.cached = classmethod(lambda cls: None)          # (never a real refresh from a test)
        S.VOLUME_CONTROL = "denon"
        self.saved = (S.PI, S.DENON, S.agent_request, S.playing_now, S.DacFirmware.ensure, S.time.sleep, S.OPPO)
        S.DacFlash.state = {"phase": "idle"}
        try:
            os.remove(S.DacFlash.MUTE_FILE)
        except OSError:
            pass
        calls = self.calls = []

        class Pi:
            def oppo_on_usb(self_):
                calls.append("on_usb")
        S.PI = Pi()
        S.playing_now = lambda: False

        class Oppo:
            def remote_key(self_, k):
                calls.append("key:" + k)
        S.OPPO = Oppo()
        S.DacFirmware.ensure = classmethod(lambda cls: {"mch": {"version": "3.42", "sha256": "0" * 64, "name": "x.bin"}})
        S.time.sleep = lambda s: None
        self.job_end = "done"

        def agent(path, body=None, timeout=10):
            if path == "/dac/flash":
                calls.append("flash")
                return 200, {"phase": "running"}
            return 200, {"usb_dac": dict(OURS, version="3.42") if self.job_end == "done" else None, "job": {"phase": self.job_end, "step": "verify", "log": [], "error": None if self.job_end == "done" else "dfu_failed"}}
        S.agent_request = agent

    def tearDown(self):
        S.VOLUME_CONTROL = self.vc
        S.DacFirmware.cached = self.cached
        S.PI, S.DENON, S.agent_request, S.playing_now, S.DacFirmware.ensure, S.time.sleep, S.OPPO = self.saved

    def run_flash(self, denon, end="done"):
        self.job_end = end
        S.DENON = denon
        S.DacFlash.start("mch")
        import threading
        for t in threading.enumerate():
            if t is not threading.current_thread() and t.daemon and t.is_alive() and t.name.startswith("Thread"):
                t.join(10)
        return S.DacFlash.view()

    def test_success(self):
        d = FakeDenon()
        v = self.run_flash(d)
        self.assertEqual(v["phase"], "done")
        self.assertEqual(d.sent, ["MUON", "MUOFF"])
        self.assertLess(self.calls.index("on_usb"), self.calls.index("flash"))
        self.assertFalse(os.path.exists(S.DacFlash.MUTE_FILE))

    def test_failure_still_restores(self):
        d = FakeDenon()
        v = self.run_flash(d, end="failed")
        self.assertEqual(v["phase"], "failed")
        self.assertEqual(d.sent, ["MUON", "MUOFF"])

    def test_exception_still_restores(self):
        d = FakeDenon()
        S.agent_request = lambda *a, **k: (404, None)           # agent too old
        S.DENON = d
        S.DacFlash.start("mch")
        import threading
        for t in threading.enumerate():
            if t.daemon and t is not threading.current_thread() and t.name.startswith("Thread"):
                t.join(10)
        self.assertEqual(S.DacFlash.view()["error"], "agent_too_old")
        self.assertEqual(d.sent, ["MUON", "MUOFF"])

    def test_already_muted_stays_muted(self):
        d = FakeDenon(mute=True)
        self.run_flash(d)
        self.assertEqual(d.sent, [])

    def test_off_or_unreachable_no_calls(self):
        for d in (FakeDenon(power="STANDBY"), FakeDenon(connected=False), None):
            self.run_flash(d)
            if d:
                self.assertEqual(d.sent, [])

    def test_denon_not_the_volume_control(self):
        for vc in ("oppo", "none"):
            S.VOLUME_CONTROL = vc
            d = FakeDenon()
            self.run_flash(d)
            self.assertEqual(d.sent, [])
            self.assertFalse(S.Updates.dac_view()["amp"])
        S.VOLUME_CONTROL = "denon"
        S.DENON = FakeDenon()
        self.assertTrue(S.Updates.dac_view()["amp"])
        S.DENON = None
        self.assertFalse(S.Updates.dac_view()["amp"])

    def test_volume_never_sent(self):
        d = FakeDenon()
        self.run_flash(d)
        self.assertTrue(all(c.startswith("MU") for c in d.sent))

    def test_leftover_after_restart(self):
        S.write_json_file(S.DacFlash.MUTE_FILE, {"muted_by_flash": True})
        d = FakeDenon(mute=True)
        S.DENON = d
        S.DacFlash.unmute_amp(delay=0)
        self.assertEqual(d.sent, ["MUOFF"])
        self.assertFalse(os.path.exists(S.DacFlash.MUTE_FILE))


if __name__ == "__main__":
    unittest.main()
