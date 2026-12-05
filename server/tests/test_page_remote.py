"""Remote mode page: the heart on an album (sent through the app's bridge, optimistic, the choices the app has not delivered
laid over the server's list), the Folders and Playlists sections, in a headless browser with a stub of the app's bridge.
Skipped without a headless Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 -I server/tests/test_page_remote.py"""
import glob
import html as htmllib
import http.server
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(os.path.dirname(HERE), "index.html")
CHROME = os.environ.get("CHROME_FOR_TESTS") or next(iter(sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/headless_shell")))), None)

A1, A2, A3 = "aaaaaaaaaaa1", "aaaaaaaaaaa2", "aaaaaaaaaaa3"


def album(i, artist, title):
    return {"id": i, "artist": artist, "artistId": None, "title": title, "year": 2020, "tags": [], "format": "FLAC", "channels": 2, "layouts": ["2.0"],
            "added": 1, "genre": "", "hires": False, "dr": None, "composers": [], "cover": False, "inFolder": False, "count": 1, "n": 3}


LIBRARY = {"artists": [], "composers": [], "scannedAt": 1, "scanning": False, "queueStreams": True, "remote": True, "configured": False,
           "albums": [album(A1, "Miles", "Kind of Blue"), album(A2, "Miles", "Sketches"), album(A3, "Zed", "Loose")]}
FOLDERS = {"folders": [{"dir": "", "album": A3}, {"dir": "Jazz/Miles/Kind of Blue", "album": A1}, {"dir": "Jazz/Miles/Sketches", "album": A2}]}

STUB = r"""
<script>
(function () {
  window.__fav = []; window.__pending = %PENDING%;
  window.OppoMusic = {
    mode: function () { return 'remote'; }, version: function () { return '1.0'; },
    remoteState: function () { return JSON.stringify({ paired: true, server: 'test:8099' }); },
    remoteHello: function () {}, diagInfo: function () { return JSON.stringify({ mode: 'remote' }); },
    localState: function () { return JSON.stringify({ state: 'idle' }); }, localControl: function () {}, playLocal: function () {},
    %FAVAPI%
  };
})();
</script>
"""
FAV_API = """favorite: function (a, on) { window.__fav.push([a, on]); return true; },
    favoritePending: function () { return JSON.stringify(window.__pending); },"""

CHECKS = r"""
<script>
window.addEventListener('load', function () {
  var out = {}, q = function (s) { return document.querySelector(s); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  function click(s) { var n = q(s); if (n) n.click(); return !!n; }
  (async function () {
    try {
      await wait(500);
      // heart on the album page
      location.hash = '#/album/aaaaaaaaaaa2'; await wait(500);
      out.favHidden = !!q('[data-fav-album]') && getComputedStyle(q('[data-fav-album]')).display === 'none';
      out.favPresent = !!q('[data-fav-album]');
      out.favBefore = q('[data-fav-album]') && q('[data-fav-album]').getAttribute('aria-pressed');
      click('[data-fav-album]'); await wait(200);
      out.favAfter = q('[data-fav-album]') && q('[data-fav-album]').getAttribute('aria-pressed');
      out.sent = window.__fav.slice();
      out.toast = text('#toast');
      // library: folders
      location.hash = '#/library'; await wait(400);
      out.tabs = Array.prototype.map.call(document.querySelectorAll('[role=tab]'), function (b) { return b.firstChild.textContent; });
      var tabs = document.querySelectorAll('[role=tab]');
      tabs[tabs.length - 2].click(); await wait(500);
      out.rootFolders = Array.prototype.map.call(document.querySelectorAll('[data-folder-open]'), function (b) { return b.getAttribute('data-folder-open'); });
      out.rootAlbums = Array.prototype.map.call(document.querySelectorAll('.acard .t'), function (n) { return n.textContent; });
      click('[data-folder-open="Jazz"]'); await wait(200);
      click('[data-folder-open="Jazz/Miles"]'); await wait(200);
      out.leafFolders = Array.prototype.map.call(document.querySelectorAll('[data-folder-open]'), function (b) { return b.getAttribute('data-folder-open'); });
      click('[data-folder-open="Jazz/Miles/Sketches"]'); await wait(200);
      out.leafAlbums = Array.prototype.map.call(document.querySelectorAll('.acard .t'), function (n) { return n.textContent; });
      out.crumbs = Array.prototype.map.call(document.querySelectorAll('[data-folder]'), function (b) { return b.textContent; });
      click('[data-folder=""]'); await wait(200);
      out.backToRoot = Array.prototype.map.call(document.querySelectorAll('[data-folder-open]'), function (b) { return b.getAttribute('data-folder-open'); });
      // playlists
      tabs = document.querySelectorAll('[role=tab]');
      tabs[tabs.length - 1].click(); await wait(400);
      out.playlists = text('main');
      out.playlistsEmpty = !!q('[data-playlists-empty]');
    } catch (e) { out.error = String(e && e.stack || e); }
    var pre = document.createElement('pre'); pre.id = '__result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
  })();
});
</script>
"""

STATE = {"favs": [A1], "pending": {}, "bridge": True}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        ctype = "application/json"
        if path in ("/", "/index.html"):
            with open(INDEX, encoding="utf-8") as f:
                page = f.read()
            stub = STUB.replace("%PENDING%", json.dumps(STATE["pending"])).replace("%FAVAPI%", FAV_API if STATE["bridge"] else "")
            page = page.replace("<head>", "<head>" + stub, 1).replace("</body>", CHECKS + "</body>", 1)
            body, ctype = page.encode("utf-8"), "text/html; charset=utf-8"
        elif path == "/api/library":
            body = json.dumps(LIBRARY).encode()
        elif path == "/api/folders":
            body = json.dumps(FOLDERS).encode()
        elif path == "/api/playlists":
            body = json.dumps({"playlists": [], "soon": ["listen_later"]}).encode()
        elif path == "/api/favorites":
            body = json.dumps(STATE["favs"]).encode()
        elif path == "/api/history":
            body = b"[]"
        else:
            body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_page(httpd, lang):
    profile = tempfile.mkdtemp(prefix="oum-chrome-")
    r = subprocess.run([CHROME, "--no-sandbox", "--disable-gpu", "--headless", "--user-data-dir=" + profile, "--lang=" + lang, "--accept-lang=" + lang,
                        "--user-agent=Mozilla/5.0 (Linux; Android 14) OppoMusicAndroid/1.0.9-test", "--window-size=420,900",
                        "--virtual-time-budget=15000", "--dump-dom", "http://127.0.0.1:%d/" % httpd.server_address[1]],
                       capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, **({"LD_LIBRARY_PATH": os.environ["CHROME_LIBS"]} if os.environ.get("CHROME_LIBS") else {})))
    m = re.search(r'<pre id="__result">(.*?)</pre>', r.stdout, re.S)
    if not m:
        raise AssertionError("the page did not finish: " + r.stdout[-600:] + r.stderr[-300:])
    return json.loads(htmllib.unescape(m.group(1)))


@unittest.skipUnless(CHROME and os.path.exists(CHROME), "no headless Chromium")
class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        STATE.update(favs=[A1, A2], pending={A2: False}, bridge=True)
        cls.en = run_page(cls.httpd, "en")
        cls.fr = run_page(cls.httpd, "fr")
        STATE.update(pending={}, bridge=False)
        cls.old_app = run_page(cls.httpd, "en")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_no_script_error(self):
        for r in (self.en, self.fr, self.old_app):
            self.assertNotIn("error", r)

    def test_heart_is_back_optimistic_and_sent_through_the_bridge(self):
        r = self.en
        self.assertTrue(r["favPresent"])
        self.assertFalse(r["favHidden"])
        self.assertEqual(r["favBefore"], "false")                     # the app's pending "off" is laid over the server's list
        self.assertEqual(r["favAfter"], "true")                       # optimistic: no wait for the server
        self.assertEqual(r["sent"], [[A2, True]])
        self.assertEqual(r["toast"], "Add to favourites")
        self.assertEqual(self.fr["toast"], "Ajouter aux favoris")

    def test_pending_choices_win_over_the_server_list(self):
        # A2 is a favourite on the server, but the app holds an undelivered "off" for it
        self.assertEqual(self.en["favBefore"], "false")

    def test_an_older_app_gets_no_heart(self):
        self.assertTrue(self.old_app["favPresent"])
        self.assertTrue(self.old_app["favHidden"])                    # (the button is in the page but not shown)
        self.assertEqual(self.old_app["sent"], [])

    def test_folders_section(self):
        r = self.en
        self.assertEqual(r["tabs"][-2:], ["Folders", "Playlists"])
        self.assertEqual(self.fr["tabs"][-2:], ["Dossiers", "Listes de lecture"])
        self.assertEqual(r["rootFolders"], ["Jazz"])
        self.assertEqual(r["rootAlbums"], ["Loose"])                  # an album at the root of the music folder
        self.assertEqual(r["leafFolders"], ["Jazz/Miles/Kind of Blue", "Jazz/Miles/Sketches"])
        self.assertEqual(r["leafAlbums"], ["Sketches"])
        self.assertEqual(r["crumbs"], ["Library", "Jazz", "Miles", "Sketches"])
        self.assertEqual(r["backToRoot"], ["Jazz"])

    def test_playlists_section_is_a_placeholder(self):
        self.assertTrue(self.en["playlistsEmpty"])
        self.assertIn("No playlists yet.", self.en["playlists"])
        self.assertIn("Listen Later is coming later.", self.en["playlists"])
        self.assertIn("Aucune liste de lecture", self.fr["playlists"])
        self.assertIn("Écouter plus tard arrivera plus tard.", self.fr["playlists"])


if __name__ == "__main__":
    unittest.main()
