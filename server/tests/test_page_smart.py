"""Smart lists, in the page (headless Chromium, the app bridge stubbed, the lists evaluated by the real server code): the Library tab
(cards with a 2x2 mosaic, live count, rule summary, badges), one list (chips, Play / Shuffle / Modify, the two switches, sort, the
third line), the editor with its debounced live preview, saving and deleting, the home row, away from home (editing disabled,
"Editable at home", the switches that stay), offline (only the downloaded members), a plain browser (nothing that needs the phone),
French, a wide screen, and no horizontal overflow at 400 px.
Skipped without a headless Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 -I server/tests/test_page_smart.py"""
import html as htmllib
import http.server
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest

import test_page_remote as T
import test_remote as TR

S = TR.S
APP_UA = "Mozilla/5.0 (Linux; Android 14) OppoMusicAndroid/1.0.10-test"
WEB_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
NOW = int(time.time())
DAY = 86400

SMART_API = """smartKept: function () { return JSON.stringify(window.__kept); },
    setSmartKept: function (id, on) { window.__calls.push(['setSmartKept', id, on]); window.__kept = window.__kept.filter(function (x) { return x !== id; }); if (on) window.__kept.push(id); return true; },
    smartHome: function (id, on) { window.__calls.push(['smartHome', id, on]); window.__smartHomeP[id] = !!on; return true; },
    smartHomePending: function () { return JSON.stringify(window.__smartHomeP); },"""

NAMES = ["Kind of Blue", "Dark Side", "Abbey Road", "Blue Train", "Thriller", "Nevermind", "Goldberg", "Bitches Brew", "Rumours", "Tubular Bells", "Low", "Heroes"]
GENRES = ["Jazz", "Rock", "Rock", "Jazz", "Pop", "Rock", "Classical", "Jazz", "Rock", "Rock", "Rock", "Rock"]
YEARS = [1959, 1973, 1969, 1958, 1982, 1991, 1981, 1970, 1977, 1973, 1977, 1977]
DRS = [13.2, 14.1, 11.8, 12.5, 9.1, 8.2, 15.0, 10.4, 12.2, 13.9, 12.7, None]
IDS = ["%012x" % (0xa00 + i) for i in range(12)]


def make_albums():
    out = {}
    for i, a in enumerate(IDS):
        out[a] = {"id": a, "artist": "Artist %d" % (i % 5), "artistId": None, "title": NAMES[i], "year": YEARS[i], "tags": [], "format": "SACD" if i in (1, 6) else "FLAC",
                  "channels": None, "layouts": ["5.0", "2.0"] if i in (1, 6) else ["2.0"], "added": NOW - (3 if i < 3 else 30 + i * 20) * DAY, "genre": GENRES[i],
                  "hires": i in (1, 6, 9), "dr": DRS[i], "composers": [], "cover": False, "inFolder": False, "count": 1, "n": 8, "dir": "d%d" % i, "discs": [], "tracks": []}
    return out


ALBUMS = make_albums()
STATE = {"offline": False, "calls": [], "dl": []}
CFG = {}


def library():
    albums = [{k: v for k, v in a.items() if k not in ("dir", "discs", "tracks")} for a in ALBUMS.values()]
    return {"artists": [], "composers": [], "albums": albums, "scannedAt": 1, "scanning": False, "queueStreams": True, "version": "1.0.30-test", "configured": True}


class H(T.Handler):
    def reply(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(T.INDEX, encoding="utf-8") as f:
                page = f.read()
            stub = T.STUB.replace("%PENDING%", "{}").replace("%FAVAPI%", T.FAV_API + SMART_API).replace("%NEWAPI%", T.NEW_API)
            init = "<script>window.__kept = %s; window.__smartHomeP = {}; window.__dl = %s;</script>" % (json.dumps(CFG.get("kept", [])), json.dumps(CFG.get("dl")))
            page = page.replace("<head>", "<head>" + stub + init, 1).replace("</body>", T.STATE["checks"] + "</body>", 1)
            body = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/library":
            return self.reply(library())
        if path == "/api/smart":
            return self.reply(S.smart_view())
        if path in ("/api/later", "/api/history") and STATE["offline"]:
            return self.reply({"error": "unreachable"}, 503)
        if path == "/api/history":
            return self.reply([{"album": IDS[3], "at": NOW - 100}, {"album": IDS[4], "at": NOW - 2000}])
        if path == "/api/later":
            return self.reply([IDS[5]])
        if path == "/api/favorites":
            return self.reply([IDS[0]])
        return super().do_GET()

    def do_POST(self):
        path = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        STATE["calls"].append((path, body))
        if path == "/api/smart/preview":
            raw = body.get("list")
            clean, err = S.smart_clean(dict(raw, name=raw.get("name") or "-"))
            return self.reply({"error": err}, 400) if err else self.reply(S.smart_preview(clean))
        if path == "/api/smart/save":
            lst, err = S.smart_save(body.get("list"), body.get("id"))
            return self.reply({"error": err}, 400) if err else self.reply({"ok": True, "id": lst["id"]})
        if path == "/api/smart/delete":
            return self.reply({"ok": True}) if S.smart_delete(body.get("id")) else self.reply({"error": "not_found"}, 404)
        if path == "/api/smart/home":
            found, changed = S.smart_set_home(body.get("id"), body.get("on"))
            return self.reply({"ok": True, "home": body.get("on"), "changed": changed})
        return self.reply({"error": "not_found"}, 404)


COMMON = r"""
<script>
window.addEventListener('load', function () {
  var out = {}, q = function (s) { return document.querySelector(s); }, qa = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  function fits() { return document.documentElement.scrollWidth <= window.innerWidth; }
  function vis(s) { var n = q(s); return !!n && n.getClientRects().length > 0; }
  function calls(name) { return window.__calls.filter(function (c) { return c[0] === name; }); }
  function change(el, v) { el.value = v; el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })); }
  function cards() { return qa('[data-sl-card]').map(function (c) { return { id: c.getAttribute('data-sl-card'), t: c.querySelector('.t').textContent, n: c.querySelector('.n').textContent, r: c.querySelector('.r').textContent,
    tags: c.querySelectorAll('.tag span').length, keep: c.querySelectorAll('.tag span.on').length, covers: c.querySelectorAll('.mos i:not(.e)').length }; }); }
  function firstAcard() { var a = q('.acard'); return a ? { t: a.querySelector('.t').textContent, x: a.querySelector('.x') ? a.querySelector('.x').textContent : null } : null; }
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
      await wait(700);
      location.hash = '#/library'; await wait(500);
      out.pills = qa('[role=tab]').map(function (b) { return b.textContent; });
      q('[data-tab=smart]').click(); await wait(700);
      out.pillsAfter = qa('[role=tab]').map(function (b) { return b.textContent; });
      out.lead = text('.sl-lead');
      out.count = text('.sl-top .count');
      out.newBtn = { disabled: q('[data-sl-new]').disabled, text: q('[data-sl-new]').textContent.trim() };
      out.cards = cards();
      out.newCard = !!q('[data-sl-newcard]');
      out.noteAway = !!q('.sl-note');
      out.fits = fits();
      // one list: Hi-Res
      var hires = out.cards.filter(function (c) { return c.r === (/^fr/.test(navigator.language) ? 'Hi-Res' : 'Hi-Res'); })[0];
      q('[data-sl-card="' + hires.id + '"]').click(); await wait(700);
      out.hash = location.hash;
      out.h1 = text('.sl-hero h1'); out.meta = text('.sl-hero .meta'); out.eyebrow = text('.eyebrow');
      out.chips = qa('.sl-rules .chip, .sl-rules .op').map(function (n) { return n.textContent; });
      out.actions = { play: !q('[data-sl-play]').disabled, shuffle: !q('[data-sl-shuffle]').disabled, edit: !q('[data-sl-edit]').disabled };
      out.switches = qa('.sl-opts [role=switch]').map(function (b) { return b.id + ':' + b.getAttribute('aria-checked'); });
      out.help = text('.sl-note');
      out.grid = qa('.grid .acard .t').map(function (n) { return n.textContent; });
      out.third = firstAcard();
      out.mosaic = qa('.sl-hero .mos i').length;
      out.sortOptions = qa('[data-sl-sort] option').map(function (o) { return o.value; });
      out.sortValue = q('[data-sl-sort]').value;
      change(q('[data-sl-sort]'), 'dr'); await wait(300);
      out.sortedByDr = qa('.grid .acard .t').map(function (n) { return n.textContent; });
      out.thirdDr = firstAcard();
      out.oneFits = fits();
      // toggle: show on the home page (at home: straight to the server)
      window.__calls.length = 0;
      q('#sl-home').click(); await wait(500);
      out.homeSwitch = q('#sl-home').getAttribute('aria-checked');
      out.toast = text('#toast');
      // the home page: a row between Recently played and Listen later
      location.hash = '#/home'; await wait(900);
      out.homeRows = qa('main .sec .sec-h h2').map(function (h) { return h.textContent; });
      var row = q('[data-sl-home="' + hires.id + '"]');
      out.homeTag = row.querySelector('.sl-tag').textContent;
      out.homeShelf = row.querySelectorAll('.acard').length;
      out.homeFits = fits();
      // the editor
      location.hash = '#/smart/' + hires.id + '/edit'; await wait(700);
      out.edTitle = text('.sl-sub-h');
      out.edName = q('#sl-name').value;
      out.edRules = qa('[data-sl-rule]').length;
      out.edFieldOptions = qa('[data-sl-f]')[0] ? qa('[data-sl-f]')[0].options.length : 0;
      out.edHasDl = qa('[data-sl-f]')[0] ? Array.prototype.some.call(qa('[data-sl-f]')[0].options, function (o) { return o.value === 'dl'; }) : null;
      out.edKeep = !!q('#sl-e-keep');
      out.edHome = q('#sl-e-home').getAttribute('aria-checked');
      out.edPrev = text('#sl-prev');
      out.edFits = fits();
      // a rule changed: the preview waits, then asks once
      var before = 0;
      q('[data-sl-add]').click(); await wait(100);
      q('[data-sl-add]').click(); await wait(50);
      out.rulesAfterAdd = qa('[data-sl-rule]').length;
      var f2 = qa('[data-sl-f]')[1]; change(f2, 'genre'); await wait(50);
      var sel = q('[data-sl-rule="1"] [data-sl-v]'); change(sel, 'Rock'); await wait(900);
      out.prevAfter = text('#sl-prev');
      out.prevCovers = qa('#sl-prev .minis .cv').length;
      out.rule1 = { field: f2.value, ops: qa('[data-sl-rule="1"] [data-sl-o] option').map(function (o) { return o.value; }) };
      q('[data-sl-m="any"]').click(); await wait(600);
      out.prevAny = text('#sl-prev .top b');
      out.joiner = text('.rule-join');
      q('[data-sl-rm="2"]').click(); await wait(100);
      q('[data-sl-rm="1"]').click(); await wait(100);
      out.rulesAfterRemove = qa('[data-sl-rule]').length;
      change(q('#sl-limit'), '10'); change(q('#sl-sort'), 'title'); await wait(600);
      change(q('#sl-name'), ' Mon  Hi-Res '); await wait(50);
      q('#sl-e-home').click();
      out.edFits2 = fits();
      q('[data-sl-save]').click(); await wait(900);
      out.afterSave = location.hash;
      out.savedH1 = text('.sl-hero h1');
      out.savedMeta = text('.sl-hero .meta');
      // a new list, empty name: named after its rules; deleting it
      location.hash = '#/smart/new'; await wait(600);
      out.newTitle = text('.sl-sub-h'); out.newRules = qa('[data-sl-rule]').length; out.newDel = !!q('[data-sl-del]');
      out.newPrev = text('#sl-prev');
      q('[data-sl-save]').click(); await wait(900);
      out.newH1 = text('.sl-hero h1');
      location.hash = '#/smart/' + location.hash.split('/')[2] + '/edit'; await wait(600);
      q('[data-sl-del]').click(); await wait(900);
      out.afterDel = location.hash;
      out.cardsAfterDel = cards().length;
      // an error from the server: an empty-valued number
      location.hash = '#/smart/new'; await wait(500);
      change(q('[data-sl-rule="1"] [data-sl-v]'), ''); await wait(700);
      out.errPrev = text('#sl-prev');
      q('[data-sl-save]').click(); await wait(600);
      out.errToast = text('#toast');
      out.errStays = location.hash;
"""

BODY_AWAY = r"""
      await wait(800);
      location.hash = '#/smart'; await wait(900);
      out.tabSelected = (q('[data-tab=smart]') || {}).getAttribute && q('[data-tab=smart]').getAttribute('aria-selected');
      out.newBtn = { disabled: q('[data-sl-new]').disabled, title: q('[data-sl-new]').title };
      out.noteAway = text('.sl-note');
      out.newCard = !!q('[data-sl-newcard]');
      out.cards = cards();
      out.fits = fits();
      var top = out.cards.filter(function (c) { return /^(Most played|Les plus)/.test(c.t); })[0];
      q('[data-sl-card="' + top.id + '"]').click(); await wait(800);
      out.edit = { disabled: q('[data-sl-edit]').disabled, help: text('.sl-note') };
      out.play = !q('[data-sl-play]').disabled;
      out.switches = qa('.sl-opts [role=switch]').map(function (b) { return b.id + ':' + b.getAttribute('aria-checked'); });
      out.third = firstAcard();
      // keep downloaded: the app keeps it per phone
      q('#sl-keep').click(); await wait(500);
      out.keepCalls = calls('setSmartKept');
      out.keepAfter = q('#sl-keep').getAttribute('aria-checked');
      out.keepHint = text('#sl-keep .t2');
      // show on the home page: queued by the app, laid over the server's list
      q('#sl-home').click(); await wait(500);
      out.homeCalls = calls('smartHome');
      out.homeAfter = q('#sl-home').getAttribute('aria-checked');
      location.hash = '#/home'; await wait(900);
      out.homeRows = qa('main .sec .sec-h h2').map(function (h) { return h.textContent; });
      // editing is refused here: the route says so, nothing is sent
      location.hash = '#/smart/' + top.id + '/edit'; await wait(600);
      out.editRoute = { away: !!q('[data-sl-away]'), text: text('[data-sl-away]'), fields: qa('[data-sl-f]').length, save: !!q('[data-sl-save]') };
      location.hash = '#/smart/new'; await wait(500);
      out.newRoute = { away: !!q('[data-sl-away]'), save: !!q('[data-sl-save]') };
      out.posts = window.__calls.filter(function (c) { return /^(smart|smartHome|setSmartKept)/.test(c[0]); }).length;
      out.awayFits = fits();
      // the list with a rule on what the phone holds: decided here from the downloaded map
      location.hash = '#/smart'; await wait(700);
      var ph = out.cards.filter(function (c) { return /^(On the phone|Sur le téléphone)/.test(c.t); })[0];
      out.phoneCard = ph ? ph.n : null;
      q('[data-sl-card="' + ph.id + '"]').click(); await wait(700);
      out.phoneGrid = qa('.grid .acard .t').map(function (n) { return n.textContent; });
      location.hash = '#/smart'; await wait(600);
      var np = qa('[data-sl-card]').filter(function (c) { return /^Not on the phone/.test(c.querySelector('.t').textContent); })[0];
      np.click(); await wait(700);
      out.notPhoneGrid = qa('.grid .acard .t').map(function (n) { return n.textContent; });
"""

BODY_OFFLINE = r"""
      await wait(900);
      out.offlineClass = document.documentElement.classList.contains('offline');
      location.hash = '#/smart'; await wait(900);
      out.bar = text('.sl-offbar');
      out.cards = cards();
      var top = out.cards.filter(function (c) { return /^(Hi-Res)/.test(c.t); })[0];
      q('[data-sl-card="' + top.id + '"]').click(); await wait(800);
      out.listBar = text('.sl-offbar');
      out.grid = qa('.grid .acard .t').map(function (n) { return n.textContent; });
      out.homeSwitchDim = q('#sl-home').classList.contains('dim');
      window.__calls.length = 0;
      q('#sl-home').click(); await wait(300);
      out.homeCalls = calls('smartHome').length;
      location.hash = '#/home'; await wait(900);
      out.homeRows = qa('main .sec .sec-h h2').map(function (h) { return h.textContent; });
      out.homeRowCards = qa('[data-sl-home]').map(function (s) { return s.querySelectorAll('.acard').length; });
      out.fits = fits();
      location.hash = '#/smart'; await wait(600);
      var empty = out.cards.filter(function (c) { return /^Favoris/.test(c.t); })[0];
      q('[data-sl-card="' + empty.id + '"]').click(); await wait(700);
      out.emptyText = text('.grid .empty') || text('p.empty');
"""

BODY_WEB = r"""
      await wait(700);
      location.hash = '#/smart'; await wait(800);
      out.cards = cards().length;
      out.newBtn = !q('[data-sl-new]').disabled;
      q('[data-sl-card]').click(); await wait(600);
      out.switches = qa('.sl-opts [role=switch]').map(function (b) { return b.id; });
      location.hash = '#/smart/new'; await wait(600);
      out.fields = qa('[data-sl-f]')[0].options.length;
      out.hasDl = Array.prototype.some.call(qa('[data-sl-f]')[0].options, function (o) { return o.value === 'dl'; });
      out.keep = !!q('#sl-e-keep');
      out.fits = fits();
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


def reset(plays=True, phone_list=False):
    """A fresh server state for the page: the albums, some plays, favourites, Listen later, the ready-made lists."""
    data = tempfile.mkdtemp(prefix="smart-page-", dir=TR.TMP)
    S.SMART.path, S.SMART.lists, S.SMART.rev = os.path.join(data, "smart.json"), None, 0
    S.PLAYS.path, S.PLAYS.items = os.path.join(data, "plays.json"), None
    S.LIB.albums = json.loads(json.dumps(ALBUMS))
    S.FAVORITES.items = [IDS[0], IDS[1], IDS[6]]
    S.LATER.items = [{"album": IDS[5], "at": 1}]
    S.SMART_CACHE["key"] = None
    S.PLAYS.items = {IDS[1]: [12, NOW - 2 * DAY], IDS[2]: [3, NOW - 400 * DAY], IDS[0]: [2, NOW - 300 * DAY], IDS[4]: [30, NOW - 10 * DAY]} if plays else {}
    STATE.update(offline=False, calls=[])
    T.STATE.update(favs=[IDS[0]], pending={}, bridge=True, later=[], history=[])
    CFG.update(kept=[], dl=None)
    if phone_list:
        S.smart_save({"name": "On the phone", "match": "all", "rules": [{"f": "dl", "op": "yes"}, {"f": "genre", "op": "is", "v": "Rock"}], "sort": "title", "limit": 0})
        S.smart_save({"name": "Not on the phone", "match": "all", "rules": [{"f": "dl", "op": "no"}], "sort": "title", "limit": 3})


@unittest.skipUnless(T.CHROME and os.path.exists(T.CHROME), "no headless Chromium")
class SmartListsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = (S.SMART.path, S.SMART.lists, S.PLAYS.path, S.PLAYS.items, dict(S.LIB.albums), list(S.FAVORITES.items or []), list(S.LATER.items or []))
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        reset()
        cls.home = run(cls.httpd, BODY_HOME, lang="en")
        cls.home_calls = list(STATE["calls"])
        reset()
        cls.home_fr = run(cls.httpd, BODY_HOME, lang="fr")
        reset(phone_list=True)
        CFG["dl"] = {"tracks": {IDS[1]: {"f:1": "manual"}, IDS[9]: {"f:1": "manual"}, IDS[2]: {"f:1": "smart"}},
                     "albums": {IDS[1]: {"origin": "manual", "n": 8, "bytes": 1}, IDS[9]: {"origin": "manual", "n": 8, "bytes": 1}, IDS[2]: {"origin": "smart", "n": 8, "bytes": 1}}}
        cls.away = run(cls.httpd, BODY_AWAY, query="", lang="en")
        reset(phone_list=True)
        CFG["dl"] = {"tracks": {IDS[1]: {"f:1": "manual"}, IDS[3]: {"f:1": "manual"}, IDS[8]: {"f:1": "manual"}},
                     "albums": {IDS[1]: {"origin": "manual", "n": 8, "bytes": 1}, IDS[3]: {"origin": "manual", "n": 8, "bytes": 1}, IDS[8]: {"origin": "manual", "n": 8, "bytes": 1}}}
        STATE["offline"] = True
        cls.offline = run(cls.httpd, BODY_OFFLINE, query="", lang="fr")
        reset()
        cls.web = run(cls.httpd, BODY_WEB, ua=WEB_UA, query="?home")
        reset()
        cls.wide = run(cls.httpd, BODY_WEB.replace("q('[data-sl-card]').click(); await wait(600);", "").replace("out.switches = qa('.sl-opts [role=switch]').map(function (b) { return b.id; });", "").replace("location.hash = '#/smart/new'; await wait(600);", "location.hash = '#/smart/new'; await wait(900); out.shot = 1;"), width=1200, ua=WEB_UA, query="?home")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        (S.SMART.path, S.SMART.lists, S.PLAYS.path, S.PLAYS.items, S.LIB.albums, S.FAVORITES.items, S.LATER.items) = cls.saved
        S.SMART_CACHE["key"] = None

    def test_no_script_error(self):
        for r in (self.home, self.home_fr, self.away, self.offline, self.web, self.wide):
            self.assertNotIn("error", r)

    # ------------------------------------------------------------ the Library tab
    def test_the_tab_lists_the_cards(self):
        h = self.home
        self.assertIn(h["pills"][-1], ("Smart lists", "Smart lists8"))      # the count comes with the first answer
        self.assertEqual(h["pillsAfter"][-1], "Smart lists8")
        self.assertIn("update themselves", h["lead"])
        self.assertEqual(h["count"], "8 LISTS" if h["count"].isupper() else "8 lists")
        self.assertEqual([c["t"] for c in h["cards"]], ["Never played", "Added this month", "Hi-Res", "Multichannel", "Favourites not played for 6 months", "Most played", "High DR (≥ 12)", "The 70s"])
        by = {c["t"]: c for c in h["cards"]}
        self.assertEqual(by["Hi-Res"]["n"], "3 albums")                                              # the two SACDs and Tubular Bells
        self.assertEqual(by["Hi-Res"]["r"], "Hi-Res")
        self.assertEqual(by["Multichannel"]["n"], "2 albums")
        self.assertEqual(by["Never played"]["n"], "8 albums")                                        # 12 albums, 4 with plays
        self.assertEqual(by["Most played"]["r"], "Plays ≥ 1 · 25 max.")
        self.assertEqual(by["Favourites not played for 6 months"]["r"], "Favourite + Not played for 6 months")
        self.assertEqual(by["Favourites not played for 6 months"]["n"], "2 albums")                  # Kind of Blue (300 days) and Goldberg (never); Dark Side played 2 days ago
        self.assertEqual(by["Added this month"]["n"], "3 albums")
        self.assertEqual(by["The 70s"]["r"], "1970s")
        self.assertEqual(by["High DR (≥ 12)"]["r"], "DR ≥ 12")
        self.assertEqual(by["High DR (≥ 12)"]["n"], "8 albums")
        self.assertEqual(by["Never played"]["tags"], 1)                                              # shown on the home page
        self.assertEqual(by["Hi-Res"]["tags"], 0)
        self.assertEqual(by["Hi-Res"]["covers"], 3)                                                  # one mosaic cell per album (the test library has no pictures, so colour only)
        self.assertTrue(h["newCard"])
        self.assertFalse(h["newBtn"]["disabled"])
        self.assertFalse(h["noteAway"])
        self.assertTrue(h["fits"])

    def test_french_names_and_wording(self):
        h = self.home_fr
        self.assertIn(h["pills"][-1], ("Listes intelligentes", "Listes intelligentes8"))
        self.assertEqual([c["t"] for c in h["cards"]][:3], ["Jamais écoutés", "Ajoutés ce mois-ci", "Hi-Res"])
        by = {c["t"]: c for c in h["cards"]}
        self.assertEqual(by["Favoris pas écoutés depuis 6 mois"]["r"], "Favori + Pas écouté depuis 6 mois")
        self.assertEqual(by["Les plus écoutés"]["r"], "Écoutes ≥ 1 · 25 max.")
        self.assertEqual(by["Années 70"]["r"], "Années 70")
        self.assertEqual(by["Hi-Res"]["n"], "3 albums")
        self.assertEqual(self.home_fr["newBtn"]["text"], "Nouvelle liste")
        self.assertEqual(self.home_fr["pillsAfter"][-1], "Listes intelligentes8")

    # ------------------------------------------------------------ one list
    def test_one_list(self):
        h = self.home
        self.assertEqual(h["hash"][:8], "#/smart/")
        self.assertEqual(h["h1"], "Hi-Res")
        self.assertTrue(h["meta"].startswith("3 albums · up to date · sorted by artist"), h["meta"])
        self.assertEqual(h["eyebrow"], "Smart list")
        self.assertEqual(h["chips"], ["Hi-Res"])
        self.assertEqual(h["actions"], {"play": True, "shuffle": True, "edit": True})
        self.assertEqual(h["switches"], ["sl-home:false"])                                           # no phone: no "Keep downloaded"
        self.assertEqual(h["mosaic"], 4)
        self.assertEqual(sorted(h["grid"]), sorted(["Dark Side", "Goldberg", "Tubular Bells"]))
        self.assertEqual(h["sortOptions"], ["added", "last", "lastold", "plays", "artist", "title", "year", "dr", "rand"])
        self.assertEqual(h["sortValue"], "artist")
        self.assertEqual(h["sortedByDr"], ["Goldberg", "Dark Side", "Tubular Bells"])                # the view's own sort: DR 15.0, 14.1, 13.9
        self.assertEqual(h["thirdDr"], {"t": "Goldberg", "x": "DR 15"})
        self.assertTrue(h["oneFits"])
        self.assertFalse(h["help"])                                                                  # at home: nothing to say about editing

    def test_the_third_line_is_what_the_list_is_about(self):
        # sorted by artist and filtered on hi-res: no value to show
        self.assertIsNone(self.home["third"]["x"])

    def test_home_switch_goes_to_the_server_and_the_row_appears(self):
        h = self.home
        self.assertEqual(h["homeSwitch"], "true")
        self.assertEqual(h["toast"], "Added to the home page")
        self.assertIn(("/api/smart/home", {"id": next(c["id"] for c in h["cards"] if c["t"] == "Hi-Res"), "on": True}), self.home_calls)
        rows = h["homeRows"]
        self.assertEqual(rows[:5], ["Recently played", "Never played", "Added this month", "Hi-Res", "Listen later"])
        self.assertEqual(h["homeTag"], "3 albums")
        self.assertEqual(h["homeShelf"], 3)
        self.assertTrue(h["homeFits"])

    # ------------------------------------------------------------ the editor
    def test_editor_and_live_preview(self):
        h = self.home
        self.assertEqual(h["edTitle"], "Modify the list")
        self.assertEqual(h["edName"], "Hi-Res")                                                      # a ready-made list shows its name; saving makes it its own
        self.assertEqual(h["edRules"], 1)
        self.assertFalse(h["edHasDl"])
        self.assertFalse(h["edKeep"])
        self.assertEqual(h["edHome"], "true")
        self.assertIn("3", h["edPrev"])
        self.assertEqual(h["rulesAfterAdd"], 3)
        self.assertEqual(h["rule1"]["field"], "genre")
        self.assertEqual(h["rule1"]["ops"], ["is", "not"])
        self.assertTrue(h["prevAfter"].startswith("2"), h["prevAfter"])                              # Hi-Res and Rock: Dark Side, Tubular Bells
        self.assertEqual(h["prevCovers"], 2)
        self.assertEqual(h["joiner"], "or")
        self.assertEqual(h["prevAny"], "9")                                                          # Hi-Res or Rock or the 1970s: 9 of the 12
        self.assertEqual(h["rulesAfterRemove"], 1)
        self.assertTrue(h["edFits"] and h["edFits2"])

    def test_preview_is_debounced(self):
        previews = [c for c in self.home_calls if c[0] == "/api/smart/preview"]
        self.assertTrue(previews)
        # the page asked for: the first draw, then one per settled change (a rule's field and value change fast together)
        self.assertLess(len(previews), 14)
        sent = previews[-1][1]["list"]
        self.assertEqual(set(sent), {"name", "match", "rules", "sort", "limit", "home"})

    def test_saving_sends_a_clean_list(self):
        saves = [c for c in self.home_calls if c[0] == "/api/smart/save"]
        self.assertGreaterEqual(len(saves), 2)
        first = saves[0][1]
        self.assertEqual(first["list"]["name"], "Mon  Hi-Res")                                       # trimmed by the page, the spaces folded by the server
        self.assertEqual((first["list"]["limit"], first["list"]["sort"], first["list"]["match"]), (10, "title", "any"))
        self.assertEqual(first["list"]["rules"], [{"f": "hires", "op": "yes"}])
        self.assertTrue(first["list"]["home"] is False)                                              # switched off in the editor
        self.assertEqual(first["id"], next(c["id"] for c in self.home["cards"] if c["t"] == "Hi-Res"))
        self.assertEqual(self.home["afterSave"], "#/smart/" + first["id"])
        self.assertEqual(self.home["savedH1"], "Mon Hi-Res")
        self.assertTrue(self.home["savedMeta"].startswith("3 albums"), self.home["savedMeta"])
        self.assertIn("10 at most", self.home["savedMeta"])

    def test_new_list_defaults_save_and_delete(self):
        h = self.home
        self.assertEqual((h["newTitle"], h["newRules"], h["newDel"]), ("New list", 2, False))
        self.assertTrue(h["newPrev"])
        self.assertEqual(h["newH1"], "Genre : Rock + DR ≥ 12")                                       # no name given: the rules are the name
        self.assertEqual(h["afterDel"], "#/library")
        self.assertEqual(h["cardsAfterDel"], 8)

    def test_a_server_refusal_is_shown_and_nothing_is_lost(self):
        h = self.home
        self.assertTrue(h["errPrev"])
        self.assertEqual(h["errToast"], "A rule is incomplete or not valid.")
        self.assertTrue(h["errStays"].endswith("/smart/new"))

    # ------------------------------------------------------------ away from home
    def test_away_editing_is_disabled_but_listening_and_the_switches_stay(self):
        a = self.away
        self.assertEqual(a["tabSelected"], "true")
        self.assertTrue(a["newBtn"]["disabled"])
        self.assertEqual(a["newBtn"]["title"], "At home")
        self.assertEqual(a["noteAway"], "Lists are created and changed at home.")
        self.assertNotIn("Multichannel", [c["t"] for c in a["cards"]])                       # the phone plays stereo only: no multichannel list
        self.assertIn("Hi-Res", [c["t"] for c in a["cards"]])                                  # the others stay
        self.assertFalse(a["newCard"])
        self.assertTrue(a["edit"]["disabled"])
        self.assertEqual(a["edit"]["help"], "Editable at home.")
        self.assertTrue(a["play"])
        self.assertEqual(a["switches"], ["sl-keep:false", "sl-home:false"])
        self.assertEqual((a["editRoute"]["away"], a["editRoute"]["fields"], a["editRoute"]["save"]), (True, 0, False))
        self.assertTrue(a["editRoute"]["text"].startswith("Smart lists are created and changed at home."))
        self.assertTrue(a["editRoute"]["text"].endswith("Here you can listen to them, keep them downloaded and show them on the home page."))
        self.assertEqual(a["newRoute"], {"away": True, "save": False})
        self.assertEqual(a["posts"], 2)                                                              # the keep and home toggles only
        self.assertTrue(a["fits"] and a["awayFits"])

    def test_away_the_toggles_use_the_app(self):
        a = self.away
        top = next(c["id"] for c in a["cards"] if c["t"] == "Most played")
        self.assertEqual(a["keepCalls"], [["setSmartKept", top, True]])
        self.assertEqual(a["keepAfter"], "true")
        self.assertIn("On this phone · 4 albums", a["keepHint"])
        self.assertEqual(a["homeCalls"], [["smartHome", top, True]])
        self.assertEqual(a["homeAfter"], "true")
        self.assertIn("Most played", a["homeRows"])                                                  # the pending choice is laid over the server's list
        self.assertEqual(a["homeRows"].index("Most played"), a["homeRows"].index("Recently played") + 3)   # after the two preset rows

    def test_away_the_phone_rule_is_decided_on_the_phone(self):
        a = self.away
        self.assertEqual(a["phoneGrid"], ["Abbey Road", "Dark Side", "Tubular Bells"])               # Rock and held by the phone (one of them as a smart download), by title
        self.assertEqual(a["phoneCard"], "3 albums")
        self.assertEqual(a["notPhoneGrid"], ["Bitches Brew", "Blue Train", "Goldberg"])             # not held, by title, then the limit of 3 (the page finishes the job)

    # ------------------------------------------------------------ offline
    def test_offline_shows_only_the_downloaded_members(self):
        o = self.offline
        self.assertTrue(o["offlineClass"])
        self.assertEqual(o["bar"], "Hors ligne : chaque liste montre ses albums téléchargés.")
        by = {c["t"]: c for c in o["cards"]}
        self.assertEqual(by["Hi-Res"]["n"], "1 sur 3 albums")                                        # of the three, the phone holds Dark Side
        self.assertEqual(by["Jamais écoutés"]["n"], "2 sur 8 albums")                                # Blue Train and Rumours were never played
        self.assertEqual(by["Hi-Res"]["covers"], 1)                                                  # the mosaic shows the downloaded member only
        self.assertEqual(o["grid"], ["Dark Side"])
        self.assertEqual(o["listBar"], "Hors ligne : 1 albums téléchargés sur 3.")
        self.assertTrue(o["homeSwitchDim"])
        self.assertEqual(o["homeCalls"], 0)                                                          # "Show on the home page" is off while offline
        self.assertEqual(o["homeRows"][:3], ["Téléchargés", "Jamais écoutés", "Ajoutés ce mois-ci"])
        self.assertEqual(o["homeRowCards"], [2, 1])                                                  # the downloaded members only
        self.assertEqual(o["emptyText"], "Aucun album de cette liste n’est téléchargé.")
        self.assertTrue(o["fits"])

    # ------------------------------------------------------------ a plain browser, a wide screen
    def test_plain_browser_has_nothing_for_the_phone(self):
        w = self.web
        self.assertEqual(w["cards"], 8)
        self.assertTrue(w["newBtn"])
        self.assertEqual(w["switches"], ["sl-home"])
        self.assertFalse(w["hasDl"])
        self.assertFalse(w["keep"])
        self.assertEqual(w["fields"], 13)
        self.assertTrue(w["fits"])

    def test_wide_screen(self):
        self.assertEqual(self.wide["fields"], 13)
        self.assertTrue(self.wide["fits"])


if __name__ == "__main__":
    unittest.main()
