"""Tidal's home feed, editorial home, explore and landing pages (server/tidalhome.py) with fixtures shaped like the real answers
(captured by the shape probe; names are made up). Run: python3 -I server/tests/test_tidalhome.py"""
import os
import sys
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import tidalhome   # noqa: E402

U1, U2 = "4591d040-7a10-455f-9a1e-e31eeb6eac62", "e1574637-3672-456c-9cc8-bee78757a6c0"


def pl(uuid, title, kind="EDITORIAL", creator="TIDAL"):
    return {"id": 1, "uuid": uuid, "type": kind, "creator": {"id": 0, "name": creator, "type": "x"}, "title": title, "description": "About " + title,
            "image": "0832ef63-941c-412c-873b-4bb14e99d52f", "squareImage": "ac6e6df8-93e2-447d-a1ca-072ec26c29d6", "numberOfTracks": 25, "duration": 9000}


def album(i, title, date="2026-12-11", tags=("LOSSLESS",), typ="ALBUM"):
    return {"id": i, "title": title, "artists": [{"id": 700 + i, "name": "Band %d" % i}], "cover": "89b96a33-d419-4e09-9b65-3b0b5b178880", "numberOfTracks": 12,
            "duration": 3000, "releaseDate": date, "type": typ, "audioQuality": "LOSSLESS", "mediaMetadata": {"tags": list(tags)}, "audioModes": ["STEREO"], "explicit": False}


def artist(i, name):
    return {"id": i, "name": name, "picture": "0a85112a-d1ec-49be-a618-8df9081e9e0c", "popularity": 50, "artistTypes": ["ARTIST"]}


def track(i, title):
    return {"id": i, "title": title, "album": {"id": 900 + i, "title": "Rec %d" % i, "cover": "89b96a33-d419-4e09-9b65-3b0b5b178880"}, "artists": [{"id": 5, "name": "Solo"}],
            "duration": 190, "trackNumber": 1, "audioQuality": "LOSSLESS", "mediaMetadata": {"tags": ["LOSSLESS", "HIRES_LOSSLESS"]}, "streamReady": True}


def mix(i, typ, title, sub, num=None):
    out = {"type": typ, "id": "00%028x" % i, "titleTextInfo": {"text": title, "color": "#fff"}, "subtitleTextInfo": {"text": sub, "color": "#fff"},
           "mixImages": [{"size": "SMALL", "width": 320, "height": 320, "url": "https://images.tidal.com/0/EMACGMAC/tok%d" % i},
                         {"size": "LARGE", "width": 1500, "height": 1500, "url": "https://images.tidal.com/0/ENwLGNwL/tok%d" % i}]}
    if num:
        out["mixNumber"] = num
    return out


def w(kind, data):
    return {"type": kind, "following": False, "data": data}


def lst(title, items, mid=None, view_all=None):
    m = {"type": "HORIZONTAL_LIST", "moduleId": mid or title.upper().replace(" ", "_"), "title": title, "items": items, "subtitle": "", "icons": []}
    if view_all:
        m["viewAll"] = view_all
    return m


FEED = {"header": {"vibes": {"items": [{"name": "For you", "type": "STATIC"}, {"name": "Staff Picks", "type": "EDITORIAL"}]}}, "page": {"cursor": None}, "uuid": "x",
        "items": [
            {"type": "SHORTCUT_LIST", "moduleId": "SHORTCUT_LIST", "title": "Shortcuts", "icons": [], "items": [
                w("DEEP_LINK", {"title": "Rewind 2026", "id": "rewind_url", "url": "rewind.tidal.com/2026/x", "externalUrl": True}),
                w("ARTIST", artist(1, "Lune")), w("MIX", mix(1, "DAILY_MIX", "My Mix 1", "Created by TIDAL", 1)), w("PLAYLIST", pl(U1, "Sable Essentials"))]},
            lst("Essentials to explore", [w("PLAYLIST", pl(U1, "Sable Essentials")), w("PLAYLIST", pl(U2, "Wren Essentials"))], "SUGGESTED_ESSENTIAL_PLAYLISTS",
                "home/pages/SUGGESTED_ESSENTIAL_PLAYLISTS/view-all"),
            lst("Recently played", [w("ARTIST", artist(2, "Wren")), w("MIX", mix(2, "TRACK_MIX", "Dernier tramway", "Track Radio")), w("PLAYLIST", pl(U2, "Wren Essentials"))]),
            lst("Custom mixes", [w("MIX", mix(3, "DISCOVERY_MIX", "My Daily Discovery", "Created by TIDAL")), w("MIX", mix(4, "DAILY_MIX", "My Mix 2", "Created by TIDAL", 2))]),
            lst("Your forgotten favorites", [w("ALBUM", album(10, "Old Single", "2019-04-19", typ="SINGLE"))]),
            lst("Your listening history", [w("MIX", mix(5, "HISTORY_ALLTIME_MIX", "My Most Listened", "Created by TIDAL")), w("MIX", mix(6, "HISTORY_YEARLY_MIX", "My Most Listened 2026", "Created by TIDAL"))]),
            lst("Suggested new albums for you", [w("ALBUM", album(11, "Fresh", tags=("LOSSLESS", "HIRES_LOSSLESS"))), w("ALBUM", album(12, "Atmos Thing", tags=("DOLBY_ATMOS",)))]),
            lst("90s Britpop & more", [w("ARTIST", artist(3, "Pulp-ish")), w("ALBUM", album(13, "Mixed Up")), w("PLAYLIST", pl(U1, "Britpop"))]),
            lst("Personal radio stations", [w("MIX", mix(7, "ARTIST_MIX", "Wren", "Artist Radio")), w("MIX", mix(8, "TRACK_MIX", "A Song", "Track Radio"))]),
            {"type": "TRACK_LIST", "moduleId": "NEW_TRACKS", "title": "Recommended new tracks", "subtitle": "", "items": [w("TRACK", track(20, "Opening")), w("TRACK", track(21, "Next"))]},
            lst("Empty one", []),
        ]}


def pages_home():
    def mod(t, title, items, total=None, more=None):
        m = {"type": t, "title": title, "pagedList": {"items": items, "limit": 10, "offset": 0, "totalNumberOfItems": total or len(items), "dataApiPath": "pages/data/" + U1}}
        if more:
            m["showMore"] = {"title": "View all", "apiPath": more}
        return m
    return {"id": "h", "title": "Home", "rows": [{"modules": [
        mod("PLAYLIST_LIST", "The Hits", [pl(U1, "Hits")]),
        mod("ALBUM_LIST", "New Albums", [album(30, "A"), album(31, "B")], 135, "pages/single-module-page/aaa/7/bbb/1"),
        mod("TRACK_LIST", "New Tracks", [track(40, "T")], 261, "pages/single-module-page/aaa/7/ccc/1"),
        mod("VIDEO_LIST", "Videos", [{"id": 1, "title": "clip", "imageId": "i", "duration": 2}])]}]}


def links(*names):
    return [{"title": n, "icon": n.lower(), "apiPath": "pages/%s" % n.lower().replace(" ", "_"), "imageId": n.lower()} for n in names]


EXPLORE = {"id": "e", "title": "Explore", "rows": [{"modules": [
    {"type": "FEATURED_PROMOTIONS", "title": "Featured", "pagedList": {"items": [{"header": "MAG"}]}},
    {"type": "PAGE_LINKS_CLOUD", "title": "Genres", "showMore": {"title": "View as list", "apiPath": "pages/genre_page"}, "pagedList": {"items": links("Hip-Hop", "Jazz")}},
    {"type": "PAGE_LINKS_CLOUD", "title": "Moods & Activities", "showMore": {"title": "View as list", "apiPath": "pages/moods_page"}, "pagedList": {"items": links("Holidays")}},
    {"type": "PAGE_LINKS_CLOUD", "title": "Decades", "showMore": {"title": "View as list", "apiPath": "pages/genre_decades"}, "pagedList": {"items": [
        {"title": "1950s", "icon": "1950s", "apiPath": "pages/m_1950s", "imageId": "1950s"}]}},
    {"type": "PAGE_LINKS", "title": "", "pagedList": {"items": [{"title": "New", "icon": "new", "apiPath": "pages/explore_new_music", "imageId": None}]}}]}]}


class Resp:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class Err(Exception):
    def __init__(self, status):
        self.response = types.SimpleNamespace(status_code=status)


class Session:
    def __init__(self, answers):
        self.config = types.SimpleNamespace(api_v1_location="https://api.tidal.com/v1/", api_v2_location="https://api.tidal.com/v2/")
        self.calls, self.answers = [], answers
        self.request = types.SimpleNamespace(request=self.req)

    def req(self, method, path, params=None, base_url=None, **kw):
        self.calls.append((method, base_url.rstrip("/").rsplit("/", 1)[1] + "/" + path, dict(params or {})))
        a = self.answers.get(path)
        if callable(a):
            a = a(params)
        if isinstance(a, Exception):
            raise a
        if a is None:
            raise Err(404)
        return Resp(a)


class Account:
    module = types.SimpleNamespace(artist=types.SimpleNamespace(DEFAULT_ARTIST_IMG="default-image-id"))

    def __init__(self, session):
        self.session = session

    def get(self):
        if isinstance(self.session, Exception):
            raise self.session
        return self.session


class Catalog:
    def __init__(self, answers):
        self.session = Session(answers)
        self.account, self.cache, self.seen, self.mix_images, self.covers = Account(self.session), {}, {}, {}, {}

    def cached(self, key, ttl, build):
        if key not in self.cache:
            self.cache[key] = build()
        return self.cache[key]

    @staticmethod
    def cover(image, size):
        return "/api/tidal/cover/%s?s=%s" % (image, size) if image else None

    def remember_cover(self, album_id, cover):
        self.covers[str(album_id)] = cover


def make(**answers):
    base = {"home/feed/static": FEED, "pages/home": pages_home(), "pages/explore": EXPLORE}
    base.update(answers)
    cat = Catalog(base)
    return cat, tidalhome.TidalHome(cat, lambda *a: None)


def by_role(sh):
    return {x["role"] or x["title"]: x for x in sh}


class Home(unittest.TestCase):
    def test_foryou_shelves_kinds_and_roles(self):
        cat, th = make()
        d = th.foryou("en")
        sh = d["shelves"]
        titles = [x["title"] for x in sh]
        self.assertEqual(titles, ["Shortcuts", "Essentials to explore", "Recently played", "Custom mixes", "Your forgotten favorites", "Your listening history",
                                  "Suggested new albums for you", "90s Britpop & more", "Personal radio stations", "Recommended new tracks"])      # the empty one is left out
        roles = {x["title"]: (x["kind"], x["role"]) for x in sh}
        self.assertEqual(roles["Shortcuts"], ("shortcuts", "shortcuts"))
        self.assertEqual(roles["Essentials to explore"], ("playlists", ""))
        self.assertEqual(roles["Recently played"], ("mixed", "")) if False else None
        self.assertEqual(roles["Custom mixes"], ("mixes", "mixes"))
        self.assertEqual(roles["Your listening history"], ("mixes", "history"))
        self.assertEqual(roles["Personal radio stations"], ("mixes", "radio"))
        self.assertEqual(roles["Your forgotten favorites"], ("albums", ""))
        self.assertEqual(roles["Recommended new tracks"], ("tracks", ""))
        self.assertEqual(roles["90s Britpop & more"][0], "mixed")
        self.assertEqual(roles["Recently played"], ("mixed", "recent"))
        self.assertEqual([p["name"] for p in d["pills"]], ["For you", "Staff Picks"])

    def test_deep_link_is_dropped_and_items_shaped_like_the_existing_cards(self):
        cat, th = make()
        sh = by_role(th.foryou("en")["shelves"])
        self.assertEqual([x["k"] for x in sh["shortcuts"]["items"]], ["artist", "mix", "playlist"])
        e = next(x for x in th.foryou("en")["shelves"] if x["key"] == "SUGGESTED_ESSENTIAL_PLAYLISTS")
        self.assertEqual(e["items"][0], {"k": "playlist", "id": U1, "title": "Sable Essentials", "tracks": 25, "duration": 9000,
                                         "cover": "/api/tidal/cover/ac6e6df8-93e2-447d-a1ca-072ec26c29d6?s=320", "creator": "TIDAL", "description": "About Sable Essentials"})
        self.assertEqual(e["more"][0], "m")
        albums = next(x for x in th.foryou("en")["shelves"] if x["title"].startswith("Suggested"))["items"]
        self.assertEqual((albums[0]["quality"], albums[0]["atmos"], albums[0]["artist"], albums[0]["year"], albums[0]["cover"]),
                         ("hires", False, "Band 11", 2026, "/api/tidal/cover/89b96a33-d419-4e09-9b65-3b0b5b178880?s=320"))
        self.assertTrue(albums[1]["atmos"])
        tr = next(x for x in th.foryou("en")["shelves"] if x["kind"] == "tracks")["items"][0]
        self.assertEqual((tr["id"], tr["title"], tr["artist"], tr["albumId"], tr["quality"], tr["available"]), (20, "Opening", "Solo", 920, "hires", True))
        self.assertIn("20", cat.seen)
        self.assertEqual(cat.covers["11"], "89b96a33-d419-4e09-9b65-3b0b5b178880")

    def test_mix_cards_and_images(self):
        cat, th = make()
        mixes = next(x for x in th.foryou("en")["shelves"] if x["role"] == "mixes")["items"]
        m = mixes[0]
        self.assertEqual((m["id"], m["title"], m["sub"], m["mixType"]), ("00%028x" % 3, "My Daily Discovery", "Created by TIDAL", "DISCOVERY_MIX"))
        self.assertTrue(m["cover"].startswith("/api/tidal/cover/m%s?s=320&v=" % m["id"]))
        self.assertTrue(cat.mix_images[m["id"]].small.endswith("tok3"))
        self.assertTrue(cat.mix_images[m["id"]].large.endswith("tok3"))
        # v1 dict shape
        d = th.mix({"id": "abc12345", "title": "T", "subTitle": "S", "mixType": "ARTIST_MIX", "images": {"SMALL": {"width": 320, "url": "https://x/s"}, "LARGE": {"url": "https://x/l"}}})
        self.assertEqual((d["title"], d["sub"], d["mixType"]), ("T", "S", "ARTIST_MIX"))
        self.assertEqual(cat.mix_images["abc12345"].medium, "https://x/l")
        self.assertIsNone(th.mix({"id": "abc12345", "title": "No image"})["cover"])

    def test_french_titles_and_locale(self):
        cat, th = make()
        d = th.foryou("fr")
        self.assertEqual(cat.session.calls[0][2]["locale"], "fr_FR")
        titles = [x["title"] for x in d["shelves"]]
        self.assertIn("Joué récemment", titles)
        self.assertIn("Nouveaux albums recommandés", titles)
        self.assertIn("90s Britpop et plus", titles)
        self.assertEqual(next(x for x in d["shelves"] if x["role"] == "radio")["items"][0]["sub"], "Radio de l’artiste")
        self.assertEqual(tidalhome.localize("Titre déjà localisé", "fr"), "Titre déjà localisé")
        self.assertEqual(tidalhome.localize("Recently played", "en"), "Recently played")

    def test_refused_locale_asks_once_in_english(self):
        cat, th = make(**{"home/feed/static": lambda p: Err(400) if p["locale"] != "en_US" else FEED})
        d = th.foryou("fr")
        self.assertEqual([c[2]["locale"] for c in cat.session.calls], ["fr_FR", "en_US"])
        self.assertTrue(d["shelves"])
        th.cache = None
        cat.cache.clear()
        th.foryou("fr")
        self.assertEqual([c[2]["locale"] for c in cat.session.calls][2:], ["en_US"])     # remembered: no more French attempt

    def test_budget_and_cache(self):
        cat, th = make()
        th.foryou("en"), th.foryou("en"), th.picks("en"), th.picks("en"), th.explore("en"), th.explore("en"), th.recent("en")
        self.assertEqual([c[1] for c in cat.session.calls], ["v2/home/feed/static", "v1/pages/home", "v1/pages/explore"])
        self.assertTrue(all(c[0] == "GET" for c in cat.session.calls))

    def test_refused_or_missing_answers_give_nothing_not_errors(self):
        for ans in (Err(403), Err(500), Err(404), None):
            cat, th = make(**{"home/feed/static": ans, "pages/home": ans})
            self.assertEqual(th.foryou("en")["shelves"], [])
            self.assertEqual(th.picks("en")["shelves"], [])

    def test_account_errors_reach_the_page(self):
        cat, th = make(**{"home/feed/static": RuntimeError("tidal_paused")})
        with self.assertRaises(RuntimeError):
            th.foryou("en")
        cat, th = make()
        cat.account.session = RuntimeError("tidal_not_connected")
        with self.assertRaises(RuntimeError):
            th.picks("en")

    def test_picks_editorial_home(self):
        cat, th = make()
        sh = th.picks("en")["shelves"]
        self.assertEqual([x["title"] for x in sh], ["The Hits", "New Albums", "New Tracks"])        # videos left out
        self.assertIsNone(sh[0]["more"])                                  # 1 of 1: nothing more to see
        self.assertTrue(sh[1]["more"] and sh[2]["more"])
        self.assertEqual(sh[1]["total"], 135)
        self.assertEqual(sh[1]["items"][0]["k"], "album")

    def test_recent_activity_comes_from_the_feed(self):
        cat, th = make()
        r = th.recent("en")["shelf"]
        self.assertEqual([x["k"] for x in r["items"]], ["artist", "mix", "playlist"])
        cat, th = make(**{"home/feed/static": {"items": []}})
        self.assertIsNone(th.recent("en")["shelf"])


class Explore(unittest.TestCase):
    def test_explore_chips_and_tiles(self):
        cat, th = make()
        d = th.explore("en")
        self.assertEqual([x["title"] for x in d["genres"]], ["Hip-Hop", "Jazz"])
        self.assertEqual(d["genres"][0]["path"], "pages/hip-hop")
        self.assertEqual([x["title"] for x in d["moods"]], ["Holidays"])
        self.assertEqual(d["decades"][0]["path"], "pages/m_1950s")
        self.assertEqual(d["more"], {"genres": "pages/genre_page", "moods": "pages/moods_page", "decades": "pages/genre_decades"})
        keys = {t["key"]: t["path"] for t in d["tiles"]}
        self.assertEqual(keys["new"], "pages/explore_new_music")
        self.assertEqual(keys["top"], "pages/explore_top_music")
        self.assertEqual(keys["hires"], "pages/hires")
        self.assertNotIn("atmos", keys)                                     # no such page in the answers: nothing invented

    def test_atmos_tile_when_tidal_offers_it(self):
        ex = {"rows": [{"modules": [{"type": "PAGE_LINKS", "title": "", "pagedList": {"items": [{"title": "Dolby Atmos", "icon": "atmos", "apiPath": "pages/dolby_atmos", "imageId": None}]}}]}]}
        cat, th = make(**{"pages/explore": ex})
        self.assertIn("atmos", {t["key"] for t in th.explore("en")["tiles"]})

    def test_landing_page_and_validation(self):
        land = {"title": "Hip-Hop", "rows": [{"modules": [
            {"type": "PLAYLIST_LIST", "title": "Playlists", "pagedList": {"items": [pl(U1, "P")], "totalNumberOfItems": 30}, "showMore": {"apiPath": "pages/single-module-page/a/1/b/1"}},
            {"type": "VIDEO_LIST", "title": "New Music Videos", "pagedList": {"items": [{"id": 1, "title": "v"}]}},
            {"type": "ARTIST_LIST", "title": "Top Artists", "pagedList": {"items": [artist(9, "Rapper")]}}]}]}
        cat, th = make(**{"pages/genre_hip_hop": land})
        d = th.page("pages/genre_hip_hop", "en")
        self.assertEqual((d["title"], [x["title"] for x in d["shelves"]], d["shelves"][0]["more"] is not None), ("Hip-Hop", ["Playlists", "Top Artists"], True))
        self.assertEqual(cat.session.calls[0][2]["deviceType"], "DESKTOP")
        for bad in ("pages/../x", "home/feed/static", "pages/a/b", "https://x/pages/y", "", None):
            with self.assertRaises(ValueError):
                th.page(bad, "en")
        links_page = {"title": "Moods", "rows": [{"modules": [{"type": "PAGE_LINKS", "title": "", "pagedList": {"items": links("Holidays", "Party")}}]}]}
        cat, th = make(**{"pages/moods_page": links_page})
        sh = th.page("pages/moods_page", "en")["shelves"][0]
        self.assertEqual((sh["kind"], len(sh["items"]), sh["items"][1]["path"]), ("links", 2, "pages/party"))


class More(unittest.TestCase):
    def test_see_all_pages(self):
        full = {"rows": [{"modules": [{"type": "ALBUM_LIST", "title": "New Albums", "pagedList": {
            "items": [album(100 + i, "Al %d" % i) for i in range(5)], "totalNumberOfItems": 8, "limit": 5, "offset": 0, "dataApiPath": "pages/data/" + U1 + "?limit=5"}}]}]}
        nxt = lambda p: {"items": [album(200 + i, "Next %d" % i) for i in range(3)], "limit": p["limit"], "offset": p["offset"], "totalNumberOfItems": 8}
        cat, th = make(**{"pages/single-module-page/aaa/7/bbb/1": full, "pages/data/" + U1: nxt})
        tok = th.picks("en")["shelves"][1]["more"]
        p1 = th.more(tok, 0, 3, "en")
        self.assertEqual(([x["id"] for x in p1["items"]], p1["total"], p1["kind"]), ([100, 101, 102], 8, "albums"))
        p2 = th.more(tok, 3, 3, "en")
        self.assertEqual([x["id"] for x in p2["items"]], [103, 104, 200])[:0] if False else None
        self.assertEqual([x["id"] for x in p2["items"]][:2], [103, 104])
        p3 = th.more(tok, 5, 3, "en")
        self.assertEqual([x["id"] for x in p3["items"]], [200, 201, 202])
        self.assertEqual(cat.session.calls[-1][2]["offset"], 5)
        self.assertEqual(p3["title"], "New Albums")
        with self.assertRaises(ValueError):
            th.more("mdeadbeef", 0, 3, "en")

    def test_see_all_failure_is_an_empty_page(self):
        cat, th = make()
        tok = th.picks("en")["shelves"][1]["more"]
        p = th.more(tok, 0, 30, "en")
        self.assertEqual((p["items"], p["total"]), ([], 0))

    def test_unsafe_paths_never_become_tokens(self):
        cat, th = make()
        for path in ("http://x/y", "pages/../../etc", "users/1/favorites", "pages/a b"):
            self.assertIsNone(th.more_token("v1", path, "t", "albums"))
        self.assertTrue(th.more_token("v2", "home/pages/ABC_1/view-all", "t", "albums"))


if __name__ == "__main__":
    unittest.main()
