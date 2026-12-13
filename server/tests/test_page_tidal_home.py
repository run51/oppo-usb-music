"""The Tidal tab's home (For you / Staff picks pills, shortcuts grid, shelves of every kind, See all), landing pages, the Tidal search home
(genre / mood / decade chips and browse rows), the Collection page and its recent activity, in a headless browser against a fake server
whose answers are shaped like the real ones (names made up). No network, no real account.
Skipped without a headless Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 test_page_tidal_home.py   (from server/tests)"""
import http.server
import json
import os
import threading
import unittest
import urllib.parse

import test_page_remote as T
import test_page_settings as P

COVER = "/api/tidal/cover/89b96a33-d419-4e09-9b65-3b0b5b178880?s=320"
PIC = "/api/tidal/cover/0a85112a-d1ec-49be-a618-8df9081e9e0c?s=320"
MIXCOVER = "/api/tidal/cover/m0001?s=320&v=abcd1234"


def alb(i, title, artist="Lune Berenger", q="lossless", atmos=False, date="2026-12-11", typ="ALBUM"):
    return {"k": "album", "id": i, "title": title, "artist": artist, "artistId": 700 + i, "year": 2026, "date": date, "tracks": 12, "duration": 3000,
            "quality": q, "atmos": atmos, "cover": COVER, "explicit": False, "type": typ}


def pl(i, title, creator="TIDAL"):
    return {"k": "playlist", "id": "4591d040-7a10-455f-9a1e-e31eeb6eac%02d" % i, "title": title, "tracks": 25, "duration": 9000, "cover": COVER, "creator": creator, "description": ""}


def mx(i, title, sub, typ):
    return {"k": "mix", "id": "00abcdef%020d" % i, "title": title, "sub": sub, "text": "", "cover": MIXCOVER, "mixType": typ, "date": None}


def art(i, name):
    return {"k": "artist", "id": i, "name": name, "picture": PIC}


def trk(i, title, q="hires"):
    return {"k": "track", "id": i, "title": title, "artist": "Solo Voice", "artistId": 5, "album": "Rec %d" % i, "albumId": 900 + i, "duration": 190, "quality": q, "explicit": False,
            "available": True, "cover": COVER}


def link(name, title):
    return {"k": "link", "title": title, "path": "pages/" + name, "icon": None}


FORYOU = {"locale": "en_US", "pills": [], "shelves": [
    {"key": "SHORTCUT_LIST", "title": "Shortcuts", "kind": "shortcuts", "role": "shortcuts", "sub": "",
     "items": [art(1, "Wren et Harlow"), mx(1, "My Daily Discovery", "Created by TIDAL", "DISCOVERY_MIX"), pl(1, "Sable Moon Essentials"), alb(1, "Bilan")]},
    {"key": "ESSENTIALS", "title": "Essentials to explore", "kind": "playlists", "role": "", "sub": "", "more": "m0123456789ab", "items": [pl(1, "Sable Moon Essentials"), pl(2, "Wren Essentials")]},
    {"key": "RECENT", "title": "Recently played", "kind": "mixed", "role": "recent", "sub": "", "items": [art(2, "Dernier Tramway"), mx(2, "Les Heures Grises", "Artist Radio", "ARTIST_MIX"), pl(3, "Mix tape")]},
    {"key": "MIXES", "title": "Custom mixes", "kind": "mixes", "role": "mixes", "sub": "", "items": [mx(3, "My Daily Discovery", "Songs by new and familiar artists", "DISCOVERY_MIX"), mx(4, "My Mix 2", "Created by TIDAL", "DAILY_MIX")]},
    {"key": "HISTORY", "title": "Your listening history", "kind": "mixes", "role": "history", "sub": "", "items": [mx(5, "My Most Listened", "Created by TIDAL", "HISTORY_ALLTIME_MIX")]},
    {"key": "NEWALB", "title": "Suggested new albums for you", "kind": "albums", "role": "", "sub": "", "items": [alb(11, "Fresh", q="hires"), alb(12, "Atmos Thing", atmos=True)]},
    {"key": "ART", "title": "Your favorite artists", "kind": "artists", "role": "", "sub": "", "items": [art(3, "Lune Berenger"), art(4, "Pulp-ish")]},
    {"key": "TRK", "title": "Recommended new tracks", "kind": "tracks", "role": "", "sub": "Independent artists", "items": [trk(20, "Opening"), trk(21, "Next one", q="lossless")]},
    {"key": "GENRE", "title": "90s Britpop & more", "kind": "mixed", "role": "", "sub": "", "items": [art(5, "Blurish"), alb(13, "Mixed Up"), pl(4, "Britpop")]},
]}
PICKS = {"shelves": [{"key": "m0", "title": "The Hits", "kind": "playlists", "role": "", "sub": "", "items": [pl(5, "Hits Playlist")]},
                     {"key": "m1", "title": "New Albums", "kind": "albums", "role": "", "sub": "", "more": "mdeadbeef0001", "items": [alb(30, "A"), alb(31, "B")]}]}
EXPLORE = {"genres": [link("genre_hip_hop", "Hip-Hop"), link("genre_jazz", "Jazz")], "moods": [link("genre_holiday", "Holidays")], "decades": [link("m_1950s", "1950s")],
           "more": {"genres": "pages/genre_page", "moods": "pages/moods_page", "decades": "pages/genre_decades"},
           "tiles": [{"k": "link", "title": "New", "path": "pages/explore_new_music", "key": "new"}, {"k": "link", "title": "top", "path": "pages/explore_top_music", "key": "top"},
                     {"k": "link", "title": "hires", "path": "pages/hires", "key": "hires"}]}
CALLS = []
MORE = [alb(40 + i, "More %d" % i) for i in range(5)]
COLLECTION = {"counts": {"albums": 140, "artists": 271, "tracks": 1734, "playlists": 8}, "mixes": [mx(9, "Fav mix", "x", "ARTIST_MIX")], "albums": [alb(50, "Fav album")],
              "artists": [art(6, "Fav artist")], "tracks": [trk(60, "Fav track")], "playlists": [pl(6, "Fav list", creator="me")], "hires": [], "at": 1, "country": "FR"}
ST = {"enabled": True, "connected": True, "country": "FR", "cache": {"writable": True, "used_bytes": 1, "cap_bytes": 2}}
EMPTY = {"on": False}


def answer(path, query):
    q = urllib.parse.parse_qs(query)
    if path == "/api/tidal/shelves/foryou":
        return {"shelves": []} if EMPTY["on"] else FORYOU
    if path == "/api/tidal/shelves/picks":
        return PICKS
    if path == "/api/tidal/explore":
        return EXPLORE
    if path == "/api/tidal/recent":
        return {"shelf": FORYOU["shelves"][2]}
    if path == "/api/tidal/collection":
        return COLLECTION
    if path == "/api/tidal/page":
        name = q["path"][0]
        if name == "pages/genre_hip_hop":
            return {"path": name, "title": "Hip-Hop", "shelves": [{"key": "p", "title": "Playlists", "kind": "playlists", "role": "", "items": [pl(7, "Rap list")]},
                                                               {"key": "a", "title": "Top Artists", "kind": "artists", "role": "", "items": [art(7, "Rapper")]}]}
        if name == "pages/genre_decades":
            return {"path": name, "title": "Decades", "shelves": [{"key": "l", "title": "", "kind": "links", "role": "links", "items": [link("m_1950s", "1950s"), link("m_1960s", "1960s")]}]}
        return {"path": name, "title": "", "shelves": []}
    if path.startswith("/api/tidal/more/"):
        off = int((q.get("offset") or ["0"])[0])
        return {"kind": "albums", "items": MORE[off:off + 3], "total": 5, "title": "New Albums"}
    if path == "/api/tidal/favorites":
        if (q.get("kind") or [""])[0] == "mixes":
            return {"kind": "mixes", "offset": 0, "limit": 50, "total": 1, "items": [mx(9, "Fav mix", "x", "ARTIST_MIX")]}
        return {"kind": "albums", "offset": 0, "limit": 50, "total": 1, "items": [alb(50, "Fav album")]}
    if path == "/api/tidal/search":
        return {"q": "x", "top": None, "artists": [art(8, "Sung Artist")], "albums": [alb(70, "Sung Album")], "tracks": [trk(71, "Sung Track")], "playlists": [pl(8, "Sung List")]}
    if path == "/api/tidal/favorite-ids":
        return {}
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
        if u.path == "/api/tidal/status":
            return self._json(200, ST)
        if u.path.startswith("/api/tidal/") and not u.path.startswith("/api/tidal/cover/"):
            CALLS.append(self.path)
            a = answer(u.path, u.query)
            return self._json(*(a if isinstance(a, tuple) else (200, a)))
        return super().do_GET()


BODY_HOME = r"""
      await wait(900);
      out.tabs = qa('#tabbar a').map(function (a) { return a.getAttribute('data-nav'); });
      out.side = (q('#sidebar a[data-nav="tidal-fav"]') || {}).hash;
      location.hash = '#/tidal'; await wait(1300);
      var heads = function () { return qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; }); };
      out.pills = qa('#main .pill').map(function (n) { return n.textContent; });
      out.pillSel = qa('#main .pill').map(function (n) { return n.getAttribute('aria-selected'); });
      out.heads = heads();
      out.shortcuts = qa('.td-sc').map(function (n) { return n.querySelector('.t').textContent + ' ' + n.querySelector('.s').textContent; });
      out.scRound = qa('.td-sc .pp').length;
      out.scHrefs = qa('.td-sc').map(function (n) { return n.getAttribute('href'); });
      out.seeAll = qa('#main .sec-h a.more').map(function (a) { return a.getAttribute('href') + '|' + a.textContent; });
      out.sub = text('[data-shelf="TRK"] .td-sub');
      out.mixCards = qa('[data-role="mixes"] .acard.mix').map(function (n) { return n.querySelector('.t').textContent + '|' + n.querySelector('.s').textContent; });
      out.histRole = qa('[data-role="history"] .acard').length;
      out.recentKinds = qa('[data-role="recent"] > .shelf > *').map(function (n) { return n.className.split(' ')[0]; });
      out.people = qa('[data-shelf="ART"] .pcard').length;
      out.badges = qa('[data-shelf="NEWALB"] .badge').map(function (n) { return n.textContent; });
      out.atmos = qa('[data-shelf="NEWALB"] .atm').length;
      out.rows = qa('[data-shelf="TRK"] .lrow').length;
      out.rowMenus = qa('[data-shelf="TRK"] .lrow .row-more').length;
      out.fits = document.documentElement.scrollWidth <= window.innerWidth;
      out.mixedShelf = qa('[data-shelf="GENRE"] .shelf > *').map(function (n) { return n.className.split(' ')[0]; });
      qa('#main .pill')[1].click(); await wait(1000);
      out.picksHash = location.hash; out.picksHeads = heads(); out.picksSel = qa('#main .pill').map(function (n) { return n.getAttribute('aria-selected'); });
      out.picksMore = qa('#main .sec-h a.more').map(function (a) { return a.getAttribute('href'); });
      location.hash = '#/tidal/more/mdeadbeef0001'; await wait(900);
      out.moreTitle = text('#main h1'); out.moreCards = qa('#main .acard').length; out.moreBtn = text('#main .more-row .btn');
      q('#main .more-row .btn').click(); await wait(700);
      out.moreCards2 = qa('#main .acard').length; out.moreBtn2 = text('#main .more-row .btn');
      location.hash = '#/tidal/more/..%2Fx'; await wait(500);
      out.badToken = text('#main .empty');
"""
BODY_SEARCH = r"""
      await wait(900);
      location.hash = '#/tidal'; await wait(900);
      qa('#main .hello-row .icon-btn')[1].click(); await wait(1000);
      out.hash = location.hash; out.title = text('#main h1');
      out.ph = q('#td-q').placeholder;
      out.secs = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      out.genres = qa('[data-chips="genres"] .td-chip').map(function (n) { return n.textContent + '|' + n.getAttribute('href'); });
      out.allLinks = qa('#main .sec .sec-h .more').map(function (n) { return n.textContent; });
      out.browse = qa('.td-lrow[data-key]').map(function (n) { return n.querySelector('.grow').textContent + '|' + n.getAttribute('href'); });
      out.fits = document.documentElement.scrollWidth <= window.innerWidth;
      var i = q('#td-q'); i.value = 'sung'; i.dispatchEvent(new Event('input')); await wait(1500);
      out.heads = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      location.hash = '#/tidal/browse/genre_hip_hop'; await wait(900);
      out.landTitle = text('#main h1'); out.landHeads = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      history.back(); await wait(900);
      out.backHash = location.hash; out.kept = q('#td-q').value; out.keptHeads = qa('#main .sec .sec-h h2').length;
      i = q('#td-q'); i.value = ''; i.dispatchEvent(new Event('input')); await wait(900);
      qa('[data-chips="genres"] .td-chip')[0].click(); await wait(900);
      out.landHash = location.hash;
      location.hash = '#/tidal/browse/genre_decades'; await wait(900);
      out.tiles = qa('#main .td-tile').map(function (n) { return n.textContent + '|' + n.getAttribute('href'); });
      location.hash = '#/tidal/browse/hires'; await wait(800);
      out.hiresTitle = text('#main h1'); out.hiresEmpty = text('#main .note');
      // the general search: chip with an empty field goes to the tab's search; with text, grouped results and a link carrying the text
      location.hash = '#/search'; await wait(500);
      var chip = function () { return qa('.chips-row button').filter(function (b) { return b.textContent.trim() === 'Tidal'; })[0]; };
      chip().click(); await wait(900);
      out.chipEmpty = location.hash;
      location.hash = '#/search'; await wait(500);
      var g = q('#q'); g.value = 'sung'; g.dispatchEvent(new Event('input')); await wait(500);
      chip().click(); await wait(1500);
      out.gHash = location.hash; out.gGroups = qa('.group-h').map(function (n) { return n.textContent; });
      out.gLink = (q('.svc-link a') || {}).hash; out.gLinkText = text('.svc-link a'); out.gNoChips = !q('[data-chips]');
      q('.svc-link a').click(); await wait(1200);
      out.carriedHash = location.hash; out.carried = q('#td-q').value; out.carriedHeads = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
"""
BODY_COLL = r"""
      await wait(900);
      location.hash = '#/tidal/favorites'; await wait(1100);
      out.title = text('#main h1');
      out.rows = qa('.td-lrow[data-kind]').map(function (n) { return n.getAttribute('data-kind') + '|' + n.querySelector('.grow').textContent + '|' + ((n.querySelector('small') || {}).textContent || ''); });
      out.recentHeads = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      out.recentCards = qa('#main .sec .shelf > *').length;
      location.hash = '#/tidal/favorites/albums'; await wait(900);
      out.pills = qa('#main .pill').map(function (n) { return n.textContent.replace(/\d[\d\s,.]*$/, '').trim(); });
      out.sel = qa('#main .pill').filter(function (n) { return n.getAttribute('aria-selected') === 'true'; }).map(function (n) { return n.getAttribute('data-kind'); });
      out.albums = qa('#main .acard').length;
      qa('#main .pill')[5].click(); await wait(900);
      out.recentHash = location.hash; out.recentGrid = qa('#main .td-recent .acard, #main .td-recent .pcard').length;
      location.hash = '#/tidal/favorites/mixes'; await wait(900);
      out.mixCards = qa('#main .acard.mix').length;
"""
BODY_EMPTY = r"""
      await wait(900);
      location.hash = '#/tidal'; await wait(1100);
      out.note = text('#main .note'); out.sections = qa('#main .sec').length; out.pills = qa('#main .pill').length;
"""
BODY_FR = r"""
      await wait(900);
      location.hash = '#/tidal'; await wait(1200);
      out.pills = qa('#main .pill').map(function (n) { return n.textContent; });
      out.kindLabels = qa('.td-sc .s').map(function (n) { return n.textContent; });
      out.seeAll = text('#main .sec-h a.more');
      location.hash = '#/search'; await wait(400);
      var g = q('#q'); g.value = 'sung'; g.dispatchEvent(new Event('input')); await wait(300);
      qa('.chips-row button').filter(function (b) { return b.textContent.trim() === 'Tidal'; })[0].click(); await wait(500);
      out.link = text('.svc-link a');
      location.hash = '#/tidal/search'; await wait(900);
      out.tsTitle = text('#main h1'); out.ph = q('#td-q').placeholder; out.secs = qa('#main .sec .sec-h h2').map(function (n) { return n.textContent; });
      out.browse = qa('.td-lrow[data-key] .grow').map(function (n) { return n.textContent; });
      location.hash = '#/tidal/favorites'; await wait(900);
      out.coll = [text('#main h1'), qa('.td-lrow .grow').map(function (n) { return n.textContent; })];
"""
PRE = r"""function text_of(n) { return n.textContent.replace(/\s+/g, ' ').trim(); }"""


def go(body, **kw):
    return P.run(T_HTTPD[0], PRE + body, **kw)


T_HTTPD = [None]


@unittest.skipUnless(T.CHROME and os.path.exists(T.CHROME), "no headless Chromium")
class TidalHomePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        T_HTTPD[0] = cls.httpd
        P.reset()
        EMPTY["on"] = False
        del CALLS[:]
        cls.home = go(BODY_HOME, width=420, ua=P.WEB_UA, lang="en")
        cls.home_calls = list(CALLS)
        cls.search = go(BODY_SEARCH, width=420, ua=P.WEB_UA, lang="en")
        cls.coll = go(BODY_COLL, width=420, ua=P.WEB_UA, lang="en")
        cls.fr = go(BODY_FR, width=420, ua=P.WEB_UA, lang="fr")
        EMPTY["on"] = True
        cls.empty = go(BODY_EMPTY, width=420, ua=P.WEB_UA, lang="en")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_no_script_error(self):
        for r in (self.home, self.search, self.coll, self.fr, self.empty):
            self.assertNotIn("error", r)

    def test_home_pills_and_shelves_in_tidals_order(self):
        o = self.home
        self.assertIn("tidal", o["tabs"])
        self.assertEqual(o["side"], "#/tidal/favorites")
        self.assertEqual(o["pills"], ["For you", "Staff picks"])
        self.assertEqual(o["pillSel"], ["true", "false"])
        self.assertEqual(o["heads"], ["Shortcuts", "Essentials to explore", "Recently played", "Custom mixes", "Your listening history", "Suggested new albums for you",
                                      "Your favorite artists", "Recommended new tracks", "90s Britpop & more"])
        self.assertTrue(o["fits"])

    def test_shortcuts_mixes_history_radio_and_cards(self):
        o = self.home
        self.assertEqual(o["shortcuts"], ["Wren et Harlow Artist", "My Daily Discovery Mix", "Sable Moon Essentials Playlist", "Bilan Album"])
        self.assertEqual(o["scRound"], 1)
        self.assertEqual(o["scHrefs"][:3], ["#/tidal/artist/1", "#/tidal/mix/00abcdef%020d" % 1, "#/tidal/playlist/4591d040-7a10-455f-9a1e-e31eeb6eac01"])
        self.assertEqual(o["mixCards"], ["Daily Discovery|Songs by new and familiar artists", "Mix 2|Created by TIDAL"])
        self.assertEqual(o["histRole"], 1)
        self.assertEqual(o["recentKinds"], ["pcard", "acard", "acard"])
        self.assertEqual(o["people"], 2)
        self.assertEqual(o["badges"][0], "Hi-Res")
        self.assertEqual(o["atmos"], 1)
        self.assertEqual((o["rows"], o["rowMenus"]), (2, 2))
        self.assertEqual(o["sub"], "Independent artists")
        self.assertEqual(o["mixedShelf"], ["pcard", "acard", "acard"])
        self.assertEqual(o["seeAll"], ["#/tidal/more/m0123456789ab|See all"])

    def test_staff_picks_and_see_all(self):
        o = self.home
        self.assertEqual((o["picksHash"], o["picksHeads"], o["picksSel"]), ("#/tidal/picks", ["The Hits", "New Albums"], ["false", "true"]))
        self.assertEqual(o["picksMore"], ["#/tidal/more/mdeadbeef0001"])
        self.assertEqual((o["moreTitle"], o["moreCards"], o["moreBtn"]), ("New Albums", 3, "Show more (2)"))
        self.assertEqual((o["moreCards2"], o["moreBtn2"]), (5, None))
        self.assertEqual(o["badToken"], "Nothing found.")

    def test_budget_one_request_per_view(self):
        calls = [c.split("?")[0] for c in self.home_calls]
        self.assertEqual(calls.count("/api/tidal/shelves/foryou"), 1)
        self.assertEqual(calls.count("/api/tidal/shelves/picks"), 1)
        self.assertNotIn("/api/tidal/home", calls)             # the old gathering of the favourites is not started by the home

    def test_search_stays_in_the_tab_with_home_chips_and_landing_pages(self):
        o = self.search
        self.assertEqual((o["hash"], o["title"], o["ph"]), ("#/tidal/search", "Search Tidal", "Search Tidal"))
        self.assertEqual(o["secs"], ["Genres", "Moods", "Decades", "Browse"])
        self.assertEqual(o["genres"], ["Hip-Hop|#/tidal/browse/genre_hip_hop", "Jazz|#/tidal/browse/genre_jazz"])
        self.assertEqual(o["allLinks"], ["See all", "See all", "See all"])
        self.assertEqual(o["browse"], ["New releases|#/tidal/browse/explore_new_music", "Top|#/tidal/browse/explore_top_music", "Hi-Res|#/tidal/browse/hires"])
        self.assertTrue(o["fits"])
        self.assertEqual(o["heads"], ["Albums on Tidal", "Artists on Tidal", "Tracks on Tidal", "Playlists on Tidal"])
        self.assertEqual((o["landTitle"], o["landHeads"]), ("Hip-Hop", ["Playlists", "Top Artists"]))
        self.assertEqual((o["backHash"], o["kept"]), ("#/tidal/search", "sung"))       # back from a landing page: the typed text is still there
        self.assertGreater(o["keptHeads"], 0)
        self.assertEqual(o["landHash"], "#/tidal/browse/genre_hip_hop")
        self.assertEqual(o["tiles"], ["1950s|#/tidal/browse/m_1950s", "1960s|#/tidal/browse/m_1960s"])
        self.assertEqual((o["hiresTitle"], o["hiresEmpty"]), ("Hi-Res", "Nothing to show here."))

    def test_general_search_chip_links_to_the_tab_search(self):
        o = self.search
        self.assertEqual(o["chipEmpty"], "#/tidal/search")
        self.assertEqual(o["gHash"], "#/search")
        self.assertEqual(o["gGroups"], ["Tidal"])
        self.assertEqual((o["gLink"], o["gLinkText"], o["gNoChips"]), ("#/tidal/search/sung", "Open Tidal search", True))
        self.assertEqual((o["carriedHash"], o["carried"]), ("#/tidal/search/sung", "sung"))
        self.assertEqual(o["carriedHeads"], ["Albums on Tidal", "Artists on Tidal", "Tracks on Tidal", "Playlists on Tidal"])

    def test_collection_root_sub_pages_and_recent(self):
        o = self.coll
        self.assertEqual(o["title"], "Collection")
        self.assertEqual(o["rows"], ["mixes|Mixes & Radio|1", "playlists|Playlists|8", "albums|Albums|140", "tracks|Tracks|1,734", "artists|Artists|271", "new|New from your artists|"])
        self.assertEqual((o["recentHeads"], o["recentCards"]), (["Recent activity"], 3))
        self.assertEqual(o["pills"], ["Mixes & Radio", "Playlists", "Albums", "Tracks", "Artists", "Recent activity"])
        self.assertEqual((o["sel"], o["albums"]), (["albums"], 1))
        self.assertEqual((o["recentHash"], o["recentGrid"]), ("#/tidal/favorites/recent", 3))
        self.assertEqual(o["mixCards"], 1)

    def test_french_texts(self):
        o = self.fr
        self.assertEqual(o["pills"], ["Pour vous", "Sélection de l’équipe"])
        self.assertEqual(o["kindLabels"], ["Artiste", "Mix", "Playlist", "Album"])
        self.assertEqual(o["seeAll"], "Voir tout")
        self.assertEqual((o["ph"], o["tsTitle"]), ("Rechercher sur Tidal", "Rechercher sur Tidal"))
        self.assertEqual(o["secs"], ["Genres", "Ambiances", "Décennies", "Parcourir"])
        self.assertEqual(o["browse"], ["Nouveautés", "Top", "Hi-Res"])
        self.assertEqual(o["link"], "Ouvrir la recherche Tidal")
        self.assertEqual(o["coll"][0], "Collection")
        self.assertEqual(o["coll"][1][:3], ["Mixes et radios", "Playlists", "Albums"])

    def test_empty_home_says_so_and_never_errors(self):
        o = self.empty
        self.assertEqual((o["note"], o["sections"], o["pills"]), ("Tidal has nothing to suggest right now.", 0, 2))


if __name__ == "__main__":
    unittest.main()
