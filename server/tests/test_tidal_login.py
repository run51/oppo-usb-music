"""Tidal login (PKCE, address pasted back): redirect_uri, expiry and no code in the logs.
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
        self.headers = {"Host": "192.168.1.50:47283"}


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

    def test_paste_flow_uses_the_registered_redirect_and_reports_expiry(self):
        out, _ = self.post("/api/tidal/login/start")
        self.assertIn("redirect_uri=" + urllib.parse.quote("https://tidal.com/android/login/auth", safe=""), out["url"])
        self.assertEqual(self.post("/api/tidal/login/finish", {"url": "nothing"})[0]["error"], "tidal_bad_url")
        self.http.expect_redirect = "https://tidal.com/android/login/auth"
        self.assertEqual(self.post("/api/tidal/login/finish", {"url": "https://tidal.com/android/login/auth?code=old-FAKE-1234"})[0]["error"], "tidal_code_expired")
        st, code = self.post("/api/tidal/login/finish", {"url": "https://tidal.com/android/login/auth?code=" + CODE})
        self.assertEqual((code, st["connected"]), (200, True))
        self.assertEqual(self.http.posts[-1]["redirect_uri"], "https://tidal.com/android/login/auth")

    def test_no_callback_route_and_no_code_in_logs(self):
        import inspect
        self.assertFalse(hasattr(S.Handler, "tidal_oauth_callback"))
        self.assertNotIn("oauth-callback", inspect.getsource(S.Handler.tidal_get))
        logs = []
        with mock.patch.object(S, "log", lambda *a, **k: logs.append(" ".join(str(x) for x in a))):
            self.post("/api/tidal/login/start")
            self.http.expect_redirect = "https://tidal.com/android/login/auth"
            self.post("/api/tidal/login/finish", {"url": "https://tidal.com/android/login/auth?code=" + CODE})
        self.assertTrue(logs)
        for line in logs:
            for secret in (CODE, TOKEN, "refresh-FAKE-1"):
                self.assertNotIn(secret, line)


if __name__ == "__main__":
    unittest.main()
