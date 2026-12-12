"""The Tidal login card of the settings page, in a headless browser against a fake server: the login link opens, the card
waits and connects by itself when the status says connected (the browser came back to the server's own address), the
paste-the-address step is one click away (and is what the card shows when the server falls back to Tidal's own page).
Set TIDAL_SHOTS=<folder> to also write screenshots (fr, 1440 and 412 wide). No network. Skipped without a headless Chromium.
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

ST = {"kind": "lan", "connect_after": 3, "polls": 0, "posts": [], "connected": False}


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
            if ST["posts"]:
                ST["polls"] += 1
            if ST["polls"] >= ST["connect_after"]:
                ST["connected"] = True
            return self._json(200, {"enabled": True, "connected": ST["connected"], "country": "FR", "cache": {"writable": True, "used_bytes": 1, "cap_bytes": 2}})
        return super().do_GET()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/tidal/login/start":
            ST["posts"].append(body)
            kind = body.get("mode") or ST["kind"]
            red = "http://192.168.2.59:47283/api/tidal/oauth-callback" if kind == "lan" else "https://tidal.com/android/login/auth"
            return self._json(200, {"url": "https://login.tidal.com/authorize?redirect_uri=" + urllib.parse.quote(red, safe=""), "kind": kind})
        return self._json(404, {"error": "not_found"})


def reset(kind="lan", after=3):
    ST.update(kind=kind, connect_after=after, polls=0, posts=[], connected=False)


CLICK = r"""
      await wait(600);
      location.hash = '#/settings/services'; await wait(900);
      out.hadButton = vis('#s-td-login');
      q('#s-td-login').click(); await wait(500);
      out.waiting = text('#s-td-waiting'); out.pasteHidden = !vis('#s-td-paste-box'); out.link = (q('#s-td-link') || {}).href || null;
      out.steps = qa('#s-td-paste-box li').length; out.toggle = text('#s-td-paste-toggle'); out.retry = text('#s-td-retry-tidal');
      %MORE%
      out.fits = document.documentElement.scrollWidth <= window.innerWidth;
"""
BODIES = {
    "auto": CLICK.replace("%MORE%", "await wait(9000); out.connected = vis('#s-td-logout'); out.stillWaiting = vis('#s-td-waiting'); out.toast = text('.toast');"),
    "toggle": CLICK.replace("%MORE%", "q('#s-td-paste-toggle').click(); await wait(300); out.pasteShown = vis('#s-td-paste-box'); out.focus = document.activeElement && document.activeElement.id;"),
    "retry": CLICK.replace("%MORE%", "q('#s-td-retry-tidal').click(); await wait(600); out.after = { waiting: vis('#s-td-waiting'), paste: vis('#s-td-paste-box'), steps: qa('#s-td-paste-box li').length, label: text('#s-td-paste-box label') };"),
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

    def test_waits_and_connects_by_itself(self):
        reset("lan", 3)
        o = run(self.httpd, BODIES["auto"], lang="fr")
        self.assertTrue(o["hadButton"])
        self.assertIn("En attente de Tidal", o["waiting"])
        self.assertTrue(o["pasteHidden"])
        self.assertEqual(ST["posts"][0]["origin"].startswith("http://127.0.0.1:"), True)
        self.assertIn("oauth-callback", urllib.parse.unquote(o["link"]))
        self.assertTrue(o["connected"] and not o["stillWaiting"])
        self.assertIn("Ça n’a pas marché tout seul", o["toggle"])
        self.assertTrue(o["fits"])

    def test_paste_one_click_away_and_retry_with_tidal_own_page(self):
        reset("lan", 999)
        o = run(self.httpd, BODIES["toggle"])
        self.assertTrue(o["pasteShown"])
        self.assertEqual(o["focus"], "s-td-url")
        reset("lan", 999)
        o = run(self.httpd, BODIES["retry"])
        self.assertEqual(ST["posts"][-1].get("mode"), "tidal")
        self.assertEqual(o["after"]["waiting"], False)
        self.assertEqual((o["after"]["paste"], o["after"]["steps"]), (True, 3))

    def test_server_fallback_kind_tidal_shows_the_classic_steps(self):
        reset("tidal", 999)
        o = run(self.httpd, BODIES["shot"], lang="fr")
        self.assertIsNone(o["waiting"])
        self.assertFalse(o["pasteHidden"])
        self.assertEqual(o["steps"], 3)
        self.assertIn("redirect_uri=https%3A%2F%2Ftidal.com", o["link"])

    def test_screenshots(self):
        folder = os.environ.get("TIDAL_SHOTS")
        if not folder:
            self.skipTest("TIDAL_SHOTS not set")
        os.makedirs(folder, exist_ok=True)
        for kind, name in (("lan", "waiting"), ("tidal", "paste")):
            for width, tag in ((1440, "desktop"), (412, "phone")):
                reset(kind, 999)
                run(self.httpd, BODIES["shot"], width=width, lang="fr", shot=os.path.join(folder, "tidal-%s-%s-fr.png" % (name, tag)), height=1100 if width > 500 else 1000)


if __name__ == "__main__":
    unittest.main()
