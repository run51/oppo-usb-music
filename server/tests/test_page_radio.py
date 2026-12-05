"""Remote mode page, radio: the Radio tab (stations played by the phone), "Radio from this album / artist / track" through the app's
bridge, and nothing of it for a server that does not say it has radio. Headless Chromium with a stub of the app's bridge.
Skipped without Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 -I server/tests/test_page_radio.py"""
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

A1, AR = "aaaaaaaaaaa1", "bbbbbbbbbbb1"
ALBUM = {"id": A1, "artist": "Miles", "artistId": AR, "title": "Kind of Blue", "year": 1959, "tags": [], "format": "FLAC", "channels": 2, "layouts": ["2.0"],
         "added": 1, "genre": "", "hires": False, "dr": None, "composers": [], "cover": False, "inFolder": False, "count": 1, "n": 2}
ARTIST = {"id": AR, "name": "Miles", "albums": [A1], "composed": [], "composer": False}
DETAIL = dict(ALBUM, discs=[], tracks=[
    {"n": 1, "title": "So What", "duration": 100, "key": "f:1", "remotePlayable": True, "remoteMode": "orig", "source": {"format": "FLAC", "rate": 44100, "bits": 16, "channels": 2}},
    {"n": 2, "title": "Blue", "duration": 90, "key": "f:2", "remotePlayable": True, "remoteMode": "orig", "source": None}])
STATIONS = {"favorites": [{"id": "s1", "name": "Jazz FM", "url": "https://stream.example/jazz.mp3", "quality": "standard", "label": "MP3 128", "country": "France", "countrycode": "FR",
                           "tags": ["jazz"], "logo": "/r/v1/radio/logo/s1"}],
            "lossless": [{"id": "s2", "name": "Lossless One", "url": "http://192.0.2.9/l.flac", "quality": "lossless", "label": "FLAC", "country": "", "countrycode": "", "tags": [], "logo": None}]}

STUB = r"""
<script>
(function () {
  window.__played = []; window.__ctl = []; window.__ls = %LS%;
  window.OppoMusic = {
    mode: function () { return 'remote'; }, version: function () { return '1.0'; },
    remoteState: function () { return JSON.stringify({ paired: true, server: 'test:8099' }); },
    remoteHello: function () {}, diagInfo: function () { return JSON.stringify({ mode: 'remote' }); },
    localState: function () { return JSON.stringify(window.__ls); }, localControl: function (c, a) { window.__ctl.push(c); },
    playLocal: function (j) { window.__played.push(JSON.parse(j)); }
  };
})();
</script>
"""

CHECKS = r"""
<script>
window.addEventListener('load', function () {
  var out = {}, q = function (s) { return document.querySelector(s); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  (async function () {
    try {
      await wait(500);
      out.tab = !!q('.tab[data-nav=radio]');
      location.hash = '#/radio'; await wait(700);
      out.cards = Array.prototype.map.call(document.querySelectorAll('.rcard .t'), function (n) { return n.textContent; });
      out.sections = Array.prototype.map.call(document.querySelectorAll('.sec-h h2'), function (n) { return n.textContent; });
      if (q('.rcard')) q('.rcard').click();
      await wait(200);
      out.stationPlayed = window.__played.slice();
      location.hash = '#/album/' + '%A1%'; await wait(700);
      var rb = Array.prototype.filter.call(document.querySelectorAll('.actions .round'), function (b) { return b.getAttribute('aria-label') === (document.documentElement.lang === 'fr' ? 'Radio à partir de cet album' : 'Radio from this album'); })[0];
      out.albumBtn = !!rb;
      window.__played = [];
      if (rb) rb.click();
      await wait(400);
      out.albumPlayed = window.__played.slice();
      location.hash = '#/artist/' + '%AR%'; await wait(700);
      var ab = Array.prototype.filter.call(document.querySelectorAll('.actions .btn'), function (b) { return /Radio/.test(b.textContent); })[0];
      out.artistBtn = !!ab;
      window.__played = [];
      if (ab) ab.click();
      await wait(300);
      out.artistPlayed = window.__played.slice();
      // now playing: a library track offers the radio, a station does not
      window.__ls = %TRACKLS%; location.hash = '#/now'; await wait(900);
      var nb = Array.prototype.filter.call(document.querySelectorAll('.np .btn'), function (b) { return /Radio/.test(b.textContent); })[0];
      out.nowBtnHidden = nb ? nb.hidden : null;
      if (nb && !nb.hidden) nb.click();
      out.ctl = window.__ctl.slice();
      window.__ls = %STATIONLS%; await wait(100);
      location.hash = '#/home'; await wait(300); location.hash = '#/now'; await wait(900);
      nb = Array.prototype.filter.call(document.querySelectorAll('.np .btn'), function (b) { return /Radio/.test(b.textContent); })[0];
      out.stationNowBtnHidden = nb ? nb.hidden : null;
      out.stationNowTitle = text('.np-title');
      out.stationNote = text('.rp-note');
    } catch (e) { out.error = String(e && e.stack || e); }
    var pre = document.createElement('pre'); pre.id = '__result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
  })();
});
</script>
"""

TRACK_LS = {"state": "playing", "item": {"album": A1, "key": "f:1", "title": "So What", "artist": "Miles", "albumTitle": "Kind of Blue", "cover": "", "mode": "orig", "duration": 100},
            "position": 3, "duration": 100, "buffering": False, "error": None, "radio": False, "signal": {"format": "FLAC"}}
STATION_LS = {"state": "playing", "item": {"album": "", "key": "", "url": "https://stream.example/jazz.mp3", "title": "Jazz FM", "artist": "MP3 128 · France", "albumTitle": "", "cover": "/r/v1/radio/logo/s1", "mode": "radio", "duration": 0},
              "position": 3, "duration": 0, "buffering": False, "error": None, "radio": False, "signal": {"format": ""}}
STATE = {"radio": True, "hits": []}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        STATE["hits"].append(self.path)
        ctype = "application/json"
        if path in ("/", "/index.html"):
            with open(INDEX, encoding="utf-8") as f:
                page = f.read()
            checks = CHECKS.replace("%A1%", A1).replace("%AR%", AR).replace("%TRACKLS%", json.dumps(TRACK_LS)).replace("%STATIONLS%", json.dumps(STATION_LS))
            page = page.replace("<head>", "<head>" + STUB.replace("%LS%", json.dumps({"state": "idle"})), 1).replace("</body>", checks + "</body>", 1)
            body, ctype = page.encode("utf-8"), "text/html; charset=utf-8"
        elif path == "/api/library":
            lib = {"artists": [ARTIST], "composers": [], "scannedAt": 1, "scanning": False, "queueStreams": True, "remote": True, "configured": False, "albums": [ALBUM]}
            if STATE["radio"]:
                lib["radio"] = True
            body = json.dumps(lib).encode()
        elif path == "/api/album/" + A1:
            body = json.dumps(DETAIL).encode()
        elif path == "/api/artist/" + AR:
            body = json.dumps(ARTIST).encode()
        elif path == "/r/v1/radio/stations":
            body = json.dumps({"sections": STATIONS, "country": "FR"}).encode()
        elif path in ("/api/favorites", "/api/history"):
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
                        "--virtual-time-budget=20000", "--dump-dom", "http://127.0.0.1:%d/" % httpd.server_address[1]],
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
        STATE.update(radio=True, hits=[])
        cls.en = run_page(cls.httpd, "en")
        cls.hits = list(STATE["hits"])
        STATE.update(radio=False, hits=[])
        cls.old = run_page(cls.httpd, "en")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_no_script_error(self):
        self.assertNotIn("error", self.en)
        self.assertNotIn("error", self.old)

    def test_radio_tab_lists_stations_from_the_remote_port(self):
        self.assertTrue(self.en["tab"])
        self.assertEqual(self.en["cards"], ["Jazz FM", "Lossless One"])
        self.assertIn("Favourites", self.en["sections"])
        self.assertTrue(any(h.startswith("/r/v1/radio/stations?list=home") for h in self.hits))
        self.assertFalse(any(h.startswith("/api/radio") for h in self.hits))              # never the home page's radio API

    def test_tapping_a_station_plays_its_address_on_the_phone(self):
        played = self.en["stationPlayed"]
        self.assertEqual(len(played), 1)
        self.assertEqual(played[0]["items"][0]["url"], "https://stream.example/jazz.mp3")
        self.assertEqual(played[0]["items"][0]["cover"], "/r/v1/radio/logo/s1")
        self.assertNotIn("radio", played[0])

    def test_radio_from_album_and_artist(self):
        self.assertTrue(self.en["albumBtn"])
        p = self.en["albumPlayed"]
        self.assertEqual((len(p), p[0]["radio"], p[0]["items"][0]["key"]), (1, A1 + ":f:1", "f:1"))
        self.assertTrue(self.en["artistBtn"])
        self.assertEqual(self.en["artistPlayed"], [{"items": [], "index": 0, "radio": "artist:" + AR}])

    def test_radio_from_the_playing_track_and_stations_do_not_offer_it(self):
        self.assertFalse(self.en["nowBtnHidden"])
        self.assertEqual(self.en["ctl"], ["radio"])
        self.assertTrue(self.en["stationNowBtnHidden"])
        self.assertEqual(self.en["stationNowTitle"], "Jazz FM")
        self.assertEqual(self.en["stationNote"], "Live radio")

    def test_a_server_without_radio_shows_none(self):
        self.assertFalse(self.old["tab"])
        self.assertFalse(self.old["albumBtn"])
        self.assertFalse(self.old["artistBtn"])
        self.assertEqual(self.old["cards"], [])


if __name__ == "__main__":
    unittest.main()
