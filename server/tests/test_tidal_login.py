"""Tidal login that finishes by itself on the server's own address (PKCE redirect_uri), with the paste-the-address fallback.
Fake tidalapi and fake token endpoint: nothing leaves the machine. Run: python3 -I server/tests/test_tidal_login.py"""
import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
import urllib.parse
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402

S = T.S
CODE, TOKEN = "tcode-FAKE-1234abcd", "tidal-access-FAKE-9876"


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._b, self.ok, self.text = status, body, status == 200, json.dumps(body)

    def json(self):
        return self._b

    def raise_for_status(self):
        raise FakeHTTPError(self)


class FakeHTTPError(Exception):
    def __init__(self, response):
        self.response = response


class FakeHttp:
    """The token endpoint: accepts the code only with the redirect_uri it was asked with."""
    def __init__(self):
        self.posts = []
        self.expect_redirect = None

    def post(self, url, data=None, **kw):
        self.posts.append(dict(data or {}))
        d = data or {}
        if d.get("code") == CODE and d.get("redirect_uri") == self.expect_redirect and d.get("code_verifier"):
            return FakeResponse(200, {"access_token": TOKEN, "refresh_token": "refresh-FAKE-1", "token_type": "Bearer", "expires_in": 3600})
        return FakeResponse(400, {"error": "invalid_grant"})


def fake_module(http):
    mod = types.ModuleType("fake_tidalapi")

    class Config:
        pkce_uri_redirect = "https://tidal.com/android/login/auth"
        client_id_pkce, api_oauth2_token, api_pkce_auth = "cid", "https://auth.example/token", "https://login.example/authorize"

        def __init__(self, quality=None):
            self.client_unique_key, self.code_verifier, self.code_challenge = "key1", "verifier1", "challenge1"

    class Session:
        def __init__(self, config):
            self.config, self.request_session = config, http
            self.user, self.country_code = types.SimpleNamespace(id=7), "FR"

        def pkce_login_url(self):
            return self.config.api_pkce_auth + "?" + urllib.parse.urlencode({"redirect_uri": self.config.pkce_uri_redirect, "client_id": "cid"})

        def pkce_get_auth_token(self, url):
            code = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["code"][0]
            r = self.request_session.post(self.config.api_oauth2_token, {"code": code, "client_id": "cid", "grant_type": "authorization_code",
                                          "redirect_uri": self.config.pkce_uri_redirect, "code_verifier": self.config.code_verifier})
            if not r.ok:
                r.raise_for_status()
            return r.json()

        def process_auth_token(self, token, is_pkce_token=False):
            pass

        def client_enable_hires(self):
            pass

    mod.Config, mod.Session = Config, Session
    mod.Quality = types.SimpleNamespace(hi_res_lossless=types.SimpleNamespace(value="HI_RES_LOSSLESS"), high_lossless=types.SimpleNamespace(value="LOSSLESS"))
    return mod


class Out:
    def __init__(self):
        self.sent = []
        self.send_json = lambda obj, code=200, **k: self.sent.append((obj, code))
        self.headers = {"Host": "192.168.2.59:47283"}


class TidalLogin(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.http = FakeHttp()
        self.acct = S.TidalAccount(self.dir)
        self.acct.module, self.acct.requests, self.acct.http = fake_module(self.http), types.SimpleNamespace(HTTPError=FakeHTTPError), self.http
        for p in (mock.patch.object(S, "TIDAL", self.acct), mock.patch.object(S, "TIDAL_ENABLED", True)):
            p.start()
            self.addCleanup(p.stop)

    def post(self, path, body=None):
        out = Out()
        S.Handler.tidal_post(out, urllib.parse.urlparse(path), body or {})
        return out.sent[-1]

    def callback(self, query, lang="fr"):
        class H:
            OAUTH_PAGE, TIDAL_OAUTH_TEXTS = S.Handler.OAUTH_PAGE, S.Handler.TIDAL_OAUTH_TEXTS
            headers = {"Accept-Language": lang}
            def __init__(h):
                h.out, h.status, h.hdrs = io.BytesIO(), None, {}
                h.wfile = h.out
            def send_response(h, c): h.status = c
            def send_header(h, k, v): h.hdrs[k] = v
            def end_headers(h): pass
        h = H()
        S.Handler.tidal_oauth_callback(h, urllib.parse.urlparse("/api/tidal/oauth-callback?" + query))
        return h.status, h.hdrs, h.out.getvalue().decode()

    LAN = "http://192.168.2.59:47283/api/tidal/oauth-callback"

    def test_automatic_callback_uses_the_same_redirect_for_the_token_and_never_echoes_the_code(self):
        self.assertIn("Connexion non démarrée", self.callback("code=" + CODE)[2])          # nothing pending
        self.assertEqual(self.http.posts, [])
        out, code = self.post("/api/tidal/login/start", {"origin": "http://192.168.2.59:47283"})
        self.assertEqual((code, out["kind"]), (200, "lan"))
        self.assertIn("redirect_uri=" + urllib.parse.quote(self.LAN, safe=""), out["url"])
        self.http.expect_redirect = self.LAN
        status, hdrs, page = self.callback("code=wrong")                                       # refused: single use is spent
        self.assertIn("Connexion non terminée", page)
        self.assertIn("Connexion non démarrée", self.callback("code=" + CODE)[2])
        self.post("/api/tidal/login/start", {"origin": "http://192.168.2.59:47283"})
        status, hdrs, page = self.callback("code=" + CODE)
        self.assertEqual(status, 200)
        self.assertIn("Tidal est connecté", page)
        self.assertNotIn("Qobuz", page)
        self.assertEqual((hdrs["Referrer-Policy"], hdrs["Cache-Control"]), ("no-referrer", "no-store"))
        for secret in (CODE, TOKEN, "refresh-FAKE-1"):
            self.assertNotIn(secret, page)
        self.assertEqual(self.http.posts[-1]["redirect_uri"], self.LAN)                       # (b) same redirect_uri in the exchange
        self.assertEqual(self.acct.preferred(), "lan")
        self.assertFalse(os.path.exists(self.acct.pkce_file))
        self.assertTrue(self.acct.tokens["is_pkce"])

    def test_pasted_address_with_either_redirect(self):
        self.post("/api/tidal/login/start", {"origin": "http://nas.local:8098"})
        self.http.expect_redirect = "http://nas.local:8098/api/tidal/oauth-callback"
        st, code = self.post("/api/tidal/login/finish", {"url": "http://nas.local:8098/api/tidal/oauth-callback?code=" + CODE})
        self.assertEqual((code, st["connected"]), (200, True))
        self.acct.logout()
        out, _ = self.post("/api/tidal/login/start", {"origin": "http://nas.local:8098", "mode": "tidal"})
        self.assertEqual(out["kind"], "tidal")
        self.assertIn("redirect_uri=" + urllib.parse.quote(S.TidalAccount.TIDAL_REDIRECT, safe=""), out["url"])
        self.http.expect_redirect = S.TidalAccount.TIDAL_REDIRECT
        st, code = self.post("/api/tidal/login/finish", {"url": "https://tidal.com/android/login/auth?code=" + CODE + "&state=x"})
        self.assertEqual(code, 200)
        self.assertEqual(self.acct.preferred(), "tidal")                                      # remembered, kept by the logout
        self.acct.logout()
        self.assertEqual(self.post("/api/tidal/login/start", {"origin": "http://nas.local:8098"})[0]["kind"], "tidal")
        self.assertEqual(self.post("/api/tidal/login/start", {"origin": "http://nas.local:8098", "mode": "lan"})[0]["kind"], "lan")

    def test_only_lan_http_origins_are_used(self):
        for origin in ("https://192.168.2.59:47283", "http://example.com", "http://8.8.8.8:80", "http://192.168.2.59:47283/x?y=1"):
            out, _ = self.post("/api/tidal/login/start", {"origin": origin})
            self.assertEqual(out["kind"], "tidal", origin)
        self.assertEqual(self.post("/api/tidal/login/start", {"origin": "http://100.64.1.2:8098"})[0]["kind"], "lan")

    def test_pending_expires_and_bad_input(self):
        self.post("/api/tidal/login/start", {"origin": "http://192.168.2.59:47283"})
        real = time.time()
        with mock.patch.object(S.time, "time", lambda: real + 601):
            self.assertIn("Connexion non démarrée", self.callback("code=" + CODE)[2])
        self.assertEqual(self.http.posts, [])
        self.assertEqual(self.post("/api/tidal/login/finish", {"url": "nothing here"})[0]["error"], "tidal_bad_url")
        os.remove(self.acct.pkce_file)
        self.assertEqual(self.post("/api/tidal/login/finish", {"url": "?code=" + CODE})[0]["error"], "tidal_login_not_started")

    def test_no_code_in_logs_and_never_on_the_remote_listener(self):
        import inspect
        logs = []
        with mock.patch.object(S, "log", lambda *a, **k: logs.append(" ".join(str(x) for x in a))):
            self.post("/api/tidal/login/start", {"origin": "http://192.168.2.59:47283"})
            self.http.expect_redirect = self.LAN
            self.callback("code=" + CODE)
            self.post("/api/tidal/login/start", {"origin": "http://192.168.2.59:47283"})
            self.callback("code=nope-1234")
        self.assertTrue(logs)
        for line in logs:
            for secret in (CODE, TOKEN, "nope-1234"):
                self.assertNotIn(secret, line)
        self.assertNotIn("oauth-callback", inspect.getsource(S.RemoteHandler))
        self.assertFalse([k for k in S.RemoteHandler.ROUTES if "oauth" in k[1].lower()])


if __name__ == "__main__":
    unittest.main()
