"""Settings by sections: the list (icon, title, live summary, badge), a section as its own route with its back button, the old
deep links, the sections away from home, the plain browser (no "This phone"), the two panes on a wide screen, no horizontal
overflow at 400 px, and the "Finish the installation" row while the first-time setup is not done. Headless Chromium with the
app bridge's stub of test_page_remote (the server's own calls are answered by the handler below).
Skipped without a headless Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 -I server/tests/test_page_settings.py"""
import html as htmllib
import http.server
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest

import test_page_remote as T

APP_UA = "Mozilla/5.0 (Linux; Android 14) OppoMusicAndroid/1.0.9-test"
WEB_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
NOW = 1_764_900_000

SETTINGS = {"configured": True, "version": "1.0.29-test", "folders": ["Music MCH", "Musique HQ", "SACD"],
            "musicRoot": "/music", "settings": {"pi_host": "oppo-pi.local", "oppo_host": "192.168.1.50", "libraries": ["Music MCH", "SACD"],
                                                 "audio_files": True, "dr_analysis": True, "rescan_minutes": 30, "radio_country": "FR",
                                                 "tidal_enabled": True, "tidal_quality": "hires", "tidal_cache_gb": 10, "denon_address": "192.168.1.60:5000"}}
STATS = {"artists": 303, "albums": 2138, "discs": 412, "tracks": 37540, "multichannel": 624, "formats": {}, "scannedAt": None, "scanSeconds": 14, "problems": []}
REMOTE_OK = {"enabled": True, "running": True, "port": 8101, "pinSet": False, "pairPort": 8102, "locked": False,
             "reach": {"mode": "internet", "external": "203.0.113.5", "port": 8101, "method": "igd", "autoOpen": True},
             "devices": [{"id": "dddddddddddddddd", "name": "Phone", "created": 1, "lastSeen": 2}], "pairing": {}}
UPDATES = {"current": "1.0.29-test", "latest": "1.0.29-test", "available": False, "checked": 1, "player": {"host": "oppo-pi.local", "version": "1.0.29-test"}}
SETUP_STATE = {"oppo": {"ip": "192.168.1.50", "ip_control": "ok", "patch": {"mchfix": "on", "auto": True, "patch": "1.2"}},
               "player": {"host": "oppo-pi.local", "version": "1.0.29-test"}, "denon": {"code": "ok", "target": "192.168.1.60:5000"}}
CFG = {}


class H(T.Handler):
    def do_GET(self):
        path = self.path.split("?")[0]
        data = {"/api/settings": lambda: CFG["settings"], "/api/stats": lambda: dict(STATS, scannedAt=int(__import__("time").time())),
                "/api/updates": lambda: CFG["updates"], "/api/remote": lambda: CFG["remote"], "/api/setup/state": lambda: CFG["setup"],
                "/api/pi/dsp": lambda: {"config": {"on": False, "bands": []}, "available": True}, "/api/pi/radio-mix": lambda: {"mix": "mix", "tidal": True},
                "/api/tidal/status": lambda: {"enabled": True, "connected": True, "country": "FR", "cache": {"writable": True, "used_bytes": 1, "cap_bytes": 2}},
                "/api/roon": lambda: {"enabled": True, "status": "connected", "active": True, "core": "", "zone": "", "outputs": []},
                "/api/status": lambda: {"pi": {"reachable": True}}}.get(path)
        if data is None:
            return super().do_GET()
        body = json.dumps(data()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


COMMON = r"""
<script>
window.addEventListener('load', function () {
  var out = {}, q = function (s) { return document.querySelector(s); }, qa = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  function fits() { return document.documentElement.scrollWidth <= window.innerWidth; }
  function rows() { return qa('.set-list .set-row').filter(function (r) { return r.getClientRects().length > 0; }).map(function (r) {
    return { id: r.getAttribute('data-sec') || 'todo', title: (r.querySelector('.nm') || {}).textContent, sum: r.querySelector('.t2') && !r.querySelector('.t2').hidden ? r.querySelector('.t2').textContent : null,
      pill: (r.querySelector('.set-pill') || {}).textContent || null, off: r.classList.contains('off'), disabled: !!r.disabled, current: r.getAttribute('aria-current') === 'true' }; }); }
  function vis(s) { var n = q(s); return !!n && n.getClientRects().length > 0; }
  (async function () {
    try {
      %BODY%
    } catch (e) { out.error = String(e && e.stack || e); }
    var pre = document.createElement('pre'); pre.id = '__result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
  })();
});
</script>
"""

BODY_HOME = r"""
      await wait(600);
      location.hash = '#/settings'; await wait(1500);
      out.rows = rows();
      out.h1 = text('.set-list h1');
      out.sep = text('.set-sep');
      out.listVisible = vis('.set-list'); out.paneVisible = vis('.set-pane');
      out.listFits = fits();
      out.hasPhoneRow = !!q('.set-row[data-sec="phone"]');
      // open a section: its own route, its title, the back button of the page; the list again on back
      q('.set-row[data-sec="library"]').click(); await wait(500);
      out.hash1 = location.hash; out.sub1 = vis('.set-pane') && !vis('.set-list'); out.h1Sec = text('.set-sub-h'); out.pageTitle = text('#title');
      out.libVisible = vis('.set-sec[data-sec="library"]'); out.playersHidden = !vis('.set-sec[data-sec="players"]');
      out.backShown = !q('#back').hidden;
      out.libFolders = qa('#s-libs input').length;
      q('#s-rescan').value = '45'; q('#s-rescan').dispatchEvent(new Event('input', { bubbles: true }));
      q('#back').click(); await wait(500);
      out.hashBack = location.hash; out.listAgain = vis('.set-list') && !vis('.set-pane');
      q('.set-row[data-sec="library"]').click(); await wait(400);
      out.keptTyped = q('#s-rescan').value;                                       // going back and forth loses nothing typed
      out.saveBarShown = !q('.save-bar').hidden;
      // every section opened on its own, at 400 px: nothing wider than the screen, the right content in each
      out.fits = {}; out.content = {};
      var want = { phone: '#s-ph-auto', players: '#s-pi-host', sound: '.set-sec[data-sec="sound"] .btn', library: '#s-libs', services: '#s-td-on', radio: '#s-radio-country', remote: '#s-rm-on', general: '#s-language' };
      for (var id in want) {
        location.hash = '#/settings/' + id; await wait(500);
        out.fits[id] = fits(); out.content[id] = vis(want[id]) && text('.set-sub-h');
      }
      // the old links and anchors land in the right section
      out.deep = {};
      var links = { tidal: 'services', 's-remote': 'remote', 's-tidal': 'services', updates: 'general', unknown: null };
      for (var k in links) {
        location.hash = '#/settings/' + k; await wait(400);
        var open = qa('.set-sec').filter(function (n) { return vis('.set-sec[data-sec="' + n.getAttribute('data-sec') + '"]'); }).map(function (n) { return n.getAttribute('data-sec'); });
        out.deep[k] = open;
      }
      // the whole thing still saves from any section (the fields of the other sections are in the page)
      location.hash = '#/settings/general'; await wait(300);
      out.fieldsFromOtherSections = !!q('#s-oppo-host') && !!q('#s-denon-address') && !!q('#s-radio-country') && !!q('#s-td-gb');
"""


def run(httpd, body, width=400, ua=APP_UA, lang="en", query="?home", height=900):
    T.STATE["checks"] = COMMON.replace("%BODY%", body)
    T.STATE["query"] = query
    profile = tempfile.mkdtemp(prefix="oum-chrome-")
    r = subprocess.run([T.CHROME, "--no-sandbox", "--disable-gpu", "--headless", "--user-data-dir=" + profile, "--lang=" + lang, "--accept-lang=" + lang,
                        "--user-agent=" + ua, "--window-size=%d,%d" % (width, height), "--virtual-time-budget=90000", "--dump-dom",
                        "http://127.0.0.1:%d/%s" % (httpd.server_address[1], query)],
                       capture_output=True, text=True, timeout=180,
                       env=dict(os.environ, **({"LD_LIBRARY_PATH": os.environ["CHROME_LIBS"]} if os.environ.get("CHROME_LIBS") else {})))
    m = re.search(r'<pre id="__result">(.*?)</pre>', r.stdout, re.S)
    if not m:
        raise AssertionError("the page did not finish: " + r.stdout[-600:] + r.stderr[-300:])
    return json.loads(htmllib.unescape(m.group(1)))


def reset(**over):
    CFG.update(settings=json.loads(json.dumps(SETTINGS)), updates=dict(UPDATES), remote=json.loads(json.dumps(REMOTE_OK)), setup=json.loads(json.dumps(SETUP_STATE)))
    CFG.update(over)
    T.STATE.update(favs=[T.A1], pending={}, bridge=True, later=[], history=[])


BODY_AWAY = r"""
      await wait(600);
      location.hash = '#/settings'; await wait(1200);
      out.rows = rows();
      var before = location.hash;
      q('.set-row[data-sec="library"]').click(); await wait(300);
      out.stayed = location.hash === before;
      q('.set-row[data-sec="general"]').click(); await wait(400);
      out.generalHash = location.hash; out.generalSections = qa('#updates').length; out.generalLang = qa('#s-language button').length;
      out.generalSum = null;
      location.hash = '#/settings/library'; await wait(400);
      out.deepAway = vis('.set-sec[data-sec="library"]') ? 'open' : 'list';
      location.hash = '#/settings/phone'; await wait(400);
      out.phoneOpen = vis('#s-ph-auto');
      out.listFits = fits();
"""

BODY_WIDE = r"""
      await wait(600);
      location.hash = '#/settings'; await wait(1500);
      out.rows = rows();
      out.sep = q('.set-sep') ? text('.set-sep') : null;
      out.both = vis('.set-list') && vis('.set-pane');
      out.first = text('.set-sub-h');
      out.hash0 = location.hash;
      q('.set-row[data-sec="services"]').click(); await wait(500);
      out.second = text('.set-sub-h'); out.bothAfter = vis('.set-list') && vis('.set-pane');
      out.current = rows().filter(function (r) { return r.current; }).map(function (r) { return r.id; });
      out.fits = fits();
      out.hasPhone = !!q('.set-row[data-sec="phone"]') || !!q('#s-phone');
"""

BODY_TODO = r"""
      await wait(600);
      %PRE%
      location.hash = '#/settings'; await wait(1500);
      out.rows = rows();
      var todo = vis('#s-finish-setup') ? q('#s-finish-setup') : null;
      out.todo = todo ? todo.textContent.replace(/\s+/g, ' ').trim() : null;
      out.todoHref = todo ? todo.getAttribute('href') : null;
      out.todoFirst = !!todo && todo.closest('.card') === q('.set-list .card');
"""


@unittest.skipUnless(T.CHROME and os.path.exists(T.CHROME), "no headless Chromium")
class SettingsSections(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        reset(updates=dict(UPDATES, available=True, latest="1.0.30-beta"))
        cls.home_en = run(cls.httpd, BODY_HOME, lang="en")
        cls.home_fr = run(cls.httpd, BODY_HOME, lang="fr")
        reset()
        cls.away = run(cls.httpd, BODY_AWAY, query="")
        cls.wide = run(cls.httpd, BODY_WIDE, width=1200, ua=WEB_UA)
        cls.web = run(cls.httpd, BODY_HOME.replace("phone: '#s-ph-auto', ", ""), ua=WEB_UA)
        bad_remote = json.loads(json.dumps(REMOTE_OK)); bad_remote["reach"] = {"mode": "cgnat", "external": "100.64.0.1", "autoOpen": True}
        bad_setup = json.loads(json.dumps(SETUP_STATE)); bad_setup["oppo"]["patch"] = {"mchfix": "off", "auto": True, "patch": "1.2"}
        reset(remote=bad_remote, setup=bad_setup)
        cls.problems = run(cls.httpd, BODY_WIDE, width=400, ua=WEB_UA)
        reset()
        cls.todo = run(cls.httpd, BODY_TODO.replace("%PRE%", "sessionStorage.setItem('oum.setup', JSON.stringify({ step: 3 }));"), ua=WEB_UA)
        cls.todo_plain = run(cls.httpd, BODY_TODO.replace("%PRE%", "sessionStorage.removeItem('oum.setup');"), ua=WEB_UA)
        reset(settings=dict(SETTINGS, configured=False))
        cls.todo_unfinished = run(cls.httpd, BODY_TODO.replace("%PRE%", "sessionStorage.setItem('oum.setup', JSON.stringify({ step: 3 }));"), ua=WEB_UA)
        cls.todo_plain_unfinished = run(cls.httpd, BODY_TODO.replace("%PRE%", "sessionStorage.removeItem('oum.setup');"), ua=WEB_UA)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_no_script_error(self):
        for r in (self.home_en, self.home_fr, self.away, self.wide, self.web, self.todo, self.todo_plain, self.todo_unfinished, self.todo_plain_unfinished):
            self.assertNotIn("error", r)

    def test_list_has_titles_summaries_and_badges(self):
        r = self.home_en
        self.assertEqual([x["id"] for x in r["rows"]], ["phone", "players", "sound", "library", "services", "radio", "remote", "general"])
        self.assertEqual([x["title"] for x in r["rows"]], ["This phone", "Players and output", "Sound", "Library", "Services", "Radio", "Remote access", "General"])
        by = {x["id"]: x for x in r["rows"]}
        self.assertEqual(r["h1"], "Settings")
        self.assertEqual(r["sep"], "The home server")
        self.assertEqual(by["players"]["sum"], "USB player · OPPO connected · Denon connected")
        self.assertEqual(by["sound"]["sum"], "Equalizer off")
        self.assertEqual(by["library"]["sum"], "2,138 albums · 2 folders · indexed today")
        self.assertEqual(by["services"]["sum"], "Tidal connected · Roon connected")
        self.assertEqual(by["radio"]["sum"], "France · mixes library and Tidal")
        self.assertEqual(by["remote"]["sum"], "Reachable from the Internet · 1 phone paired")
        self.assertEqual(by["general"]["sum"], "1.0.29-test · English")
        self.assertEqual(by["phone"]["sum"], "Automatic · 477 MB downloaded · Paired")
        self.assertEqual(by["general"]["pill"], "Update")                       # a newer version is out
        for k in ("players", "remote", "library", "phone"):
            self.assertIsNone(by[k]["pill"], k)
        self.assertTrue(all(not x["off"] for x in r["rows"]))
        self.assertTrue(r["listVisible"] and not r["paneVisible"])
        self.assertTrue(r["listFits"])

    def test_list_in_french(self):
        by = {x["id"]: x for x in self.home_fr["rows"]}
        self.assertEqual([x["title"] for x in self.home_fr["rows"]], ["Ce téléphone", "Lecteurs et sortie", "Son", "Bibliothèque", "Services", "Radio", "Accès à distance", "Général"])
        self.assertEqual(self.home_fr["sep"], "Le serveur de la maison")
        self.assertEqual(by["players"]["sum"], "Lecteur USB · OPPO connecté · Denon connecté")
        self.assertEqual(by["sound"]["sum"], "Égaliseur désactivé")
        self.assertEqual(by["library"]["sum"], "2\u202f138 albums · 2 dossiers · indexée aujourd’hui")
        self.assertEqual(by["services"]["sum"], "Tidal connecté · Roon connecté")
        self.assertEqual(by["radio"]["sum"], "France · mélange bibliothèque et Tidal")
        self.assertEqual(by["remote"]["sum"], "Joignable depuis Internet · 1 téléphone appairé")
        self.assertEqual(by["general"]["pill"], "Mise à jour")

    def test_a_section_is_its_own_route_with_back(self):
        for r in (self.home_en, self.home_fr):
            self.assertEqual(r["hash1"], "#/settings/library")
            self.assertTrue(r["sub1"])                                          # the section replaces the list (narrow screen)
            self.assertTrue(r["libVisible"] and r["playersHidden"])
            self.assertTrue(r["backShown"])
            self.assertEqual(r["hashBack"], "#/settings")
            self.assertTrue(r["listAgain"])
        self.assertEqual(self.home_en["h1Sec"], "Library")
        self.assertEqual(self.home_fr["h1Sec"], "Bibliothèque")
        self.assertEqual(self.home_en["libFolders"], 3)
        self.assertEqual(self.home_en["keptTyped"], "45")                       # back and forth keeps what was typed
        self.assertTrue(self.home_en["saveBarShown"])

    def test_every_section_has_its_content_and_fits_400px(self):
        for r in (self.home_en, self.home_fr):
            self.assertTrue(all(r["fits"].values()), r["fits"])
            self.assertTrue(all(r["content"].values()), r["content"])
            self.assertTrue(r["fieldsFromOtherSections"])
        self.assertEqual(self.home_en["content"]["remote"], "Remote access")
        self.assertEqual(self.home_en["content"]["general"], "General")

    def test_old_deep_links_land_in_the_right_section(self):
        d = self.home_en["deep"]
        self.assertEqual(d["tidal"], ["services"])
        self.assertEqual(d["s-tidal"], ["services"])
        self.assertEqual(d["s-remote"], ["remote"])
        self.assertEqual(d["updates"], ["general"])
        self.assertEqual(d["unknown"], [])                                      # unknown: the list

    def test_away_from_home_server_sections_are_grey(self):
        r = self.away
        by = {x["id"]: x for x in r["rows"]}
        self.assertEqual([x["id"] for x in r["rows"]], ["phone", "players", "sound", "library", "services", "radio", "remote", "general"])
        for k in ("players", "sound", "library", "services", "radio", "remote"):
            self.assertTrue(by[k]["off"] and by[k]["disabled"], k)
            self.assertEqual(by[k]["sum"], "Available at home", k)
        for k in ("phone", "general"):
            self.assertFalse(by[k]["off"], k)
        self.assertTrue(r["stayed"])                                            # a grey row does not open
        self.assertEqual(r["generalHash"], "#/settings/general")
        self.assertEqual(r["generalSections"], 0)                               # no updates away from home
        self.assertEqual(r["generalLang"], 3)
        self.assertEqual(r["deepAway"], "list")                                 # a link to a server section: back to the list
        self.assertTrue(r["phoneOpen"])
        self.assertTrue(r["listFits"])

    def test_plain_browser_has_no_this_phone(self):
        r = self.web
        self.assertEqual([x["id"] for x in r["rows"]], ["players", "sound", "library", "services", "radio", "remote", "general"])
        self.assertIsNone(r["sep"])                                             # no "home server" heading without the phone card above it
        self.assertFalse(r["hasPhoneRow"])
        self.assertNotIn("phone", r["content"])

    def test_wide_screen_has_two_panes(self):
        r = self.wide
        self.assertTrue(r["both"] and r["bothAfter"])
        self.assertEqual(r["first"], "Players and output")                      # the first usable section is open by default
        self.assertEqual(r["hash0"], "#/settings")
        self.assertEqual(r["second"], "Services")
        self.assertEqual(r["current"], ["services"])
        self.assertTrue(r["fits"])
        self.assertFalse(r["hasPhone"])
        self.assertIsNone(r["sep"])

    def test_badges_flag_what_needs_attention(self):
        by = {x["id"]: x for x in self.problems["rows"]}
        self.assertEqual(by["remote"]["pill"], "To check")                      # enabled but not reachable from the Internet
        self.assertEqual(by["remote"]["sum"], "Not reachable from the Internet · 1 phone paired")
        self.assertEqual(by["players"]["pill"], "To check")                     # the player patch is not running
        self.assertIsNone(by["general"]["pill"])                                # nothing newer
        self.assertEqual(by["general"]["sum"], "1.0.29-test · up to date · English")

    def test_unfinished_setup_row(self):
        self.assertEqual(self.todo_unfinished["todo"], "Finish the installation · step 3 of 7")
        self.assertEqual(self.todo_unfinished["todoHref"], "#/setup")
        self.assertTrue(self.todo_unfinished["todoFirst"])
        self.assertEqual(self.todo_plain_unfinished["todo"], "Finish the installation")        # the step is not known
        self.assertIsNone(self.todo["todo"])                                                    # setup done: no row
        self.assertIsNone(self.todo_plain["todo"])


if __name__ == "__main__":
    unittest.main()
