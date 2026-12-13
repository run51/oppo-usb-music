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


if __name__ == "__main__":
    unittest.main()
