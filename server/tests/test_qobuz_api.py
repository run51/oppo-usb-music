"""The Qobuz routes of the page's server (foundation): off by default, read only, never on the remote listener.
Run: python3 -I server/tests/test_qobuz_api.py"""
import json
import os
import sys
import tempfile
import types
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402
import test_qobuz as Q        # noqa: E402

S = T.S


class Out:
    def __init__(self):
        self.sent = []
        self.send_json = lambda obj, code=200, **k: self.sent.append((obj, code))


def call(method, path, body=None):
    out = Out()
    url = urllib.parse.urlparse(path)
    q = urllib.parse.parse_qs(url.query)
    if method == "GET":
        S.Handler.qobuz_get(out, url, q)
    else:
        S.Handler.qobuz_post(out, url, body or {})
    return out.sent[-1]


class QobuzApi(unittest.TestCase):
    def setUp(self):
        answers = {"album/getFeatured": {"albums": {"items": [Q.ALBUM]}}, "album/get": Q.ALBUM, "catalog/search": {"albums": {"items": [Q.ALBUM]}},
                   "favorite/getUserFavorites": {"albums": {"items": [Q.ALBUM], "total": 1}}}
        self.session, self.client, self.fake, self.clk, _ = Q.make(answers, connected=False)
        self.catalog = S.qobuz.QobuzCatalog(self.client, clock=self.clk)
        for p in (mock.patch.object(S, "QOBUZ_ENABLED", True), mock.patch.object(S, "QOBUZ_SESSION", self.session),
                  mock.patch.object(S, "QOBUZ_CLIENT", self.client), mock.patch.object(S, "QOBUZ_CATALOG", self.catalog)):
            p.start()
            self.addCleanup(p.stop)

    def test_off_by_default(self):
        self.assertFalse(S.SETTINGS["qobuz_enabled"])
        with mock.patch.object(S, "QOBUZ_ENABLED", False):
            self.assertEqual(call("GET", "/api/qobuz/status")[0]["error"], "qobuz_disabled")
            self.assertEqual(call("GET", "/api/qobuz/home"), ({"error": "qobuz_disabled"}, 403))
            self.assertEqual(call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789"}), ({"error": "qobuz_disabled"}, 403))
        self.assertEqual(self.fake.calls, [])

    def test_login_status_browse_logout(self):
        self.assertEqual(call("GET", "/api/qobuz/status")[0]["connected"], False)
        self.assertEqual(call("GET", "/api/qobuz/home"), ({"error": "qobuz_not_connected"}, 401))
        st, code = call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789", "secret": "0" * 32})
        self.assertEqual((st["connected"], st["signed"], code), (True, True, 200))
        self.assertNotIn("tok-1234567890", json.dumps(st))
        self.assertEqual(len(call("GET", "/api/qobuz/home")[0]["rows"]), len(S.qobuz.FEATURED))
        self.assertEqual(call("GET", "/api/qobuz/album/abc123")[0]["id"], "abc123")
        self.assertEqual(call("GET", "/api/qobuz/search?q=harbour")[0]["albums"][0]["id"], "abc123")
        self.assertEqual(call("GET", "/api/qobuz/favorites?kind=albums")[0]["total"], 1)
        self.assertEqual(call("GET", "/api/qobuz/album/..%2Fx")[1], 400)
        self.assertEqual(call("GET", "/api/qobuz/favorites?kind=nope")[1], 400)
        self.assertEqual(call("GET", "/api/qobuz/favorites?offset=x")[1], 400)
        self.assertEqual(call("GET", "/api/qobuz/unknown")[1], 404)
        self.assertEqual(call("POST", "/api/qobuz/logout")[0]["connected"], False)
        self.assertEqual(call("GET", "/api/qobuz/home")[1], 401)

    def test_bad_login_values_are_refused(self):
        self.assertEqual(call("POST", "/api/qobuz/login", {"token": "x", "app_id": "123456789"})[0]["error"], "qobuz_bad_token")
        self.assertEqual(call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "abc"})[0]["error"], "qobuz_bad_app_id")
        self.assertFalse(self.session.connected)

    def test_never_on_the_remote_listener(self):
        self.assertFalse([k for k in S.RemoteHandler.ROUTES if "qobuz" in k[1].lower()])
        self.assertFalse(any("qobuz" in v.lower() for v in S.RemoteHandler.ROUTES.values()))


if __name__ == "__main__":
    unittest.main()
