"""Remote mode page, milestone 6: Settings > This phone > Playback and the signal path of the playing view, in a headless
browser with a stub of the app's bridge (OppoMusic). Skipped without a headless Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 -I server/tests/test_page_levels.py"""
import glob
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

STUB = r"""
<script>
(function () {
  var pb = { auto: true, wifi: 'orig', mobile: 'balanced', levels: ['orig', 'hires96', 'cd', 'balanced', 'bandwidth'], network: 'wifi', ceiling: 'orig', using: 'orig', steps: 0, reason: '' };
  window.__saved = [];
  window.OppoMusic = {
    mode: function () { return 'remote'; }, version: function () { return '1.0'; },
    remoteState: function () { return JSON.stringify({ paired: true, server: 'test:8099' }); },
    remoteHello: function () { setTimeout(function () { window.onRemoteHello && window.onRemoteHello(JSON.stringify({ ok: true, ms: 12, server: { name: 'Home' } })); }, 10); },
    diagInfo: function () { return JSON.stringify({ mode: 'remote' }); },
    localState: function () { return window.__ls || JSON.stringify({ state: 'idle' }); }, localControl: function () {}, playLocal: function () {},
    playbackSettings: function () { return JSON.stringify(pb); },
    setPlayback: function (j) { var o = JSON.parse(j); window.__saved.push(o); Object.keys(o).forEach(function (k) { pb[k] = o[k]; }); return JSON.stringify(pb); },
    __set: function (o) { Object.keys(o).forEach(function (k) { pb[k] = o[k]; }); }
  };
})();
</script>
"""

CHECKS = r"""
<script>
window.addEventListener('load', function () {
  var out = { settings: {}, paths: [], sheets: [] }, q = function (s) { return document.querySelector(s); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  (async function () {
    try {
      location.hash = '#/settings/phone';
      await wait(500);
      var S = out.settings;
      S.title = text('.set-sub-h');
      S.groups = Array.prototype.map.call(document.querySelectorAll('#s-phone .sgroup > h3'), function (n) { return n.textContent; });
      S.autoOn = q('#s-ph-auto').getAttribute('aria-checked');
      S.autoRole = q('#s-ph-auto').getAttribute('role');
      S.wifiValue = text('#s-ph-wifi .val'); S.mobileValue = text('#s-ph-mobile .val');
      S.dimmed = [q('#s-ph-wifi').classList.contains('dim'), q('#s-ph-mobile').classList.contains('dim')];
      S.noSelect = !q('#s-phone select');
      S.now = text('#s-ph-now');
      S.advancedClosed = !q('#s-ph-adv').open;
      S.advanced = text('#s-ph-adv');
      S.noDownloads = !q('#s-ph-downloads');
      S.unpair = !!q('#s-ph-unpair');
      S.paired = text('#s-ph-state .t1');
      // the level sheet: radio rows, the current level checked, a pick saves and closes
      q('#s-ph-mobile').click(); await wait(150);
      S.sheet = !!q('.pick-sheet');
      S.options = Array.prototype.map.call(document.querySelectorAll('.pick-sheet .pick-it'), function (b) { return b.getAttribute('data-pick'); });
      S.optionLabels = Array.prototype.map.call(document.querySelectorAll('.pick-sheet .pick-it'), function (b) { return b.querySelector('.n').textContent + ' — ' + b.querySelector('.d').textContent; });
      S.checked = Array.prototype.filter.call(document.querySelectorAll('.pick-sheet .pick-it'), function (b) { return b.getAttribute('aria-checked') === 'true'; }).map(function (b) { return b.getAttribute('data-pick'); });
      S.sheetTitle = text('.pick-sheet h3');
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await wait(100);
      S.escapeCloses = !q('.pick-sheet');
      q('#s-ph-mobile').click(); await wait(150);
      q('.pick-sheet .pick-it[data-pick="bandwidth"]').click(); await wait(150);
      S.closedAfterPick = !q('.pick-sheet');
      S.mobileAfter = text('#s-ph-mobile .val');
      q('#s-ph-auto').click(); await wait(150);
      S.autoAfter = q('#s-ph-auto').getAttribute('aria-checked');
      S.dimmedAfter = [q('#s-ph-wifi').classList.contains('dim'), q('#s-ph-mobile').classList.contains('dim')];
      S.saved = window.__saved.slice();
      S.nowAfter = text('#s-ph-now');
      OppoMusic.__set({ auto: true, steps: 1, using: 'cd', reason: 'bps:900000' });
      location.hash = '#/home'; await wait(100);
      out.homeCard = text('[data-phone-card]');
      out.homeLink = !!q('[data-phone-card] [data-phone-quality]');
      q('[data-phone-quality]').click(); await wait(400);
      S.stepped = text('#s-ph-now');
      // signal path
      var cases = %CASES%;
      for (var i = 0; i < cases.length; i++) {
        window.__ls = JSON.stringify(cases[i]);
        window.onLocalState(window.__ls);
        location.hash = '#/now'; await wait(250);
        out.paths.push(text('#rp-path'));
        q('#rp-path').click(); await wait(100);
        out.sheets.push({ title: text('.chain-sheet h2'), badge: text('.chain-sheet .chain-badge'), badgeClass: q('.chain-sheet .chain-badge') && q('.chain-sheet .chain-badge').className,
          rows: Array.prototype.map.call(document.querySelectorAll('.chain-sheet dt'), function (n) { return [n.textContent, n.nextSibling.textContent.replace(/\s+/g, ' ').trim(), n.nextSibling.firstChild.className]; }) });
        q('.scrim').click(); await wait(50);
        location.hash = '#/home'; await wait(50);
      }
    } catch (e) { out.error = String(e && e.stack || e); }
    var pre = document.createElement('pre'); pre.id = '__result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
  })();
});
</script>
"""

ITEM = {"album": "0123456789ab", "key": "d0:1", "title": "T", "artist": "A", "albumTitle": "B", "duration": 100, "mode": "convert"}


def case(**sig):
    return {"state": "playing", "item": ITEM, "position": 1, "duration": 100, "buffering": False, "error": None,
            "signal": dict({"delivered": "flac", "level": "orig", "network": "wifi", "auto": True, "autoSteps": 0}, **sig)}


CASES = [
    case(format="SACD", rate=2822400, bits=1, channels=2, dst=False, area="2ch", dRate=88200, dBits=24, dChannels=2, steps=["dsd2pcm", "flac"], cache="live"),
    case(format="SACD", rate=2822400, bits=1, channels=6, dst=True, area="mch", level="balanced", delivered="opus", dRate=48000, dChannels=2,
         dBitrate=320000, steps=["dst", "dsd2pcm", "downmix", "resample", "opus"], cache="live", realtime=0.7, downmix="itu775"),
    case(format="FLAC", rate=96000, bits=24, channels=2, delivered="orig", steps=[], route="usb", mixRate=48000, bps=8200000),
    case(format="FLAC", rate=96000, bits=24, channels=2, level="cd", dRate=48000, dBits=16, dChannels=2, steps=["resample", "dither", "flac"], cache="hit",
         auto=True, autoSteps=1, autoReason="underrun:300000"),
]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(INDEX, encoding="utf-8") as f:
                html = f.read()
            checks = CHECKS.replace("%CASES%", json.dumps(CASES))
            html = html.replace("<head>", "<head>" + STUB, 1).replace("</body>", checks + "</body>", 1)
            body, ctype = html.encode("utf-8"), "text/html; charset=utf-8"
        elif path == "/api/library":
            body, ctype = json.dumps({"artists": [], "albums": [], "composers": [], "remote": True, "configured": False}).encode(), "application/json"
        else:
            body, ctype = b"{}", "application/json"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(CHROME and os.path.exists(CHROME), "no headless Chromium")
class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.results = {lang: cls.run_page(lang) for lang in ("en", "fr")}

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    @classmethod
    def run_page(cls, lang):
        profile = tempfile.mkdtemp(prefix="oum-chrome-")
        r = subprocess.run([CHROME, "--no-sandbox", "--disable-gpu", "--headless", "--user-data-dir=" + profile, "--lang=" + lang,
                            "--accept-lang=" + lang, "--user-agent=Mozilla/5.0 (Linux; Android 14) OppoMusicAndroid/1.0.9-test", "--window-size=420,900",
                            "--virtual-time-budget=15000", "--dump-dom", "http://127.0.0.1:%d/" % cls.httpd.server_address[1]],
                           capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, **({"LD_LIBRARY_PATH": os.environ["CHROME_LIBS"]} if os.environ.get("CHROME_LIBS") else {})))
        m = re.search(r'<pre id="__result">(.*?)</pre>', r.stdout, re.S)
        if not m:
            raise AssertionError("the page did not finish: " + r.stdout[-600:] + r.stderr[-300:])
        import html
        return json.loads(html.unescape(m.group(1)))

    def test_no_script_error(self):
        for lang, r in self.results.items():
            self.assertNotIn("error", r, lang)

    def test_playback_settings_english(self):
        s = self.results["en"]["settings"]
        self.assertEqual(s["title"], "This phone")
        self.assertEqual(s["groups"], ["Playback", "Remote access"])          # no download methods in this app: no Downloads card
        self.assertTrue(s["noDownloads"])
        self.assertEqual((s["autoOn"], s["autoRole"]), ("true", "switch"))
        self.assertEqual((s["wifiValue"], s["mobileValue"]), ("Original", "Balanced (Opus 320)"))
        self.assertEqual(s["dimmed"], [True, True])                           # dimmed while Automatic
        self.assertTrue(s["noSelect"])                                        # a bottom sheet, not a native select
        self.assertEqual(s["now"], "Now: Original on Wi-Fi")
        self.assertTrue(s["advancedClosed"])
        self.assertNotIn("Language", s["advanced"])             # the language lives in General now
        self.assertIn("Diagnostic", s["advanced"])
        self.assertTrue(s["unpair"])
        self.assertTrue(s["paired"].startswith("Paired with"))
        self.assertTrue(s["sheet"])
        self.assertEqual(s["options"], ["orig", "cd", "balanced", "bandwidth", "hires96"])        # the 96 kHz level comes last
        self.assertTrue(s["optionLabels"][0].startswith("Original — as stored"))
        self.assertTrue(any(x.startswith("Bandwidth saver — Opus 96 kbit/s") for x in s["optionLabels"]))
        self.assertEqual(s["checked"], ["balanced"])
        self.assertEqual(s["sheetTitle"], "On mobile data")
        self.assertTrue(s["escapeCloses"])
        self.assertTrue(s["closedAfterPick"])
        self.assertEqual(s["mobileAfter"], "Bandwidth saver")
        self.assertEqual(s["autoAfter"], "false")
        self.assertEqual(s["dimmedAfter"], [False, False])
        self.assertEqual(s["saved"], [{"mobile": "bandwidth"}, {"auto": False}])
        self.assertIn("Automatic lowered it to CD quality (connection at 0.9 Mbit/s)", s["stepped"])
        self.assertEqual(self.results["en"]["homeCard"], "Listening on this phoneConnected · CD qualityQuality")
        self.assertTrue(self.results["en"]["homeLink"])

    def test_playback_settings_french(self):
        s = self.results["fr"]["settings"]
        self.assertEqual(s["title"], "Ce téléphone")
        self.assertEqual(s["groups"], ["Lecture", "Accès à distance"])
        self.assertEqual(s["now"], "Maintenant : Original en Wi-Fi")
        self.assertTrue(any(x.startswith("Économie de débit — Opus 96 kbit/s") for x in s["optionLabels"]))
        self.assertEqual(s["sheetTitle"], "En données mobiles")
        self.assertIn("Abaissée par Automatique à Qualité CD (connexion à 0,9 Mbit/s)", s["stepped"])
        self.assertEqual(self.results["fr"]["homeCard"], "Écoute sur ce téléphoneConnecté · Qualité CDQualité")

    def test_signal_path_sheet(self):
        for lang in ("en", "fr"):
            sh = self.results[lang]["sheets"]
            self.assertEqual(len(sh), 4, lang)
            for x in sh:
                self.assertEqual([r[0] for r in x["rows"]], (["Source", "Server", "Network", "Phone"] if lang == "en" else ["Source", "Serveur", "Réseau", "Téléphone"]))
        en = self.results["en"]["sheets"]
        self.assertEqual(en[0]["title"], "Signal path")
        self.assertEqual(en[0]["badge"], "Converted")
        self.assertIn("warn", en[0]["badgeClass"])
        self.assertEqual(en[0]["rows"][0][1:], ["SACD stereo DSD64", "ok"])
        self.assertTrue(en[0]["rows"][1][1].startswith("Converted: PCM"))
        self.assertIn("converted as it plays", en[0]["rows"][1][1])
        self.assertIn("stereo downmix", en[1]["rows"][1][1])
        self.assertIn("Opus 320 kbit/s", en[1]["rows"][2][1])
        self.assertIn("Balanced (Opus 320)", en[1]["rows"][2][1])
        self.assertEqual(en[2]["badge"], "Native")
        self.assertEqual(en[2]["rows"][1][1:], ["File sent as it is (no conversion)", "ok"])
        self.assertIn("Original format", en[2]["rows"][2][1])
        self.assertIn("Wi-Fi", en[2]["rows"][2][1])
        self.assertIn("about 8.2 Mbit/s", en[2]["rows"][2][1])
        self.assertIn("USB", en[2]["rows"][3][1])
        self.assertIn("from the server’s cache", en[3]["rows"][1][1])
        self.assertEqual(self.results["fr"]["sheets"][0]["title"], "Chaîne du signal")
        self.assertEqual(self.results["fr"]["sheets"][2]["badge"], "Natif")

    def test_signal_path_english(self):
        p = self.results["en"]["paths"]
        self.assertEqual(len(p), 4)
        self.assertIn("SACD stereo DSD64", p[0])
        self.assertIn("PCM 24/88.2", p[0])
        self.assertIn("FLAC 24/88.2", p[0])
        self.assertRegex(p[0], r"SACD stereo DSD64.*→.*Server.*PCM 24/88\.2.*→.*Network.*FLAC 24/88\.2.*→.*Phone")      # four boxes: the steps are in the sheet
        self.assertRegex(p[1], r"SACD 2\.0 DSD64.*→.*Server.*DSD64 · PCM · stereo downmix · 48 kHz.*→.*Network.*Balanced.*Opus 320 kbit/s.*→.*Phone")
        self.assertIn("decodes at 0.7× real time", p[1])
        self.assertRegex(p[2], r"FLAC 24/96 2\.0.*→.*Server.*Original.*→.*Network.*Original format.*→.*Phone")
        self.assertIn("USB", p[2])
        self.assertNotIn("Android mixes at", p[2])                  # the inline path is the four boxes only: the notes are in the Details sheet
        self.assertNotIn("Mbit/s received", p[2])
        self.assertRegex(p[3], r"FLAC 24/96.*→.*Server.*48 kHz · dither.*→.*Network.*CD quality.*FLAC 16/48.*→.*Phone")
        self.assertNotIn("from the server’s cache", p[3])
        self.assertNotIn("Converted by the server", p[3])
        self.assertIn("Automatic lowered it to CD quality (the player ran dry)", p[3])

    def test_signal_path_french(self):
        p = self.results["fr"]["paths"]
        self.assertRegex(p[0], r"SACD stéréo DSD64.*→.*Serveur.*PCM 24/88,2.*→.*Réseau.*FLAC 24/88,2.*→.*Téléphone")
        self.assertRegex(p[1], r"SACD 2\.0 DSD64.*→.*Serveur.*downmix stéréo.*→.*Réseau.*Équilibré.*Opus 320 kbit/s.*→.*Téléphone")


if __name__ == "__main__":
    unittest.main()
