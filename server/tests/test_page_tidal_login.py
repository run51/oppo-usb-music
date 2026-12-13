"""The Tidal login card of the settings page, in a headless browser against a fake server: one numbered guide, the paste field
takes the focus when the tab is back, a pasted Tidal address with code= is sent by itself, an expired code is explained with a
"Start again" button. Set TIDAL_SHOTS=<folder> for screenshots (fr, 1440 and 412 wide). No network.
Run: python3 test_page_tidal_login.py   (from server/tests; CHROME_LIBS as for the other page tests)"""
import http.server
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest
import urllib.parse

import test_page_remote as T
import test_page_settings as P

ST = {"posts": [], "finish": [], "connected": False, "expire": False}


class H(P.H):
    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/api/tidal/status":
            return self._json(200, {"enabled": True, "connected": ST["connected"], "country": "FR", "cache": {"writable": True, "used_bytes": 1, "cap_bytes": 2}})
        return super().do_GET()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/tidal/login/start":
            ST["posts"].append(body)
            return self._json(200, {"url": "https://login.tidal.com/authorize?redirect_uri=" + urllib.parse.quote("https://tidal.com/android/login/auth", safe="")})
        if self.path == "/api/tidal/login/finish":
            ST["finish"].append(body)
            if ST["expire"]:
                return self._json(400, {"error": "tidal_code_expired"})
            ST["connected"] = True
            return self._json(200, {"enabled": True, "connected": True, "country": "FR", "cache": {"writable": True, "used_bytes": 1, "cap_bytes": 2}})
        return self._json(404, {"error": "not_found"})


def reset(expire=False):
    ST.update(posts=[], finish=[], connected=False, expire=expire)


ADDR = "https://tidal.com/android/login/auth?code=abcdefgh1234"
CLICK = r"""
      await wait(600);
      location.hash = '#/settings/services'; await wait(900);
      q('#s-td-login').click(); await wait(500);
      out.steps = qa('#s-td-login ~ .login-box li, .login-box li').length; out.link = (q('#s-td-link') || {}).href || null;
      out.noAuto = !q('#s-td-waiting') && !q('#s-td-retry-tidal');
      out.fits = document.documentElement.scrollWidth <= window.innerWidth;
      %MORE%
"""
BODIES = {
    "guide": CLICK.replace("%MORE%", "window.dispatchEvent(new Event('focus')); await wait(100); out.focused = document.activeElement && document.activeElement.id; out.guide = qa('.login-box li').map(function (n) { return n.textContent; }); out.expiry = text('.login-box .help');"),
    "auto": CLICK.replace("%MORE%", "var i = q('#s-td-url'); i.value = '" + ADDR + "'; i.dispatchEvent(new Event('input', { bubbles: true })); await wait(1200); out.connected = vis('#s-td-logout');"),
    "typed": CLICK.replace("%MORE%", "var i = q('#s-td-url'); i.value = 'https://example.com/?code=abcdefgh1234'; i.dispatchEvent(new Event('input', { bubbles: true })); await wait(600); out.sentOther = true;"),
    "expired": CLICK.replace("%MORE%", "var i = q('#s-td-url'); i.value = '" + ADDR + "'; i.dispatchEvent(new Event('input', { bubbles: true })); await wait(1000); out.err = text('#s-td-login-result'); out.again = vis('#s-td-again'); q('#s-td-again').click(); await wait(800); out.restarted = true;"),
    "shot": CLICK.replace("%MORE%", "var sec = q('#s-tidal'), acc = q('#s-td-account').previousElementSibling; Array.prototype.slice.call(sec.children).forEach(function (c) { if (c !== acc && c !== q('#s-td-account')) c.style.display = 'none'; }); var sc = q('.set-sec[data-sec=\\'services\\']'); Array.prototype.slice.call(sc ? sc.children : []).forEach(function (c) { if (!c.contains(sec)) c.style.display = 'none'; }); window.scrollTo(0, 0); document.body.insertAdjacentHTML('beforeend', '<style>#__result{display:none}</style>');"),
}


def run(httpd, body, width=412, lang="en", shot=None, height=900):
    T.STATE["checks"] = P.COMMON.replace("%BODY%", body)
    T.STATE["query"] = "?home"
    profile = tempfile.mkdtemp(prefix="oum-chrome-")
    args = [T.CHROME, "--no-sandbox", "--disable-gpu", "--headless", "--user-data-dir=" + profile, "--lang=" + lang, "--accept-lang=" + lang,
            "--user-agent=" + P.WEB_UA, "--window-size=%d,%d" % (width, height), "--virtual-time-budget=90000"]
    args += ["--screenshot=" + shot] if shot else ["--dump-dom"]
    r = subprocess.run(args + ["http://127.0.0.1:%d/?home" % httpd.server_address[1]], capture_output=True, text=True, timeout=180,
                       env=dict(os.environ, **({"LD_LIBRARY_PATH": os.environ["CHROME_LIBS"]} if os.environ.get("CHROME_LIBS") else {})))
    if shot:
        return None
    import html
    m = re.search(r'<pre id="__result">(.*?)</pre>', r.stdout, re.S)
    if not m:
        raise AssertionError("the page did not finish: " + r.stdout[-600:] + r.stderr[-300:])
    out = json.loads(html.unescape(m.group(1)))
    if out.get("error"):
        raise AssertionError(out["error"])
    return out


@unittest.skipUnless(T.CHROME and os.path.exists(T.CHROME), "no headless Chromium")
class TidalLoginCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        P.reset()

    def test_one_guide_and_field_focus_on_return(self):
        reset()
        o = run(self.httpd, BODIES["guide"], lang="fr")
        self.assertEqual(o["steps"], 4)
        self.assertTrue(o["noAuto"] and o["fits"])
        self.assertIn("redirect_uri=https%3A%2F%2Ftidal.com", o["link"])
        self.assertEqual(o["focused"], "s-td-url")
        self.assertIn("Page introuvable", o["guide"][2])
        self.assertIn("environ 5 minutes", o["expiry"])

    def test_a_pasted_tidal_address_is_sent_by_itself(self):
        reset()
        o = run(self.httpd, BODIES["auto"])
        self.assertEqual(ST["finish"], [{"url": ADDR}])
        self.assertTrue(o["connected"])
        reset()
        run(self.httpd, BODIES["typed"])
        self.assertEqual(ST["finish"], [])                      # another site's address is not sent without the button

    def test_expired_code_says_so_and_offers_start_again(self):
        reset(expire=True)
        o = run(self.httpd, BODIES["expired"], lang="fr")
        self.assertIn("expiré", o["err"])
        self.assertTrue(o["again"])
        self.assertEqual(len(ST["posts"]), 2)                   # "Recommencer" started a new login

    def test_screenshots(self):
        folder = os.environ.get("TIDAL_SHOTS")
        if not folder:
            self.skipTest("TIDAL_SHOTS not set")
        os.makedirs(folder, exist_ok=True)
        for width, tag in ((1440, "desktop"), (412, "phone")):
            reset()
            run(self.httpd, BODIES["shot"], width=width, lang="fr", shot=os.path.join(folder, "tidal-paste2-%s-fr.png" % tag), height=1100 if width > 500 else 1000)


if __name__ == "__main__":
    unittest.main()
