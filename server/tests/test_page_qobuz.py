"""The Qobuz tab of the page (read only), in a headless browser against a fake server: the tab exists only when
/api/qobuz/status says connected (no 'enable' setting), the Qobuz settings section is always there (token pasted,
validated, disconnect, quality), home / search / album (quality badges, credits) / artist / favourites / purchases,
and nothing of Qobuz away from home. No network, no real token.
Skipped without a headless Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 test_page_qobuz.py   (from server/tests)"""
import http.server
import json
import os
import threading
import unittest
import urllib.parse

import test_page_remote as T
import test_page_settings as P

COVER = "/api/qobuz/cover/abcdef1234567?s=320"
ALB = {"id": "abc123", "title": "Harbour Lights", "artist": "The Quiet Meridian", "artistId": 42, "year": 2019, "quality": "hires",
       "format": {"bits": 24, "rate": 96000}, "cover": COVER, "tracks": 2, "duration": 400, "type": "album"}
CD = dict(ALB, id="cd1", title="Plain Disc", quality="lossless", format={"bits": 16, "rate": 44100})
MP = dict(ALB, id="mp1", title="Old Rip", quality="high", format=None)
DETAIL = dict(ALB, cover600=COVER, label="Blue Door", genre="Jazz", upc="0123456789012", description="A quiet record.", awards=["Diapason d'or"],
              booklet=True, copyright="(c) test", media=1,
              items=[{"n": 1, "id": 1001, "title": "Opening", "duration": 200, "quality": "hires", "volume": 1, "artist": "The Quiet Meridian", "available": True,
                      "preview": False, "explicit": False, "credits": [{"name": "Ann Lee", "roles": ["Piano"]}]},
                     {"n": 2, "id": 1002, "title": "Preview only", "duration": 200, "quality": "lossless", "volume": 1, "artist": "The Quiet Meridian",
                      "available": True, "preview": True, "explicit": False, "credits": []}])
TRACK = {"id": 1001, "title": "Opening", "artist": "The Quiet Meridian", "album": "Harbour Lights", "albumId": "abc123", "duration": 200, "quality": "hires", "cover": COVER}
PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5f645a60000000049454e44ae426082")
PLAYLIST = {"id": "777", "title": "Christmas Jazz", "tracks": 105, "duration": 23584, "cover": COVER, "creator": "Qobuz", "tags": [{"slug": "advent", "name": "Christmas"}]}
ARTIST1 = {"id": 10118, "name": "Herbie Hancock", "picture": None, "albums": 1327}
ARTIST2 = {"id": 6251, "name": "Chick Corea", "picture": COVER, "albums": 1}
REL = dict(ALB, id="rel1", title="Fresh Release", date="2026-12-11")
SHELVES = {
    "home": [{"key": "new", "kind": "albums", "more": "new", "items": [ALB, CD, MP]},
             {"key": "playlists", "kind": "playlists", "more": "playlists", "items": [PLAYLIST]},
             {"key": "ideal", "kind": "albums", "more": "ideal", "items": [CD]},
             {"key": "tags", "kind": "tags", "items": [{"slug": "advent", "name": "Christmas"}, {"slug": "jazz", "name": "Jazz"}]}],
    "releases": [{"key": "releases", "kind": "albums", "items": [REL]}],
    "follow": [{"key": "follow", "kind": "artists", "items": [ARTIST1, ARTIST2]}],
    "picks": [{"key": "aotw", "kind": "feature", "more": "aotw", "items": [dict(ALB, awards=["Album of the week"]), CD]},
              {"key": "qobuzissims", "kind": "albums", "more": "qobuzissims", "items": [CD]},
              {"key": "top", "kind": "albums", "more": "top", "items": [MP]}],
    "foryou": [{"key": "mix", "kind": "mix", "items": [{"seeds": [{"id": 10118, "name": "Herbie Hancock", "picture": None}, {"id": 6251, "name": "Chick Corea", "picture": None}]}]},
               {"key": "listened", "kind": "albums", "items": [CD]},
               {"key": "because1", "kind": "albums", "seed": {"id": 6251, "name": "Chick Corea", "picture": None}, "items": [CD, MP]},
               {"key": "similar1", "kind": "artists", "more": "similar:10118", "seed": {"id": 10118, "name": "Herbie Hancock", "picture": None}, "items": [ARTIST2]},
               {"key": "favs", "kind": "albums", "href": "#/qobuz/favorites/albums", "items": [ALB]},
               {"key": "because2", "kind": "albums", "seed": {"id": 1, "name": "Third Artist", "picture": None}, "items": [MP]}]}
ST = {"connected": False}
CALLS = []
PLAYS = []
FAVS = []
TR2 = dict(TRACK, id=1002, title="Second", n=2, artistId=42)
NOWST = {}      # a Qobuz album playing, when set: what /api/status answers


def answer(path, query):
    if path == "/api/qobuz/status":
        return dict(ST)
    if not ST["connected"]:
        return 401, {"error": "qobuz_not_connected"}
    if path == "/api/qobuz/home":
        return {"rows": [{"key": "album-of-the-week", "items": [ALB]}, {"key": "qobuzissims", "items": [CD]}, {"key": "new-releases", "items": [MP, ALB]}]}
    if path.startswith("/api/qobuz/shelves/"):
        return {"shelves": SHELVES[path.rsplit("/", 1)[1]]}
    if path.startswith("/api/qobuz/more/"):
        key = urllib.parse.unquote(path.rsplit("/", 1)[1])
        off = int((urllib.parse.parse_qs(query).get("offset") or ["0"])[0])
        if key == "playlists":
            return {"kind": "playlists", "items": [PLAYLIST], "total": 1}
        if key.startswith("similar:"):
            return {"kind": "artists", "items": [ARTIST1, ARTIST2], "total": 2}
        return {"kind": "albums", "items": [ALB, CD, MP][off:off + 2], "total": 3}
    if path == "/api/qobuz/search":
        return {"albums": [ALB], "tracks": [TRACK], "artists": [{"id": 42, "name": "The Quiet Meridian", "picture": None}], "playlists": []}
    if path == "/api/qobuz/album/abc123":
        return DETAIL
    if path == "/api/qobuz/artist/42":
        return {"id": 42, "name": "The Quiet Meridian", "picture": None, "bio": "A band.", "top": [TRACK], "similar": [{"id": 43, "name": "Other Band", "picture": None}]}
    if path == "/api/qobuz/artist/43":
        return {"id": 43, "name": "Popular Band", "picture": None, "bio": "", "similar": [],
                "top": [dict(TRACK, id=2001), dict(TRACK, id=2002, title="Gone", available=False), dict(TRACK, id=2003, title="Preview", preview=True), dict(TRACK, id=2004)]
                + [dict(TRACK, id=2010 + k, title="More %d" % k) for k in range(4)]}
    if path == "/api/qobuz/playlist/777":
        return {"id": "777", "title": "Christmas Jazz", "tracks": 2, "duration": 400, "cover": COVER, "creator": "Qobuz", "items": [dict(TRACK, id=3001), dict(TRACK, id=3002)]}
    if path == "/api/qobuz/favorite-ids":
        return {"album": ["abc123"], "track": [2001, 1001, 3002], "artist": []}
    if path == "/api/qobuz/favorites":
        return {"items": [ALB, CD], "total": 2}
    if path == "/api/qobuz/purchases":
        return {"items": [CD], "total": 1}
    return 404, {"error": "not_found"}


class H(P.H):
    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/status" and NOWST:
            return self._json(200, NOWST)
        if u.path == "/api/queue" and NOWST:
            its = [{"uid": "m%d" % i, "source": "qobuz", "ids": {"track": t["id"]}, "title": t["title"], "artist": t["artist"], "album": t["album"],
                    "albumId": t["albumId"], "cover": COVER, "duration": 200, "format": None, "state": "cached"} for i, t in enumerate(NOWST["now"]["queue"])]
            return self._json(200, {"version": 1, "index": 0, "count": 2, "remaining": 400, "from": 0, "mode": "queue", "items": its, "player": "pi"})
        if u.path.startswith("/api/qobuz/") and not u.path.startswith("/api/qobuz/cover/"):
            CALLS.append(self.path)
            a = answer(u.path, u.query)
            return self._json(*(a if isinstance(a, tuple) else (200, a)))
        if u.path.startswith("/api/qobuz/cover/"):
            body = PNG
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        return super().do_GET()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        CALLS.append("POST " + self.path + " " + json.dumps(sorted(body)))
        if self.path == "/api/qobuz/login":
            if body.get("token") == "tok-refused-1234":
                return self._json(401, {"error": "qobuz_bad_token"})
            ST.update(connected=True, user="Test Listener", signed=False, pausedFor=0, quality="hires")
            return self._json(200, dict(ST))
        if self.path == "/api/qobuz/logout":
            ST.clear(); ST.update(connected=False)
            return self._json(200, dict(ST))
        if self.path == "/api/qobuz/favorite":
            FAVS.append(body)
            return self._json(200, {"ok": True, "kind": body["kind"], "id": body["id"], "favorite": bool(body["on"])})
        if self.path == "/api/qobuz/play":
            PLAYS.append(body)
            return self._json(200, {"ok": True, "mode": "pi", "start": 0})
        self._json(404, {"error": "not_found"})


BODY_OFF = r"""
      await wait(800);
      out.tabsOff = qa('#tabbar a').map(function (a) { return a.getAttribute('data-nav'); });
      out.sideOff = qa('#sidebar a').map(function (a) { return a.getAttribute('data-nav'); });
      location.hash = '#/qobuz'; await wait(600);
      out.gate = text('#main') ;
      out.gateLink = (q('#main a.btn') || {}).hash || null;
      // the settings section is there although nothing is connected; refused token, then accepted
      location.hash = '#/settings/qobuz'; await wait(800);
      out.sec = vis('#s-qobuz'); out.tokenField = vis('#s-qb-token'); out.appField = vis('#s-qb-app'); out.quality = q('#s-qb-quality').value;
      out.qualityOptions = qa('#s-qb-quality option').length;
      out.help = text('#s-qobuz .help'); out.appears = text('#s-qb-account .help');
      out.noEnable = !q('#s-qb-on');
      q('#s-qb-token').value = 'tok-refused-1234'; q('#s-qb-app').value = '123456789';
      q('#s-qb-validate').click(); await wait(600);
      out.refused = text('#s-qb-app-result'); out.tabAfterRefuse = !!q('#tabbar a[data-nav="qobuz"]');
      q('#s-qb-token').value = 'tok-good-1234567'; q('#s-qb-validate').click(); await wait(800);
      out.connectedText = text('#s-qb-state'); out.tabAfterLogin = !!q('#tabbar a[data-nav="qobuz"]');
      out.tokenKept = !q('#s-qb-token');
      out.summaryNoSecret = !qa('input').some(function (i) { return i.value === 'tok-good-1234567'; });
      q('#s-qb-logout').click(); await wait(300);
      out.confirmShown = !!q('#action-bar');
      q('#action-bar .btn.primary').click(); await wait(600);
      out.tabAfterLogout = !!q('#tabbar a[data-nav="qobuz"]'); out.afterLogout = text('#s-qb-account .help'); out.tokenBack = vis('#s-qb-token');
"""

BODY_SEARCH = r"""
      await wait(1000);
      location.hash = '#/search'; await wait(600);
      out.chips = qa('.chips-row button, .chips-row a').map(function (b) { return b.textContent.trim(); });
      out.hint = text('#main .note');
      var i = q('#q'); i.value = 'quiet'; i.dispatchEvent(new Event('input')); await wait(1200);
      out.groups = qa('.group-h').map(function (n) { return n.textContent; });
      out.qbCards = qa('#main a.acard[href^="#/qobuz/album/"]').length;
      var chip = qa('.chips-row button, .chips-row a').filter(function (b) { return b.textContent.trim() === 'Qobuz'; })[0];
      if (chip) { chip.click(); await wait(800); }
      out.onlyGroups = qa('.group-h').map(function (n) { return n.textContent; });
      out.onlyCards = qa('#main a.acard[href^="#/qobuz/album/"]').length;
      out.link = (q('.svc-link a') || {}).hash; out.linkText = text('.svc-link a');
      out.order = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      q('.svc-link a').click(); await wait(900);
      out.inTab = location.hash; out.tabTitle = text('#main h1'); out.carried = q('#qb-q').value;
      location.hash = '#/qobuz'; await wait(900);
      qa('#main .hello-row .icon-btn')[0].click(); await wait(700);
      var qi = q('#qb-q'); qi.value = ''; qi.dispatchEvent(new Event('input', { bubbles: true })); await wait(700);
      out.headerBtn = location.hash; out.emptyLinks = qa('#main .td-lrow').map(function (n) { return n.getAttribute('href'); });
      location.hash = '#/search'; await wait(500);
      var gq = q('#q'); gq.value = ''; gq.dispatchEvent(new Event('input')); await wait(400);
      qa('.chips-row button').filter(function (b) { return b.textContent.trim() === 'Qobuz'; })[0].click(); await wait(700);
      out.emptyChip = location.hash;
"""

BODY_MENUS = r"""
      await wait(1000);
      var acts = function () { return qa('.sheet .sheet-it').map(function (b) { return b.getAttribute('data-act'); }); };
      location.hash = '#/qobuz/artist/42'; await wait(1000);
      q('#main .lrow .row-more').click(); await wait(400);
      out.trackMenu = acts();
      q('.sheet-it[data-act="end"]').click(); await wait(600);
      location.hash = '#/qobuz'; await wait(1000);
      var card = q('#main a.acard');
      card.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 20, clientY: 20 })); await wait(500);
      out.cardMenu = acts();
      q('.sheet-it[data-act="fav"]') && q('.sheet-it[data-act="fav"]').click(); await wait(500);
      location.hash = '#/qobuz/album/abc123'; await wait(1000);
      var h = q('[data-qbfav="album:abc123"]');
      out.heartBefore = h.getAttribute('aria-pressed');
      h.click(); await wait(600);
      out.heartAfter = h.getAttribute('aria-pressed');
      location.hash = '#/qobuz/artist/42'; await wait(1000);
      var ah = q('[data-qbfav="artist:42"]');
      out.artistHeart = ah ? ah.getAttribute('aria-pressed') : null;
"""

BODY_NOW = r"""
      await wait(1200);
      location.hash = '#/now'; await wait(1200);
      var im = q('.np-wrap .cv img');
      out.nowCover = im ? im.getAttribute('src') : null;
      out.nowTitle = text('.np-wrap h1') || text('#now-title');
      out.nowSub = qa('.np-wrap a').map(function (a) { return a.getAttribute('href'); });
      out.rows = qa('.trow').length;
      qa('.trow')[1].click(); await wait(500);
      location.hash = '#/queue'; await wait(1500);
      out.rowCovers = qa('#main .cv img').map(function (i) { return i.getAttribute('src'); });
"""

BODY_ON = r"""
      await wait(800);
      out.tabs = qa('#tabbar a').map(function (a) { return a.getAttribute('data-nav'); });
      out.sideFav = !!q('#sidebar a[data-nav="qobuz-fav"]');
      location.hash = '#/qobuz'; await wait(900);
      out.homeH1 = text('#main h1');
      out.rows = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      out.pills = qa('#main .pill').map(function (n) { return n.textContent; });
      out.cards = qa('#main .acard').length;
      out.badges = qa('#main .acard .badge').map(function (n) { return n.textContent; });
      out.cardHref = q('#main .acard').getAttribute('href');
      var im = q('#main .acard img'); out.coverSrc = im ? im.getAttribute('src') : null;
      out.fits = document.documentElement.scrollWidth <= window.innerWidth;
      location.hash = '#/qobuz/album/abc123'; await wait(900);
      out.albumTitle = text('.a-title'); out.albumArtist = (q('.a-artist') || {}).hash;
      out.specs = qa('.a-hero .specs .chip').map(function (n) { return n.textContent; });
      out.tracks = qa('.trow').length;
      out.previewNote = text('.trow:nth-of-type(2) .tt2') || qa('.trow')[1].textContent;
      qa('.trow')[0].click(); await wait(200);
      out.credits = text('dl.facts');
      out.facts = qa('.album-grid .col > section:not(.tracks) dl.facts dt').map(function (n) { return n.textContent; });
      out.playBtnEnabled = !!q('.play-btn') && !q('.play-btn').disabled;
      q('.play-btn').click(); await wait(300);
      location.hash = '#/qobuz/artist/42'; await wait(900);
      out.artistName = text('.p-name'); out.artistTop = qa('#main .lrow').length; out.similar = qa('#main .pcard').length;
      location.hash = '#/qobuz/favorites/albums'; await wait(900);
      out.favPills = qa('#main .pill').map(function (n) { return n.textContent; });
      out.favAlbums = qa('#main .acard').length;
      qa('#main .fchip')[0].click(); await wait(200);
      out.favHires = qa('#main .acard').length;
      location.hash = '#/qobuz/purchases/albums'; await wait(900);
      out.buyPills = qa('#main .pill').map(function (n) { return n.textContent; }); out.buyAlbums = qa('#main .acard').length;
      location.hash = '#/qobuz/search'; await wait(600);
      var inp = q('#qb-q'); inp.value = 'quiet'; inp.dispatchEvent(new Event('input', { bubbles: true })); await wait(1200);
      out.searchSecs = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      location.hash = '#/qobuz/album/..%2Fx'; await wait(500);
      out.badId = text('#main .empty');
      location.hash = '#/settings/qobuz'; await wait(800);
      out.connectedSettings = text('#s-qb-state');
"""

BODY_VIEWS = r"""
      await wait(800);
      var rows = function () { return qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; }); };
      location.hash = '#/qobuz'; await wait(1300);
      out.home = rows();
      out.tiles = qa('#main .qb-tile').map(function (n) { return n.textContent + '|' + n.getAttribute('href'); });
      out.tag = text('#main .acard .qb-tag');
      out.relBadge = text('[data-shelf="releases"] .rel');
      out.followBtns = qa('[data-shelf="follow"] .qb-follow').map(function (b) { return b.textContent; });
      out.roundPics = qa('[data-shelf="follow"] .pp').length;
      out.seeAll = qa('#main .sec-h a.more').map(function (a) { return a.getAttribute('href'); });
      out.fits = document.documentElement.scrollWidth <= window.innerWidth;
      var fb = q('[data-shelf="follow"] .qb-follow'); fb.click(); await wait(600);
      out.followedAfter = [fb.textContent, fb.getAttribute('aria-pressed')];
      fb.click(); await wait(600);
      out.followedBack = fb.textContent;
      qa('#main .pill')[1].click(); await wait(1300);
      out.picksHash = location.hash; out.picks = rows();
      out.feature = text('#main .qb-feature h3'); out.featureChips = qa('#main .qb-feature .chip').map(function (n) { return n.textContent; });
      out.featureBtn = text('#main .qb-feature .play-btn');
      q('#main .qb-feature .play-btn').click(); await wait(300);
      qa('#main .pill')[2].click(); await wait(1300);
      out.foryouHash = location.hash; out.foryou = rows();
      out.mixChips = qa('[data-shelf="mix"] .chip').map(function (n) { return n.textContent; });
      out.favsAll = (q('[data-shelf="favs"] a.more') || {}).getAttribute('href');
      out.mixPlay = text('#qb-mix-play');
      q('#qb-mix-play').click(); await wait(300);
      out.pillSel = qa('#main .pill').map(function (n) { return n.getAttribute('aria-selected'); });
      location.hash = '#/qobuz/more/new'; await wait(900);
      out.moreTitle = text('#main h1'); out.moreCards = qa('#main .acard').length; out.moreBtn = text('#main .more-row .btn');
      q('#main .more-row .btn').click(); await wait(700);
      out.moreCards2 = qa('#main .acard').length; out.moreBtn2 = !!q('#main .more-row .btn');
      location.hash = '#/qobuz/more/playlists/advent'; await wait(900);
      out.tagTitle = text('#main h1'); out.tagCards = qa('#main .acard').length;
      location.hash = '#/qobuz/more/similar%3A10118'; await wait(900);
      out.simCards = qa('#main .pcard').length;
"""

BODY_PLAYTOP = r"""
      await wait(900);
      location.hash = '#/qobuz/artist/43'; await wait(1000);
      out.topBtn = text('#qb-play-top'); out.topOrder = qa('#main .actions > *').map(function (n) { return n.id || n.className; });
      out.rows = qa('#main .lrow').length;
      q('#qb-play-top').click(); await wait(400);
      location.hash = '#/qobuz/playlist/777'; await wait(1000);
      out.plShuffle = !!q('#main .actions .round[aria-label="Shuffle play"]');
      q('#main .actions .round[aria-label="Shuffle play"]').click(); await wait(400);
      q('#main .play-btn').click(); await wait(400);
      location.hash = '#/qobuz/album/abc123'; await wait(1000);
      q('.a-hero .actions .round[aria-label="Shuffle play"]').click(); await wait(400);
"""

BODY_HEARTS = r"""
      await wait(900);
      location.hash = '#/qobuz/artist/43'; await wait(1100);
      var vis2 = function (sel) { return qa(sel).filter(function (n) { return !n.hidden; }).length; };
      out.artistRows = qa('#main .lrow').length;
      out.artistHearts = vis2('#main .lrow .qb-fh');
      out.heartRow = qa('#main .lrow').map(function (r) { return !!r.querySelector('.qb-fh:not([hidden])'); });
      out.seeAll = text('#main .sec-h .more');
      q('#main .sec-h .more').click(); await wait(1000);
      out.allHash = location.hash; out.allRows = qa('#main .lrow').length; out.allTitle = text('#main h1');
      out.allPlay = text('#qb-play-top');
      q('#qb-play-top').click(); await wait(300);
      out.allHearts = vis2('#main .lrow .qb-fh');
      var first = qa('#main .lrow')[0];
      first.querySelector('.row-more').click(); await wait(400);
      out.menu = qa('.sheet .sheet-it').map(function (b) { return b.getAttribute('data-act'); });
      q('.sheet-it[data-act="fav"]').click(); await wait(600);
      out.afterToggle = vis2('#main .lrow .qb-fh');
      location.hash = '#/qobuz/album/abc123'; await wait(1000);
      out.albumHearts = vis2('#main .trow .qb-fh');
      location.hash = '#/qobuz/playlist/777'; await wait(1000);
      out.plHearts = qa('#main .lrow').map(function (r) { return !!r.querySelector('.qb-fh:not([hidden])'); });
"""

BODY_RADIO = r"""
      await wait(800);
      var acts = function () { return qa('.sheet .sheet-it').map(function (b) { return b.getAttribute('data-act'); }); };
      // the artist page: a radio button, and a radio in the menu of each top track
      location.hash = '#/qobuz/artist/42'; await wait(900);
      out.artistRadioBtn = text('#qb-artist-radio');
      q('#qb-artist-radio').click(); await wait(400);
      out.rowMore = qa('#main .lrow .row-more').length;
      q('#main .lrow .row-more').click(); await wait(300);
      out.trackMenu = acts(); out.sheetTitle = text('.sheet .sheet-head .t1');
      q('.sheet-it[data-act="radio"]').click(); await wait(400);
      out.sheetClosed = !q('.sheet');
      // the album page: the rows' menu offers the radio of the track too; a preview-only track has none
      location.hash = '#/qobuz/album/abc123'; await wait(900);
      out.albumMores = qa('.trow .row-more').length;
      qa('.trow .row-more')[0].click(); await wait(300);
      out.albumMenu = acts();
      q('.sheet-it[data-act="radio"]').click(); await wait(400);
      qa('.trow .row-more')[1].click(); await wait(300);
      out.previewMenu = acts();
      var go = q('.sheet-it[data-act="artist"]'); out.hasGoArtist = !!go;
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await wait(200);
      // the search results' tracks
      location.hash = '#/qobuz/search'; await wait(600);
      var inp = q('#qb-q'); inp.value = 'quiet'; inp.dispatchEvent(new Event('input', { bubbles: true })); await wait(1200);
      out.searchTrackMores = qa('#main .lrow .row-more').length;
"""

BODY_AWAY = r"""
      await wait(800);
      out.tabs = qa('#tabbar a').map(function (a) { return a.getAttribute('data-nav'); });
      location.hash = '#/qobuz'; await wait(700);
      out.hash = location.hash;
      out.noView = !q('#main .acard');
"""


@unittest.skipUnless(T.CHROME and os.path.exists(T.CHROME), "no headless Chromium")
class QobuzPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        P.reset()
        ST.clear(); ST.update(connected=False)
        cls.off = P.run(cls.httpd, BODY_OFF, width=420, ua=P.WEB_UA, lang="en")
        ST.update(connected=True, user="Test Listener", signed=False, pausedFor=0, quality="hires")
        del CALLS[:]
        cls.on = P.run(cls.httpd, BODY_ON, width=420, ua=P.WEB_UA, lang="en")
        cls.on_calls = list(CALLS)
        del FAVS[:]
        cls.views = P.run(cls.httpd, BODY_VIEWS, width=420, ua=P.WEB_UA, lang="en")
        cls.view_favs = list(FAVS)
        cls.view_calls = list(CALLS)
        del CALLS[:]
        cls.on_fr = P.run(cls.httpd, "await wait(800); location.hash = '#/qobuz'; await wait(1200); out.rows = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; }); out.tab = text('#tabbar a[data-nav=\"qobuz\"]');", width=420, ua=P.WEB_UA, lang="fr")
        del PLAYS[:]
        del FAVS[:]
        cls.hearts = P.run(cls.httpd, BODY_HEARTS, width=420, ua=P.WEB_UA, lang="en")
        cls.heart_favs = list(FAVS)
        cls.hearts_plays = list(PLAYS)
        del PLAYS[:]
        cls.playtop = P.run(cls.httpd, BODY_PLAYTOP, width=420, ua=P.WEB_UA, lang="en")
        cls.playtop_plays = list(PLAYS)
        del PLAYS[:]
        cls.radio = P.run(cls.httpd, BODY_RADIO, width=420, ua=P.WEB_UA, lang="en")
        cls.radio_plays = list(PLAYS)
        cls.radio_fr = P.run(cls.httpd, "await wait(800); location.hash = '#/qobuz/artist/42'; await wait(900); out.btn = text('#qb-artist-radio'); q('#main .lrow .row-more').click(); await wait(300); out.item = text('.sheet-it[data-act=\"radio\"]');", width=420, ua=P.WEB_UA, lang="fr")
        del CALLS[:]; del FAVS[:]
        cls.menus = P.run(cls.httpd, BODY_MENUS, width=420, ua=P.WEB_UA, lang="en")
        cls.menu_calls = list(CALLS)
        cls.favs = list(FAVS)
        cls.search = P.run(cls.httpd, BODY_SEARCH, width=420, ua=P.WEB_UA, lang="en")
        NOWST.update(reachable=True, state="PLAY", track=1, tracks=2, title="Opening", elapsed=10, remaining=190, duration=200, source="pi", player="pi",
                     signal="FLAC 24/96 · Qobuz", album={"id": "oabc123", "title": "Harbour Lights", "artist": "The Quiet Meridian", "cover": COVER},
                     pi={"reachable": True}, endless=False,
                     now={"kind": "qobuz", "mode": "pi", "key": "album:abc123", "qid": 1, "title": "Harbour Lights", "artist": "The Quiet Meridian",
                          "album": "oabc123", "index": 0, "queue": [dict(TRACK, n=1, artistId=42), TR2]})
        del PLAYS[:]
        cls.now = P.run(cls.httpd, BODY_NOW, width=420, ua=P.WEB_UA, lang="en")
        cls.now_plays = list(PLAYS)
        NOWST.clear()
        del CALLS[:]
        cls.away = P.run(cls.httpd, BODY_AWAY, ua=P.APP_UA, query="")
        cls.away_calls = list(CALLS)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_no_script_error(self):
        for r in (self.off, self.on, self.views, self.playtop, self.hearts, self.on_fr, self.radio, self.radio_fr, self.away):
            self.assertNotIn("error", r)

    def test_no_tab_when_not_connected(self):
        self.assertNotIn("qobuz", self.off["tabsOff"])
        self.assertNotIn("qobuz-fav", self.off["sideOff"])
        self.assertIn("settings/qobuz", self.off["gateLink"])

    def test_settings_section_always_there_and_login(self):
        o = self.off
        self.assertTrue(o["sec"] and o["tokenField"] and o["appField"])
        self.assertEqual((o["quality"], o["qualityOptions"], o["noEnable"]), ("hires", 4, True))
        self.assertEqual(o["appears"], "The Qobuz tab appears as soon as the connection is validated.")
        self.assertEqual(o["refused"], "Qobuz did not accept this token.")
        self.assertFalse(o["tabAfterRefuse"])
        self.assertTrue(o["tabAfterLogin"])
        self.assertIn("Test Listener", o["connectedText"])
        self.assertTrue(o["tokenKept"] and o["summaryNoSecret"])
        self.assertTrue(o["confirmShown"])
        self.assertFalse(o["tabAfterLogout"])
        self.assertTrue(o["tokenBack"])

    def test_tab_and_home(self):
        o = self.on
        self.assertIn("qobuz", o["tabs"])
        self.assertTrue(o["sideFav"])
        self.assertEqual(o["rows"], ["New releases", "Qobuz playlists", "Ideal discography", "Playlists by category", "New from your artists", "Artists to follow"])
        self.assertEqual(o["pills"], ["Home", "Our picks", "For you"])
        self.assertEqual(o["cards"], 6)
        self.assertEqual(o["badges"], ["Hi-Res 24/96", "FLAC 16/44.1", "MP3", "FLAC 16/44.1", "Hi-Res 24/96"])
        self.assertEqual(o["cardHref"], "#/qobuz/album/abc123")
        self.assertEqual(o["coverSrc"], "api/qobuz/cover/abcdef1234567?s=320")
        self.assertTrue(o["fits"])

    def test_views_shelves_follow_and_see_all(self):
        o = self.views
        self.assertEqual(o["home"][:4], ["New releases", "Qobuz playlists", "Ideal discography", "Playlists by category"])
        self.assertEqual(o["tiles"], ["Christmas|#/qobuz/more/playlists/advent", "Jazz|#/qobuz/more/playlists/jazz"])
        self.assertEqual(o["tag"], "Christmas")
        self.assertEqual(o["relBadge"], "11 Dec")
        self.assertEqual((o["followBtns"], o["roundPics"]), (["Follow", "Follow"], 2))
        self.assertEqual(o["seeAll"], ["#/qobuz/more/new", "#/qobuz/more/playlists", "#/qobuz/more/ideal"])
        self.assertTrue(o["fits"])
        self.assertEqual(o["followedAfter"], ["Following", "true"])
        self.assertEqual(o["followedBack"], "Follow")
        self.assertEqual(self.view_favs[:2], [{"kind": "artist", "id": "10118", "on": True}, {"kind": "artist", "id": "10118", "on": False}])
        self.assertEqual(o["picksHash"], "#/qobuz/picks")
        self.assertEqual(o["picks"], ["Album of the week", "Qobuzissime", "Most streamed"] + o["picks"][3:])
        self.assertEqual(o["feature"], "Harbour Lights")
        self.assertIn("Album of the week", o["featureChips"])
        self.assertIn("POST /api/qobuz/play " + json.dumps(["id", "kind", "start"]), self.view_calls)
        self.assertEqual(o["foryouHash"], "#/qobuz/foryou")
        self.assertEqual(o["foryou"], ["Recently listened on Qobuz", "Because you follow Chick Corea", "Similar to Herbie Hancock", "Your favourites", "Because you follow Third Artist"])
        self.assertEqual(o["mixChips"][:2], ["Hi-Res", "about 40 tracks"])
        self.assertIn("Chick Corea", o["mixChips"])
        self.assertEqual(o["mixPlay"], "Listen")
        self.assertEqual(o["favsAll"], "#/qobuz/favorites/albums")
        self.assertIn("POST /api/qobuz/play " + json.dumps(["id", "kind"]), self.view_calls)
        self.assertEqual(o["pillSel"], ["false", "false", "true"])
        self.assertEqual((o["moreTitle"], o["moreCards"], o["moreCards2"], o["moreBtn2"]), ("New releases", 2, 3, False))
        self.assertEqual((o["tagTitle"], o["tagCards"], o["simCards"]), ("Christmas", 1, 2))

    def test_popular_tracks_play_button_and_shuffles(self):
        o = self.playtop
        self.assertEqual(o["topBtn"], "Play the popular tracks")
        self.assertEqual(o["topOrder"][0], "qb-play-top")
        p = self.playtop_plays
        self.assertEqual(p[0], {"kind": "tracks", "ids": ["2001", "2004", "2010", "2011", "2012", "2013"], "start": 0})          # only the playable ones, in order, from the first
        self.assertEqual(p[1], {"kind": "playlist", "id": "777", "shuffle": True})
        self.assertEqual(p[2], {"kind": "playlist", "id": "777", "start": 0})
        self.assertEqual(p[3], {"kind": "album", "id": "abc123", "shuffle": True})
        self.assertTrue(o["plShuffle"])

    def test_see_all_popular_tracks_and_gold_hearts(self):
        o = self.hearts
        self.assertEqual((o["artistRows"], o["seeAll"]), (5, "See all"))
        self.assertEqual(o["heartRow"], [True, False, False, False, False])            # only the favourite track 2001 has the heart
        self.assertEqual((o["allHash"], o["allRows"], o["allTitle"]), ("#/qobuz/artist/43/tracks", 8, "Popular tracks"))
        self.assertEqual(o["allHearts"], 1)
        self.assertIn("fav", o["menu"])
        self.assertEqual(self.heart_favs, [{"kind": "track", "id": "2001", "on": False}])
        self.assertEqual(o["afterToggle"], 0)                                           # the heart goes when the favourite is removed
        self.assertEqual(o["albumHearts"], 1)
        self.assertEqual(o["plHearts"], [False, True])
        self.assertEqual(self.hearts_plays[0], {"kind": "tracks", "ids": ["2001", "2004"] + ["%d" % (2010 + k) for k in range(4)], "start": 0})

    def test_album_artist_lists_search(self):
        o = self.on
        self.assertEqual(o["albumTitle"], "Harbour Lights")
        self.assertEqual(o["albumArtist"], "#/qobuz/artist/42")
        self.assertIn("Hi-Res", o["specs"])
        self.assertIn("Qobuz", o["specs"])
        self.assertEqual(o["tracks"], 2)
        self.assertIn("30 s preview only", o["previewNote"])
        self.assertIn("Ann Lee", o["credits"])
        self.assertIn("Piano", o["credits"])
        self.assertEqual(o["facts"][:3], ["Label", "Genre", "Released"])
        self.assertTrue(o["playBtnEnabled"])
        self.assertIn("POST /api/qobuz/play " + json.dumps(["id", "kind", "start"]), self.on_calls)
        self.assertEqual((o["artistName"], o["artistTop"], o["similar"]), ("The Quiet Meridian", 1, 1))
        self.assertEqual((o["favPills"], o["favAlbums"], o["favHires"]), (["Albums", "Tracks", "Artists"], 2, 1))
        self.assertEqual((o["buyPills"], o["buyAlbums"]), (["Albums", "Tracks"], 1))
        self.assertEqual(o["searchSecs"], ["Albums", "Artists", "Tracks"])
        self.assertTrue(o["badId"])
        self.assertIn("Test Listener", o["connectedSettings"])

    def test_radios_of_an_artist_and_of_a_track(self):
        o = self.radio
        self.assertEqual(o["artistRadioBtn"], "Radio from this artist")
        self.assertEqual(o["rowMore"], 1)
        self.assertEqual(o["trackMenu"], ["play", "next", "end", "radio", "fav", "album"])                      # not "artist": that is this very page
        self.assertEqual(o["sheetTitle"], "Opening")
        self.assertTrue(o["sheetClosed"])
        self.assertEqual(o["albumMores"], 2)
        self.assertEqual(o["albumMenu"], ["play", "next", "end", "radio", "fav", "artist"])                     # not "album": that is this very page
        self.assertEqual(o["previewMenu"], ["fav", "artist"])                            # a 30 s extract cannot start a radio
        self.assertEqual(o["searchTrackMores"], 1)
        self.assertEqual(self.radio_plays, [{"kind": "artist_radio", "id": "42"}, {"kind": "track_radio", "id": "1001"}, {"kind": "track_radio", "id": "1001"}])

    def test_french(self):
        self.assertEqual(self.radio_fr["btn"], "Radio à partir de cet artiste")
        self.assertEqual(self.radio_fr["item"], "Radio à partir de ce titre")
        self.assertEqual(self.on_fr["rows"], ["Nouveautés", "Playlists Qobuz", "Discothèque idéale", "Playlists par catégorie", "Vos sorties à ne pas manquer", "Artistes à suivre"])
        self.assertEqual(self.on_fr["tab"], "Qobuz")

    def test_now_playing_shows_covers_and_links(self):
        o = self.now
        self.assertEqual(o["nowCover"], "api/qobuz/cover/abcdef1234567?s=600")
        self.assertIn("#/qobuz/artist/42", o["nowSub"])
        self.assertIn("#/qobuz/album/abc123", o["nowSub"])
        self.assertEqual(o["rows"], 2)
        self.assertTrue(o["rowCovers"] and all(c == "api/qobuz/cover/abcdef1234567?s=300" for c in o["rowCovers"]), o["rowCovers"])
        self.assertEqual(self.now_plays[-1]["kind"], "album")
        self.assertEqual(self.now_plays[-1]["start"], 1)

    def test_main_search_covers_qobuz(self):
        o = self.search
        self.assertEqual(o["chips"], ["All", "My library", "Tidal", "Qobuz"])
        self.assertIn("Qobuz", o["hint"])
        self.assertIn("Qobuz", o["groups"])
        self.assertGreaterEqual(o["qbCards"], 1)
        self.assertEqual(o["onlyGroups"], ["Qobuz"])
        self.assertGreaterEqual(o["onlyCards"], 1)
        self.assertEqual((o["link"], o["linkText"]), ("#/qobuz/search/quiet", "Open Qobuz search"))
        self.assertEqual(o["order"][:3], ["Albums", "Artists", "Tracks"])
        self.assertEqual((o["inTab"], o["tabTitle"], o["carried"]), ("#/qobuz/search/quiet", "Search Qobuz", "quiet"))
        self.assertEqual(o["headerBtn"], "#/qobuz/search")
        self.assertEqual(o["emptyLinks"], ["#/qobuz/favorites/albums", "#/qobuz/purchases/albums"])
        self.assertEqual(o["emptyChip"], "#/qobuz/search")

    def test_track_and_album_menus(self):
        o = self.menus
        self.assertEqual(o["trackMenu"][:3], ["play", "next", "end"])
        self.assertIn("radio", o["trackMenu"])
        self.assertEqual(o["cardMenu"][:3], ["play", "next", "end"])
        self.assertIn('POST /api/queue/add ["qobuz", "where"]', self.menu_calls)
        self.assertIn("fav", o["trackMenu"])
        self.assertIn("fav", o["cardMenu"])
        self.assertEqual((o["heartBefore"], o["heartAfter"], o["artistHeart"]), ("false", "true", "false"))
        self.assertEqual(self.favs, [{"kind": "album", "id": "abc123", "on": False}, {"kind": "album", "id": "abc123", "on": True}])

    def test_nothing_away_from_home(self):
        self.assertNotIn("qobuz", self.away["tabs"])
        self.assertEqual(self.away_calls, [])


if __name__ == "__main__":
    unittest.main()
