"""The Qobuz routes of the page's server (foundation): off by default, read only, never on the remote listener.
Run: python3 -I server/tests/test_qobuz_api.py"""
import io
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
        self.headers = {"Host": "192.168.2.59:47283"}
        # qobuz_post special-cases /api/qobuz/play by calling self.qobuz_play: bound here too (real Handler method,
        # this fake object as self), so routing through qobuz_post is exercised, not just qobuz_play on its own.
        self.qobuz_play = types.MethodType(S.Handler.qobuz_play, self)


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

    def test_card_flow_states_and_the_password_stays_out(self):
        pw = "Zx9-hunter2-SENTINEL"
        self.fake.answers["user/login"] = {"user_auth_token": "tok-from-qobuz-123", "user": {"display_name": "Some One"}}
        self.fake.answers["user/get"] = {"display_name": "Some One", "credential": {"label": "Sublime", "parameters": {"lossless_streaming": True}}}
        self.assertEqual(call("GET", "/api/qobuz/status")[0]["state"], "missing_app_id")
        self.fake.answers["catalog/search"] = {"tracks": {"items": []}}
        def down():
            raise S.qobuz.QobuzError("qobuz_discovery_failed", 502)
        with mock.patch.object(S.qobuz, "discover", down):
            self.assertEqual(call("POST", "/api/qobuz/signin", {"email": "a@b.c", "password": pw}), ({"error": "qobuz_discovery_failed"}, 502))
        self.assertEqual(self.fake.calls, [])                                  # no login attempted without an application id
        self.assertEqual(call("POST", "/api/qobuz/app", {"app_id": "12x"}), ({"error": "qobuz_bad_app_id"}, 400))
        self.fake.answers["user/login"] = 401
        found = lambda: {"app_id": "123456789", "candidates": ["1" * 32]}
        with mock.patch.object(S.qobuz, "discover", found):
            st, code = call("POST", "/api/qobuz/signin", {"email": "a@b.c", "password": pw})
        self.assertEqual((st, code), ({"error": "qobuz_bad_credentials"}, 401))
        st = call("GET", "/api/qobuz/status")[0]
        self.assertEqual((st["state"], st["appId"], st["auto"], st["connected"]), ("not_connected", True, True, False))
        self.assertNotIn("1" * 32, json.dumps(st))
        self.fake.answers["user/login"] = 401
        st, code = call("POST", "/api/qobuz/signin", {"email": "a@b.c", "password": pw})
        self.assertEqual((st, code), ({"error": "qobuz_bad_credentials"}, 401))
        self.fake.answers["user/login"] = {"user_auth_token": "tok-from-qobuz-123", "user": {"display_name": "Some One"}}
        st, code = call("POST", "/api/qobuz/signin", {"email": "a@b.c", "password": pw})
        self.assertEqual((st["state"], st["user"], code, st["secretMissing"]), ("connected", "Some One", 200, True))
        self.assertNotIn(pw, json.dumps(st))
        chk, code = call("POST", "/api/qobuz/check", {})
        self.assertEqual((chk["user"], chk["plan"], chk["quality"], code), ("Some One", "Sublime", "lossless", 200))
        self.assertEqual(chk["playback"], {"ok": False, "reason": "qobuz_no_secret"})
        self.assertEqual(chk["status"]["secretState"], "missing")
        self.assertEqual(call("POST", "/api/qobuz/check", {"target": "no spaces!"}), ({"error": "qobuz_bad_target"}, 400))
        with open(self.session.path) as f:
            self.assertNotIn(pw, f.read())
        self.fake.answers["user/get"] = 401                                  # token expired
        self.assertEqual(call("POST", "/api/qobuz/check", {}), ({"error": "qobuz_login_required"}, 401))
        st = call("GET", "/api/qobuz/status")[0]
        self.assertEqual((st["state"], st["connected"], st["user"]), ("expired", False, "Some One"))
        self.assertEqual(call("POST", "/api/qobuz/logout", {})[0]["state"], "missing_app_id")

    def test_browser_sign_in_routes(self):
        code, key = "code-FAKE-1234abcd", "Zk3pQ9wLm2"
        found = lambda: {"app_id": "123456789", "candidates": [], "private_key": key}
        self.fake.answers["oauth/callback"] = lambda url, body: {"token": "oauth-token-123456"} if "code=" + code in url else 401
        self.fake.answers["user/login"] = {"user": {"display_name": "Oauth Person"}}
        self.fake.answers["catalog/search"] = {"tracks": {"items": []}}
        with mock.patch.object(S.qobuz, "discover", found):
            out, status = call("POST", "/api/qobuz/oauth-start", {})
        self.assertEqual(status, 200)
        self.assertEqual(out["url"], "https://www.qobuz.com/signin/oauth?ext_app_id=123456789&redirect_url=http://192.168.2.59:47283/api/qobuz/oauth-callback")
        self.assertEqual(out["kind"], "lan")
        self.assertNotIn(key, json.dumps(out))
        self.assertEqual(call("POST", "/api/qobuz/oauth-finish", {"pasted": "nonsense words"}), ({"error": "qobuz_oauth_bad_code"}, 400))
        self.assertEqual(call("POST", "/api/qobuz/oauth-finish", {"pasted": "http://localhost:1/?code=wrong-code"}), ({"error": "qobuz_oauth_refused"}, 401))
        st, status = call("POST", "/api/qobuz/oauth-finish", {"pasted": "http://192.168.2.59:47283/api/qobuz/oauth-callback?code=%s" % code})
        self.assertEqual((st["state"], st["user"], status), ("connected", "Oauth Person", 200))
        self.assertNotIn(key, json.dumps(st))
        self.assertNotIn(code, open(self.session.path).read())

    def _callback(self, query, lang="fr-FR"):
        class H:
            OAUTH_PAGE, OAUTH_TEXTS = S.Handler.OAUTH_PAGE, S.Handler.OAUTH_TEXTS
            headers = {"Accept-Language": lang}
            def __init__(h):
                h.out, h.status, h.hdrs = io.BytesIO(), None, {}
                h.wfile = h.out
            def send_response(h, c): h.status = c
            def send_header(h, k, v): h.hdrs[k] = v
            def end_headers(h): pass
        h = H()
        S.Handler.qobuz_oauth_callback(h, urllib.parse.urlparse("/api/qobuz/oauth-callback?" + query))
        return h.status, h.hdrs, h.out.getvalue().decode()

    def _oauth_fakes(self, code):
        self.fake.answers["oauth/callback"] = lambda url, body: {"token": "oauth-token-123456"} if "code=" + code in url else 401
        self.fake.answers["user/login"] = {"user": {"display_name": "Lan Person"}}
        self.fake.answers["catalog/search"] = {"tracks": {"items": []}}

    def test_automatic_callback_on_the_lan_address(self):
        code, key = "code-FAKE-1234abcd", "Zk3pQ9wLm2"
        self._oauth_fakes(code)
        found = lambda: {"app_id": "123456789", "candidates": [], "private_key": key}
        # nothing pending: refused before any call to Qobuz
        status, hdrs, page = self._callback("code=" + code)
        self.assertIn("Connexion non démarrée", page)
        self.assertEqual(self.fake.calls, [])
        with mock.patch.object(S.qobuz, "discover", found):
            out, _ = call("POST", "/api/qobuz/oauth-start", {"origin": "http://192.168.2.59:47283"})
        self.assertEqual(out["kind"], "lan")
        self.assertTrue(call("GET", "/api/qobuz/status")[0]["oauthPending"])
        status, hdrs, page = self._callback("code=wrong")                              # refused code: no token, the pending is used up
        self.assertIn("Connexion non terminée", page)
        self.assertFalse(self.session.connected)
        status, hdrs, page = self._callback("code=" + code)
        self.assertIn("Connexion non démarrée", page)                                   # (single use)
        with mock.patch.object(S.qobuz, "discover", found):
            call("POST", "/api/qobuz/oauth-start", {"origin": "http://192.168.2.59:47283"})
        status, hdrs, page = self._callback("code_autorisation=" + code)
        self.assertEqual(status, 200)
        self.assertIn("Qobuz est connecté", page)
        self.assertEqual((hdrs["Referrer-Policy"], hdrs["Cache-Control"]), ("no-referrer", "no-store"))
        for secret in (code, key, "oauth-token-123456"):
            self.assertNotIn(secret, page)
        st = call("GET", "/api/qobuz/status")[0]
        self.assertEqual((st["state"], st["user"], st["redirect"], st["oauthPending"]), ("connected", "Lan Person", "lan", False))
        self.assertNotIn(code, open(self.session.path).read())

    def test_pending_expires_after_ten_minutes_and_remote_never_has_the_route(self):
        import inspect, time as _t
        self._oauth_fakes("code-FAKE-1234abcd")
        found = lambda: {"app_id": "123456789", "candidates": [], "private_key": "Zk3pQ9wLm2"}
        with mock.patch.object(S.qobuz, "discover", found):
            call("POST", "/api/qobuz/oauth-start", {})
        real = _t.time()
        with mock.patch.object(S.qobuz.time, "time", lambda: real + 601):
            self.assertIn("Connexion non démarrée", self._callback("code=code-FAKE-1234abcd")[2])
        self.assertEqual([c for c in self.fake.calls if "oauth/callback" in c[0]], [])
        src = inspect.getsource(S.RemoteHandler)
        self.assertNotIn("qobuz", src.lower())                                            # the mutual-TLS listener has no Qobuz route at all

    def test_the_redirect_choice_and_its_memory(self):
        found = lambda: {"app_id": "123456789", "candidates": [], "private_key": "Zk3pQ9wLm2"}
        def start(origin, mode=None):
            with mock.patch.object(S.qobuz, "discover", found):
                return call("POST", "/api/qobuz/oauth-start", {"origin": origin, "mode": mode} if mode else {"origin": origin})[0]
        loc = "redirect_url=http://localhost:%d" % S.PORT
        self.assertEqual(start("http://nas.local:8098")["kind"], "lan")
        self.assertEqual(start("http://localhost:8098")["kind"], "lan")                    # the browser on the server's own machine
        for bad in ("http://evil.example:8098", "http://8.8.8.8:8098", "https://192.168.2.59:47283", "http://user@192.168.2.59", "javascript:alert(1)", "http://192.168.2.59:99999"):
            out = start(bad)
            self.assertEqual(out["kind"], "localhost", bad)
            self.assertTrue(out["url"].endswith(loc), bad)
        self.assertEqual(start("http://192.168.2.59:47283", "localhost")["kind"], "localhost")
        self.session.remember_redirect("localhost")                                       # what worked is used first from now on
        self.assertEqual(start("http://192.168.2.59:47283")["kind"], "localhost")
        self.assertEqual(start("http://192.168.2.59:47283", "lan")["kind"], "lan")
        self.assertEqual(call("GET", "/api/qobuz/status")[0]["redirect"], "localhost")

    def test_pasting_back_records_the_redirect_that_worked(self):
        code = "code-FAKE-1234abcd"
        self._oauth_fakes(code)
        found = lambda: {"app_id": "123456789", "candidates": [], "private_key": "Zk3pQ9wLm2"}
        with mock.patch.object(S.qobuz, "discover", found):
            call("POST", "/api/qobuz/oauth-start", {"origin": "http://192.168.2.59:47283"})
        call("POST", "/api/qobuz/oauth-finish", {"pasted": "http://192.168.2.59:47283/api/qobuz/oauth-callback?code=" + code})
        self.assertEqual(call("GET", "/api/qobuz/status")[0]["redirect"], "lan")

    def test_oauth_start_when_the_player_cannot_be_read(self):
        def down():
            raise S.qobuz.QobuzError("qobuz_discovery_failed", 502)
        with mock.patch.object(S.qobuz, "discover", down):
            self.assertEqual(call("POST", "/api/qobuz/oauth-start", {}), ({"error": "qobuz_discovery_failed"}, 502))

    def test_paused_state(self):
        call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789"})
        self.fake.answers["album/getFeatured"] = 429
        call("GET", "/api/qobuz/home")
        st = call("GET", "/api/qobuz/status")[0]
        self.assertEqual((st["state"], st["connected"]), ("paused", True))
        self.assertGreater(st["pausedFor"], 0)

    def test_check_proves_playback_on_a_track_an_album_an_address_or_by_itself(self):
        call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789", "secret": "a" * 32})
        ALB = {"tracks": {"items": [{"id": 5, "streamable": False}, {"id": 6, "streamable": True}]}}
        self.fake.answers.update({"album/get": ALB, "catalog/search": {"tracks": {"items": [{"id": 9, "streamable": True}]}},
                                  "track/getFileUrl": lambda url, body: {"url": "https://cdn/x?sig=NEVERSHOWN", "mime_type": "audio/flac", "bit_depth": 24, "sampling_rate": 96}})
        def tid(n):
            return [dict(urllib.parse.parse_qsl(u.split("?")[1]))["track_id"] for u, h in self.fake.calls if "getFileUrl" in u][n]
        out, code = call("POST", "/api/qobuz/check", {"target": "1001"})
        self.assertEqual(out["playback"], {"ok": True, "format": "flac", "bits": 24, "rate": 96, "of": "track"})
        self.assertEqual(tid(-1), "1001")
        self.assertEqual(out["status"]["secretState"], "validated")
        self.assertNotIn("NEVERSHOWN", json.dumps(out))
        out, code = call("POST", "/api/qobuz/check", {"target": "jj5cqqifdbkyy"})            # an album id: its first streamable track
        self.assertEqual((out["playback"]["ok"], out["playback"]["of"], tid(-1)), (True, "album", "6"))
        out, code = call("POST", "/api/qobuz/check", {"target": "https://play.qobuz.com/album/some-title-some-artist/jj5cqqifdbkyy"})
        self.assertEqual((out["playback"]["of"], tid(-1)), ("album", "6"))
        out, code = call("POST", "/api/qobuz/check", {"target": "open.qobuz.com/track/12345"})
        self.assertEqual((out["playback"]["of"], tid(-1)), ("track", "12345"))
        out, code = call("POST", "/api/qobuz/check", {})                                    # nothing typed: a track is picked, the check still runs
        self.assertEqual((out["playback"]["ok"], "of" in out["playback"], tid(-1)), (True, False, "9"))

    def test_check_failures_are_precise_and_do_not_pause_qobuz(self):
        call("POST", "/api/qobuz/login", {"token": "tok-1234567890", "app_id": "123456789", "secret": "a" * 32})
        self.fake.answers["catalog/search"] = {"tracks": {"items": [{"id": 9, "streamable": True}]}}
        for status, reason in ((400, "qobuz_bad_signature"), (403, "qobuz_not_allowed"), (404, "qobuz_track_not_streamable")):
            self.fake.answers["track/getFileUrl"] = status
            out, code = call("POST", "/api/qobuz/check", {})
            self.assertEqual((out["playback"]["reason"], code), (reason, 200))
            self.assertEqual(out["status"]["pausedFor"], 0)
        self.assertEqual(out["status"]["connected"], True)
        self.fake.answers["track/getFileUrl"] = 400
        self.assertEqual(call("POST", "/api/qobuz/check", {})[0]["status"]["secretState"], "refused")
        self.fake.answers["track/getFileUrl"] = {"nothing": 1}
        self.assertEqual(call("POST", "/api/qobuz/check", {})[0]["playback"]["reason"], "qobuz_hires_not_streamable")
        self.fake.answers["album/get"] = {"tracks": {"items": [{"id": 5, "streamable": False}]}}
        self.assertEqual(call("POST", "/api/qobuz/check", {"target": "albumwithnone1"})[0]["playback"]["reason"], "qobuz_track_not_streamable")

    def test_target_parsing(self):
        T = S.qobuz.target_of
        self.assertEqual([T(x) for x in ("", None, "  ")], [None, None, None])
        self.assertEqual(T("12345"), ("track", "12345"))
        self.assertEqual(T("jj5cqqifdbkyy"), ("album", "jj5cqqifdbkyy"))
        self.assertEqual(T("0060075325555"), ("album", "0060075325555"))
        self.assertEqual(T("https://play.qobuz.com/fr-fr/album/slug/jj5cqqifdbkyy?x=1"), ("album", "jj5cqqifdbkyy"))
        self.assertEqual(T("https://play.qobuz.com/album/jj5cqqifdbkyy"), ("album", "jj5cqqifdbkyy"))
        self.assertEqual(T("https://open.qobuz.com/track/98765"), ("track", "98765"))
        self.assertEqual(T("https://www.qobuz.com/fr-fr/album/a-title-an-artist/jj5cqqifdbkyy"), ("album", "jj5cqqifdbkyy"))
        for bad in ("two words", "https://play.qobuz.com/", "https://play.qobuz.com/artist/123", "x" * 50):
            with self.assertRaises(S.qobuz.QobuzError):
                T(bad)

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

    def test_play_route_reaches_the_pi(self):
        calls = []

        class StubPi:
            def play_qobuz(self, kind, ident, ids, start=0, shuffle=False, start_id=None):
                calls.append((kind, ident, ids, start))
                return {"ok": True, "mode": "pi", "start": 0}

        with mock.patch.object(S, "PI", StubPi()):
            out, code = call("POST", "/api/qobuz/play", {"kind": "album", "id": "abc123", "start": 0})
        self.assertEqual((out, code, calls), ({"ok": True, "mode": "pi", "start": 0}, 200, [("album", "abc123", None, 0)]))
        with mock.patch.object(S, "PI", None):
            self.assertEqual(call("POST", "/api/qobuz/play", {"kind": "album", "id": "abc123"})[1], 409)

    def test_play_route_maps_qobuz_errors(self):
        class StubPi:
            def play_qobuz(self, *a, **k):
                raise S.qobuz.QobuzError("qobuz_not_connected", 401)

        with mock.patch.object(S, "PI", StubPi()):
            self.assertEqual(call("POST", "/api/qobuz/play", {"kind": "album", "id": "x"}), ({"error": "qobuz_not_connected"}, 401))


class FakeBody:
    """An opener's answer: a fixed byte string, read() in chunks, usable as a context manager."""
    def __init__(self, data):
        self.data = data

    def read(self, n=-1):
        chunk, self.data = (self.data[:n], self.data[n:]) if n > 0 else (self.data, b"")
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_flac_bytes(rate=96000, channels=2, bits=24, samples=1000, padding=4000):
    """Just enough of a FLAC file for flac_streaminfo to read back {rate, channels, bits, samples} (fLaC + a
    STREAMINFO metadata block; block/frame sizes and the md5 are left at 0, never read by flac_streaminfo)."""
    packed = ((rate << 44) | ((channels - 1) << 41) | ((bits - 1) << 36) | samples).to_bytes(8, "big")
    block = b"\x00" * 10 + packed + b"\x00" * 16       # minblock/maxblock/minframe/maxframe + packed + md5 = 34 bytes
    return b"fLaC" + bytes([0x80, 0, 0, 34]) + block + b"\x00" * padding


class QobuzPlayerTests(unittest.TestCase):
    """QobuzPlayer (PiPlayer's /pi/qobuz/ counterpart of TidalPlayer): build, first_playable, ensure, now, status_album,
    against a fake catalogue and a fake download (no network)."""
    def setUp(self):
        answers = {"album/get": Q.ALBUM, "playlist/get": {"id": 7, "name": "Calm", "tracks": {"items": Q.ALBUM["tracks"]["items"]}},
                   "track/get": Q.ALBUM["tracks"]["items"][0],
                   "track/getFileUrl": {"url": "https://cdn.qobuz.com/t.flac", "mime_type": "audio/flac", "bit_depth": 24, "sampling_rate": 96.0}}
        self.session, self.client, self.fake, self.clk, _ = Q.make(answers)
        self.catalog = S.qobuz.QobuzCatalog(self.client, clock=self.clk)
        self.cache_dir = tempfile.mkdtemp()
        self.cache = S.TidalCache(self.cache_dir, "share", 10)
        self.player = S.QobuzPlayer(self.catalog, self.client, self.cache)
        self.downloaded = []
        self.player.fetcher.opener = lambda req, timeout: self.downloaded.append(req.full_url) or FakeBody(fake_flac_bytes())
        patch = mock.patch.object(S, "SETTINGS", dict(S.SETTINGS, qobuz_quality="hires"))
        patch.start()
        self.addCleanup(patch.stop)

    def make_queue(self, kind, ident, ids=None):
        key, folder, title, artist, album_id, tracks = self.player.build(kind, ident, ids)
        q = S.QobuzQueue(key, folder, title, artist, album_id, tracks, self.cache_dir)
        os.makedirs(q.dir, exist_ok=True)
        return q

    def test_build_album_only_keeps_available_tracks(self):
        q = self.make_queue("album", "abc123")
        self.assertEqual(q.folder, "oabc123")
        self.assertEqual([t["id"] for t in q.tracks], [1001, 1002])
        # album_detail's track items carry no "cover" of their own: the album's own cover is used (entry()'s fallback)
        self.assertEqual(q.tracks[0]["cover"], "/api/qobuz/cover/abcdef1234567?s=320")

    def test_build_playlist_and_loose_tracks(self):
        q = self.make_queue("playlist", "7")
        self.assertTrue(q.folder.startswith("o") and len(q.tracks) == 2)
        q2 = self.make_queue("tracks", "", ["1001"])
        self.assertEqual(q2.tracks[0]["title"], "Opening")
        with self.assertRaises(ValueError):
            self.player.build("tracks", "", ["not-a-number"])
        with self.assertRaises(ValueError):
            self.player.build("mix", "x", None)      # Qobuz has no mixes: not a valid kind here

    def test_build_radios(self):
        self.fake.answers.update({"track/get": Q.raw_track(99), "dynamic/suggest": {"tracks": {"items": [Q.raw_track(i) for i in range(11, 17)]}},
                                  "artist/getSimilarArtists": {"artists": {"items": [{"id": 8, "name": "Close"}]}},
                                  "artist/page": lambda url, body: Q.page(int(url.split("artist_id=")[1].split("&")[0]), "Band", [80, 81, 82])})
        q = self.make_queue("track_radio", "99")
        self.assertEqual([t["id"] for t in q.tracks], [99] + list(range(11, 17)))     # the track itself first, then the suggestions
        self.assertEqual((q.title, q.artist), ("Radio · Song 99", "Band 99"))
        self.assertTrue(q.folder.startswith("o") and q.key.startswith("radio:track_radio:99:"))
        with mock.patch.object(S.SimGraph, "similar", lambda name, limit=60: []), mock.patch.object(S.SimGraph, "learn") as learn, \
                mock.patch.object(S.SimGraph, "save"):
            q2 = self.make_queue("artist_radio", "599")
            learn.assert_called_once_with("Band", [("Close", 2.0)])                  # Qobuz's neighbours teach the similarity graph
        self.assertEqual((q2.title, q2.artist), ("Radio · Band", "Band"))
        self.assertTrue(q2.tracks and all(t["id"] in (80, 81, 82) for t in q2.tracks))
        for bad in ("x", ""):
            with self.assertRaises(ValueError):
                self.player.build("track_radio", bad, None)
        self.fake.answers.update({"track/get": Q.raw_track(98, streamable=False, previewable=False), "dynamic/suggest": {"tracks": {"items": []}},
                                  "artist/page": Q.page(598, "Band 98", [])})
        self.catalog.clear()
        with self.assertRaises(RuntimeError) as cm:                                   # a seed that cannot be streamed and nothing else to play
            self.player.build("track_radio", "98", None)
        self.assertEqual(str(cm.exception), "qobuz_empty")

    def test_radio_tracks_are_fetched_at_the_quality_asked(self):
        self.fake.answers.update({"track/get": Q.raw_track(99), "dynamic/suggest": {"tracks": {"items": [Q.raw_track(i) for i in range(11, 18)]}}})
        for pos, (quality, fmt) in enumerate((("lossless", "format_id=6"), ("hires96", "format_id=7")), 1):
            with mock.patch.object(S, "SETTINGS", dict(S.SETTINGS, qobuz_quality=quality)):
                q = self.make_queue("track_radio", "99")
                self.player.ensure(q, pos, strict=True)
            self.assertIn(fmt, [u for u, _ in self.fake.calls if "getFileUrl" in u][-1])
            self.catalog.clear()
            self.clk.t += 100

    def test_first_playable_and_ensure_download_then_cache_hit(self):
        q = self.make_queue("album", "abc123")
        pos, info = self.player.first_playable(q, 0)
        self.assertEqual(pos, 0)
        self.assertTrue(self.player.ensure(q, pos, info, strict=True))
        self.assertEqual(self.downloaded, ["https://cdn.qobuz.com/t.flac"])
        self.assertEqual(q.state[0], "cached")
        self.assertEqual(q.fmt[0]["bits"], 24)
        self.assertTrue(os.path.isfile(q.path(0)))
        # a second call does not download again: the cache index says this file is already that track's
        self.downloaded.clear()
        pos2, info2 = self.player.first_playable(q, 0)
        self.assertEqual((pos2, info2), (0, None))

    def test_a_refusal_is_recorded_and_the_next_track_is_offered(self):
        self.fake.answers["track/getFileUrl"] = {"sample": True}      # every quality refused: qobuz_hires_not_streamable
        q = self.make_queue("album", "abc123")
        with self.assertRaises(RuntimeError):
            self.player.first_playable(q, 0)
        # both tracks are refused in turn (MAX_REFUSED=8 is not reached with only 2)
        self.assertEqual(q.state, ["refused", "refused"])

    def test_now_and_status_album(self):
        q = self.make_queue("album", "abc123")
        q.mode = "pi"
        now = self.player.now(q, 0, player="pi", uid="m1", queueVersion=1)
        self.assertEqual((now["kind"], now["album"], len(now["queue"])), ("qobuz", "oabc123", 2))
        album = S.QobuzPlayer.status_album(now, {"track": 1})
        self.assertEqual(album, {"id": "oabc123", "title": "Harbour Lights (Deluxe)", "artist": "The Quiet Meridian",
                                 "cover": "/api/qobuz/cover/abcdef1234567?s=320"})


class PiPlayerQobuzTests(unittest.TestCase):
    """PiPlayer's Qobuz wiring (qobuz_queue, qobuz_uris, play_qobuz, add_qobuz, the shared /api/queue/add and
    /api/qobuz/play routes, the status's now.kind): a FakeMpd stands in for MPD, no OPPO/Denon reached."""
    def setUp(self):
        answers = {"album/get": Q.ALBUM, "track/getFileUrl": {"url": "https://cdn.qobuz.com/t.flac", "mime_type": "audio/flac",
                                                               "bit_depth": 16, "rate": 44100}}
        self.session, self.client, self.fake, self.clk, _ = Q.make(answers)
        self.catalog = S.qobuz.QobuzCatalog(self.client, clock=self.clk)
        self.cache_dir = tempfile.mkdtemp()
        self.cache = S.TidalCache(self.cache_dir, "share", 10)
        self.player = S.QobuzPlayer(self.catalog, self.client, self.cache)
        self.downloaded = []
        self.player.fetcher.opener = lambda req, timeout: self.downloaded.append(req.full_url) or FakeBody(fake_flac_bytes())

        self.pi = S.PiPlayer.__new__(S.PiPlayer)
        self.pi.qobuz, self.pi.tidal, self.pi.radio, self.pi.last_radio = {}, {}, {}, None
        self.pi.qobuz_recent = __import__("collections").deque(maxlen=400)
        self.pi.mpd = self.FakeMpd()
        self.pi.chain_lock = __import__("threading").Lock()
        self.pi.DSP_OUTPUT = "OPPO (DSP)"
        self.pi.ensure_chain = lambda: None
        self.pi.dsp_follow = lambda *a, **k: None
        self.pi.refresh = lambda: None
        self.pi.fresh = lambda age=0.8: ({"state": "stop", "song": "", "playlistlength": "0"}, {}, True)
        self.pi._answer = lambda: {"ok": True, "version": 0, "index": -1, "count": len(self.pi.mpd.playlist)}

        for p in (mock.patch.object(S, "QOBUZ_SESSION", self.session), mock.patch.object(S, "QOBUZ_CATALOG", self.catalog),
                  mock.patch.object(S, "QOBUZ_CLIENT", self.client), mock.patch.object(S, "QOBUZ_PLAYER", self.player),
                  mock.patch.object(S, "TIDAL_CACHE", self.cache), mock.patch.object(S, "DLNA_BASE", "http://pi:8098")):
            p.start()
            self.addCleanup(p.stop)

    class FakeMpd:
        def __init__(self):
            self.playlist, self.log = [], []

        def command(self, cmd, *args):
            self.log.append((cmd,) + args)
            if cmd == "clear":
                self.playlist = []
            elif cmd == "add":
                self.playlist.insert(args[1] if len(args) > 1 else len(self.playlist), args[0])
            return []

        def commands(self, cmds):
            return [self.command(*c) for c in cmds]

    def test_qobuz_queue_requires_a_connected_session(self):
        self.session.clear()
        with self.assertRaises(S.qobuz.QobuzError) as cm:
            self.pi.qobuz_queue("album", "abc123", None)
        self.assertEqual(cm.exception.code, "qobuz_not_connected")

    def test_qobuz_uris_token_and_purge(self):
        q, start = self.pi.qobuz_queue("album", "abc123", None)
        uris = self.pi.qobuz_uris(q)
        self.assertEqual(len(uris), 2)
        self.assertTrue(all(u.startswith("http://pi:8098/pi/qobuz/") and u.endswith(".flac") for u in uris))
        got = self.pi.qobuz_of(uris[0])
        self.assertEqual(got, (q, 0))
        self.assertIsNone(self.pi.qobuz_of("/pi/qobuz/not-a-token.flac"))
        for i in range(20001):
            self.pi.qobuz[("%032x" % i)] = (q, 0)
        self.pi.qobuz_uris(q)
        self.assertLessEqual(len(self.pi.qobuz), 20000)

    def test_play_qobuz_clears_and_queues_the_album(self):
        self.pi.prefetch_qobuz = lambda *a, **k: None       # deterministic: only the strict start-track download here
        result = self.pi.play_qobuz("album", "abc123", None)
        self.assertEqual(result, {"ok": True, "mode": "pi", "start": 0})
        self.assertEqual(self.pi.mpd.log[0], ("clear",))
        self.assertEqual(len([c for c in self.pi.mpd.log if c[0] == "add"]), 2)
        self.assertEqual(self.pi.mpd.log[-1], ("play", 0))
        self.assertEqual(self.downloaded, ["https://cdn.qobuz.com/t.flac"])

    def test_add_qobuz_starts_when_idle_and_appends_when_playing(self):
        result = self.pi.add_qobuz({"qobuz": {"kind": "album", "id": "abc123"}})
        self.assertEqual(result["added"], 2)
        self.assertEqual(self.pi.mpd.log[-1][0], "play")
        self.pi.fresh = lambda age=0.8: ({"state": "play", "song": "0", "playlistlength": "2"}, {}, True)
        self.pi.mpd.log.clear()
        self.pi.add_qobuz({"qobuz": {"kind": "album", "id": "abc123"}, "where": "next"})
        self.assertTrue(all(c[0] == "add" for c in self.pi.mpd.log))

    def test_add_dispatches_qobuz_body(self):
        self.pi.add_qobuz = lambda body: {"called": "qobuz", "body": body}
        self.pi.add_tidal = lambda body: {"called": "tidal"}
        self.assertEqual(self.pi.add({"qobuz": {"kind": "album", "id": "x"}})["called"], "qobuz")

    def test_queue_add_route_maps_qobuz_errors(self):
        out = Out()
        url = urllib.parse.urlparse("/api/queue/add")
        with mock.patch.object(S, "PI", self.pi):
            self.session.clear()       # qobuz_queue requires a connected session: QobuzError("qobuz_not_connected")
            S.Handler.queue_post(out, url, {"qobuz": {"kind": "album", "id": "abc123"}})
        self.assertEqual(out.sent[-1], ({"error": "qobuz_not_connected"}, 401))

    # ---- radios and the endless play, with Qobuz as the queue's service
    def endless_setup(self, state_song=1, playing_last=True, suggest=None, mix="mix", local=()):
        """A Qobuz album queued (tracks 1001, 1002) and playing its last track; Qobuz suggests `suggest`."""
        self.fake.answers.update({"track/get": Q.raw_track(1002), "dynamic/suggest": {"tracks": {"items": suggest if suggest is not None else
                                  [Q.raw_track(i) for i in range(11, 31)]}}, "artist/getSimilarArtists": {"artists": {"items": []}},
                                  "artist/page": Q.page(42, "The Quiet Meridian", [])})
        q, _ = self.pi.qobuz_queue("album", "abc123", None)
        uris = self.pi.qobuz_uris(q)
        self.pi.mpd.playlist = list(uris)
        self.pi.mpd.objects = lambda lines, starts=(): [{"file": u} for u in self.pi.mpd.playlist]
        self.pi.endless, self.pi._extending, self.pi.radio_mix = True, False, mix
        self.pi.fresh = lambda age=0.8: ({"state": "play", "song": str(state_song), "playlistlength": str(len(self.pi.mpd.playlist))},
                                         {"file": uris[state_song], "Artist": "The Quiet Meridian"}, True)
        self.pi._local_picks = lambda artist, queued, want: (list(local), 3)
        self.pi.prefetch_qobuz = lambda *a, **k: None
        self.learnt = []
        for p in (mock.patch.object(S.SimGraph, "learn", lambda seed, others, weight=1.0: self.learnt.append((seed, list(others)))),
                  mock.patch.object(S.SimGraph, "save"), mock.patch.object(S, "TIDAL_ENABLED", True),
                  mock.patch.object(S, "TIDAL", types.SimpleNamespace(status=lambda: (_ for _ in ()).throw(AssertionError("Tidal asked")))),
                  mock.patch.object(S, "TIDAL_CATALOG", None)):
            p.start()
            self.addCleanup(p.stop)
        return q, uris

    def added(self):
        return [c[1] for c in self.pi.mpd.log if c[0] == "add" and "/pi/qobuz/" in c[1]]

    def test_a_qobuz_radio_turns_the_endless_play_on(self):
        self.fake.answers.update({"track/get": Q.raw_track(99), "dynamic/suggest": {"tracks": {"items": [Q.raw_track(i) for i in range(11, 17)]}}})
        self.pi.prefetch_qobuz = lambda *a, **k: None
        on = []
        self.pi.set_endless = on.append
        self.pi.play_qobuz("track_radio", "99", None)
        self.assertEqual(on, [True])
        self.assertEqual(len([c for c in self.pi.mpd.log if c[0] == "add"]), 7)
        on.clear()
        self.pi.play_qobuz("album", "abc123", None)
        self.assertEqual(on, [])                                                       # an album does not

    def test_endless_adds_qobuz_tracks_when_the_queue_is_qobuz(self):
        suggest = ([Q.raw_track(1001), Q.raw_track(40, streamable=False, previewable=False), Q.raw_track(41, streamable=False, previewable=True),
                    Q.raw_track(42, title="Opening", artist="The Quiet Meridian")] + [Q.raw_track(i) for i in range(11, 31)])
        q, uris = self.endless_setup(suggest=suggest)
        self.pi.radio_extend()
        added = self.added()
        self.assertEqual(len(added), 10)                                              # RADIO_ADD, "mix" with no library picks
        ids = [self.pi.qobuz_of(u)[0].tracks[self.pi.qobuz_of(u)[1]]["id"] for u in added]
        self.assertEqual(ids, list(range(11, 21)))                                     # queued 1001, the unavailable, the extract and a song of the queue left out
        self.assertTrue(self.learnt and self.learnt[0][0] == "The Quiet Meridian")     # the answer teaches the similarity graph
        self.assertTrue({"11", "20"} <= set(map(str, self.pi.qobuz_recent)))
        # asked again right away (the next end of queue): the 10 added are not proposed again
        self.pi.mpd.log.clear()
        self.clk.t += 120
        self.catalog.clear()
        song = self.pi.mpd.playlist
        self.pi.fresh = lambda age=0.8: ({"state": "play", "song": str(len(song) - 1), "playlistlength": str(len(song))}, {"file": song[-1]}, True)
        self.pi.radio_extend()
        ids2 = [self.pi.qobuz_of(u)[0].tracks[self.pi.qobuz_of(u)[1]]["id"] for u in self.added()]
        self.assertEqual(ids2, list(range(21, 31)))

    def test_endless_mixes_library_tracks_by_the_setting_and_never_calls_tidal(self):
        self.endless_setup(local=["lib/a.flac", "lib/b.flac", "lib/c.flac", "lib/d.flac", "lib/e.flac", "lib/f.flac"])
        self.pi.radio_extend()
        self.assertEqual(len(self.added()), 5)                                         # "mix": half library, half Qobuz
        self.assertEqual(len([c for c in self.pi.mpd.log if c == ("add", "lib/a.flac")]), 1)
        self.pi.mpd.log.clear()
        self.pi.radio_mix = "library"
        self.clk.t += 120
        self.catalog.clear()
        self.pi.fresh = lambda age=0.8: ({"state": "play", "song": str(len(self.pi.mpd.playlist) - 1), "playlistlength": str(len(self.pi.mpd.playlist))},
                                         {"file": self.pi.mpd.playlist[-1], "Artist": "X"}, True)
        self.pi.radio_extend()
        self.assertEqual(self.added(), [])                                             # library only: Qobuz taught the graph, added nothing
        self.assertEqual([c[1] for c in self.pi.mpd.log if c[0] == "add"], ["lib/%s.flac" % x for x in "abcdef"])
        self.assertTrue(any(b[0] == "dynamic/suggest" for b in self.fake.bodies))

    def test_endless_stays_on_qobuz_after_a_round_of_library_tracks(self):
        q, uris = self.endless_setup()
        self.pi.mpd.playlist.append("lib/last.flac")                                   # the round before ended with a library track
        self.pi.fresh = lambda age=0.8: ({"state": "play", "song": "2", "playlistlength": "3"}, {"file": "lib/last.flac", "Artist": "Lib Artist"}, True)
        self.pi.radio_extend()
        self.assertEqual(len(self.added()), 10)                                        # the seed is the last Qobuz track of the queue

    def test_endless_does_nothing_unless_the_queue_is_at_its_end_or_qobuz_is_off(self):
        q, uris = self.endless_setup(state_song=0)
        self.pi.radio_extend()
        self.assertEqual(self.added(), [])                                             # a track still queued after this one
        self.pi.fresh = lambda age=0.8: ({"state": "play", "song": "1", "playlistlength": "2"}, {"file": uris[1]}, True)
        self.session.clear()
        with mock.patch.object(S, "TIDAL_ENABLED", False):
            self.pi.radio_extend()
        self.assertEqual(self.added(), [])                                             # not connected: no request, no addition
        self.assertFalse([b for b in self.fake.bodies if b[0] == "dynamic/suggest"])

    def test_item_reports_a_qobuz_track(self):
        q, start = self.pi.qobuz_queue("album", "abc123", None)
        uris = self.pi.qobuz_uris(q)
        self.player.ensure(q, 0, strict=True)
        it = self.pi.item({"file": uris[0], "Id": "5"})
        self.assertEqual((it["source"], it["ids"]["track"], it["cover"]), ("qobuz", 1001, "/api/qobuz/cover/abcdef1234567?s=320"))
        self.assertEqual(it["state"], "cached")


if __name__ == "__main__":
    unittest.main()
