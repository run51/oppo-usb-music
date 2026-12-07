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
        answers = {"user/get": {"display_name": "Test Listener"}, "album/getFeatured": {"albums": {"items": [Q.ALBUM]}}, "album/get": Q.ALBUM, "catalog/search": {"albums": {"items": [Q.ALBUM]}},
                   "favorite/getUserFavorites": {"albums": {"items": [Q.ALBUM], "total": 1}}}
        self.session, self.client, self.fake, self.clk, _ = Q.make(answers, connected=False)
        self.catalog = S.qobuz.QobuzCatalog(self.client, clock=self.clk)
        self.covers_dir = tempfile.mkdtemp()
        self.fetched = []
        self.covers = S.qobuz.QobuzCovers(self.covers_dir, lambda url: self.fetched.append(url) or b"\xff\xd8\xff\xe0jpeg")
        for p in (mock.patch.object(S, "QOBUZ_COVERS", self.covers), mock.patch.object(S, "QOBUZ_SESSION", self.session),
                  mock.patch.object(S, "QOBUZ_CLIENT", self.client), mock.patch.object(S, "QOBUZ_CATALOG", self.catalog)):
            p.start()
            self.addCleanup(p.stop)

    def test_no_enabled_setting_configured_means_connected(self):
        self.assertNotIn("qobuz_enabled", S.SETTINGS)
        st, code = call("GET", "/api/qobuz/status")
        self.assertEqual((st["connected"], code), (False, 200))
        self.assertNotIn("enabled", st)
        self.assertEqual(call("GET", "/api/qobuz/home"), ({"error": "qobuz_not_connected"}, 401))
        self.assertEqual(self.fake.calls, [])
        call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789"})
        self.assertTrue(call("GET", "/api/qobuz/status")[0]["connected"])

    def test_secret_can_be_added_or_changed_after_connecting_without_the_token(self):
        self.assertEqual(call("POST", "/api/qobuz/secret", {"secret": "a" * 32}), ({"error": "qobuz_not_connected"}, 401))
        call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789"})
        st, code = call("POST", "/api/qobuz/secret", {"secret": "a" * 32})
        self.assertEqual((st["connected"], code), (True, 200))
        self.assertEqual(self.session.load()["secret"], "a" * 32)
        self.assertEqual(self.session.load()["token"], "tok-1234567890")                  # the token is kept
        self.assertEqual(call("POST", "/api/qobuz/secret", {"secret": "not-hex"}), ({"error": "qobuz_bad_secret"}, 400))
        self.assertEqual(self.session.load()["secret"], "a" * 32)                         # a bad one does not overwrite the good one

    def test_login_is_validated_and_a_refused_token_is_forgotten(self):
        self.fake.answers["user/get"] = 401
        st, code = call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789"})
        self.assertEqual((st, code), ({"error": "qobuz_bad_token"}, 401))
        self.assertFalse(self.session.connected)
        self.assertFalse(call("GET", "/api/qobuz/status")[0]["connected"])

    def test_token_refused_later_unconfigures(self):
        call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789"})
        self.fake.answers["album/getFeatured"] = 401
        self.assertEqual(call("GET", "/api/qobuz/home")[1], 401)
        self.assertFalse(call("GET", "/api/qobuz/status")[0]["connected"])

    def test_quality_setting(self):
        self.assertEqual(sorted(S.qobuz.QUALITIES), ["hires", "hires96", "lossless", "mp3"])
        base = dict(S.SETTINGS, oppo_host="192.0.2.1")
        out, err = S.clean_settings(dict(base, qobuz_quality="lossless"))
        self.assertEqual((err, out["qobuz_quality"]), (None, "lossless"))
        self.assertEqual(S.clean_settings(dict(base, qobuz_quality="flac9000"))[1], "qobuz_quality:unknown_quality")
        base.pop("qobuz_quality")
        self.assertEqual(S.clean_settings(base)[0]["qobuz_quality"], S.SETTINGS["qobuz_quality"])

    def test_cover_proxy(self):
        class H(Out):
            def send_image(h, path, cache):
                h.sent.append((path, cache))
        def cover(path):
            h = H()
            url = urllib.parse.urlparse(path)
            S.Handler.qobuz_get(h, url, urllib.parse.parse_qs(url.query))
            return h.sent[-1]
        self.assertEqual(cover("/api/qobuz/cover/abcdef1234567?s=300"), ({"error": "qobuz_not_connected"}, 401))
        call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789"})
        S.qobuz.cover_path("https://static.qobuz.com/images/covers/ab/cd/abcdef1234567_600.jpg", 300)
        path, cache = cover("/api/qobuz/cover/abcdef1234567?s=320")
        self.assertTrue(path.endswith("abcdef1234567-300.jpg") and os.path.isfile(path))
        self.assertEqual(self.fetched, ["https://static.qobuz.com/images/covers/ab/cd/abcdef1234567_300.jpg"])
        cover("/api/qobuz/cover/abcdef1234567?s=300")          # from the disk cache
        self.assertEqual(len(self.fetched), 1)
        self.assertEqual(cover("/api/qobuz/cover/..%2Fx?s=300")[0], None)
        self.assertEqual(len(self.fetched), 1)

    def test_login_status_browse_logout(self):
        self.assertEqual(call("GET", "/api/qobuz/status")[0]["connected"], False)
        self.assertEqual(call("GET", "/api/qobuz/home"), ({"error": "qobuz_not_connected"}, 401))
        st, code = call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789", "secret": "0" * 32})
        self.assertEqual((st["connected"], st["signed"], st["user"], code), (True, True, "Test Listener", 200))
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
