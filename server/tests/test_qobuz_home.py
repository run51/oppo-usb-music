"""The Qobuz home data layer (QobuzCatalog.shelves / more): fixtures shaped like the real answers of discover/index,
album/getFeatured, artist/getReleasesList, artist/getSimilarArtists, favorite/getUserFavorites, artist/page (captured shape
reports), a fake client; a refused or empty shelf is left out, nothing leaks, requests stay few.
Run: python3 -I server/tests/test_qobuz_home.py   (from the repository root)"""
import io
import json
import os
import random
import sys
import unittest
import urllib.error
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_qobuz as Q    # noqa: E402
import test_remote as TR  # noqa: E402
from unittest import mock  # noqa: E402

S = TR.S

qobuz = Q.qobuz
COVER = "https://static.qobuz.com/images/covers/sa/24/cyvigaa8g24sa_600.jpg"


def disc(i, title="The Meeting", bits=24, hires=True, date="2026-12-11", artist="AMG", awards=("Qobuzissime",)):
    return {"id": "alb%d" % i, "title": title, "version": None, "track_count": 9, "duration": 1979, "parental_warning": False,
            "image": {"small": COVER.replace("600", "230"), "thumbnail": COVER.replace("600", "50"), "large": COVER},
            "artists": [{"id": 24635644 + i, "name": artist, "roles": ["main-artist"]}], "label": {"id": 1, "name": "L"},
            "genre": {"id": 85, "name": "Jazz", "path": [80, 85]}, "dates": {"original": date, "stream": date},
            "awards": [{"id": 88, "name": n, "awarded_at": date} for n in awards],
            "audio_info": {"maximum_sampling_rate": 88.2, "maximum_bit_depth": bits, "maximum_channel_count": 2},
            "rights": {"streamable": True, "hires_streamable": hires, "previewable": True}, "ai_generated": False}


def plist(i, tags=(("advent", "Noël"),)):
    return {"id": 1621580 + i, "name": "Noël Jazz %d" % i, "owner": {"id": 5, "name": "Qobuz"}, "description": "x", "duration": 23584, "tracks_count": 105,
            "image": {"rectangle": "https://static.qobuz.com/images/playlists/1_rectangle.jpg", "covers": ["https://static.qobuz.com/images/covers/za/2h/l2h9yoec62hza_300.jpg"]},
            "genres": [{"id": 80, "name": "Jazz", "path": [80]}], "tags": [{"id": 33, "slug": s, "name": n} for s, n in tags]}


def artist(i, name="Herbie Hancock", fav=1558104082):
    h = ("%032x" % (0xabc0 + i))
    return {"id": 10118 + i, "name": name, "albums_count": 1327, "slug": "s", "favorited_at": fav,
            "image": {"small": "https://static.qobuz.com/images/artists/covers/small/%s.jpg" % h, "large": "https://static.qobuz.com/images/artists/covers/large/%s.jpg" % h}}


def release(i, date, title="Head Hunters"):
    r = disc(100 + i, title, 16, False, date, "Herbie Hancock", ())
    r.update(release_type="album", tracks_count=r.pop("track_count"))
    r["artist"] = {"id": 10118, "name": {"display": "Herbie Hancock"}}
    return r


INDEX = {"containers": {
    "new_releases": {"id": "newReleases", "data": {"has_more": True, "items": [disc(1), disc(2, "Plain", 16, False)]}},
    "qobuzissims": {"id": "qobuzissims", "data": {"has_more": True, "items": [disc(3)]}},
    "ideal_discography": {"id": "idealDiscography", "data": {"has_more": True, "items": [disc(4, awards=("Discothèque Idéale Qobuz",))]}},
    "album_of_the_week": {"id": "albumOfTheWeek", "data": {"has_more": True, "items": [disc(5, "GTA", awards=("Album de la semaine Qobuz",))]}},
    "most_streamed": {"id": "mostStreamed", "data": {"has_more": True, "items": [disc(6)]}},
    "press_awards": {"id": "pressAwards", "data": {"has_more": True, "items": [disc(7)]}},
    "playlists": {"id": "playlists", "data": {"has_more": True, "items": [plist(1), plist(2, ())]}},
    "playlists_tags": {"id": "playlistsTags", "data": {"has_more": False, "items": [{"id": 33, "slug": "advent", "name": "Noël"}, {"id": 34, "slug": "jazz", "name": "Jazz"}]}},
    "banners": {"id": "banners", "data": {"has_more": False, "items": []}}}}


def answers(**over):
    a = {"discover/index": INDEX,
         "favorite/getUserFavorites": lambda url, body: ({"albums": {"items": [Q.ALBUM], "total": 1, "offset": 0, "limit": 20}} if "type=albums" in url else
                                                         {"artists": {"items": [artist(0, "Old Fav", 1000), artist(1, "New Fav", 2000), artist(2, "Mid Fav", 1500)], "total": 3, "offset": 0, "limit": 30},
                                                          "user": {"id": 1, "login": "someone@example.org"}}),
         "artist/getReleasesList": lambda url, body: {"has_more": True, "items": [release(int(url.split("artist_id=")[1].split("&")[0]) % 10, "2026-0%d-01" % (int(url.split("artist_id=")[1].split("&")[0]) % 9 + 1)),
                                                                                  release(50, "2021-09-10", "Old one")]},
         "artist/getSimilarArtists": lambda url, body: {"artists": {"items": [artist(int(url.split("artist_id=")[1].split("&")[0]) % 100 + 7, "Sim"), artist(1, "New Fav")], "total": 53, "offset": 0, "limit": 12}},
         "artist/page": {"id": 10119, "name": {"display": "New Fav"}, "images": {"portrait": {"hash": "a" * 32, "format": "jpg"}},
                         "releases": [{"type": "epSingle", "has_more": False, "items": [release(60, "2025-01-01", "EP")]}, {"type": "album", "has_more": True, "items": [release(61, "2024-01-01", "Big album")]}],
                         "similar_artists": {"items": []}, "top_tracks": [Q.page_track(9000 + k, 10119, "New Fav") for k in range(6)]},
         "album/getFeatured": lambda url, body: {"albums": {"items": [Q.ALBUM], "total": 485, "offset": 0, "limit": 30}},
         "discover/albumOfTheWeek": {"has_more": True, "items": [disc(5), disc(8)]},
         "playlist/getFeatured": lambda url, body: {"playlists": {"items": [dict(plist(3), tags=[{"slug": "advent", "name_json": json.dumps({"fr": "Noël", "en": "Christmas"})}])], "total": 6795, "offset": 0, "limit": 30}}}
    a.update(over)
    return a


def make(**over):
    s, client, fake, clk, _ = Q.make(answers(**over))
    return qobuz.QobuzCatalog(client, clock=clk), fake, clk


def memory_store():
    box = {}
    return ("mem", lambda p, d: box.__setitem__("d", json.loads(json.dumps(d))), lambda p: box.get("d")), box


def listening(cat, clk, tracks):
    """tracks: [(artist id or None, artist name, album id, days ago)] listened to, into a QobuzListens kept in memory."""
    store, box = memory_store()
    cat.listens = qobuz.QobuzListens("mem", store[1], store[2], clock=clk)
    for n, (aid, name, al, days) in enumerate(tracks):
        cat.listens.note({"id": 7000 + n, "artistId": aid, "artist": name, "albumId": al, "album": "Disc " + al, "cover": "/api/qobuz/cover/zz%s?s=320" % al, "quality": "hires"},
                         at=clk() - days * 86400)
    cat.resolver_store = memory_store()[0]
    return box


def keys(res):
    return [x["key"] for x in res["shelves"]]


def http(code, msg="x"):
    def f(url, body):
        raise urllib.error.HTTPError(url, code, msg, {}, io.BytesIO(b'{"message":"no"}'))
    return f


class Home(unittest.TestCase):
    def test_home_comes_from_one_index_call(self):
        cat, fake, _ = make()
        r = cat.shelves("home", "fr")
        self.assertEqual(keys(r), ["new", "playlists", "ideal", "tags"])
        self.assertEqual([b[0] for b in fake.bodies], ["discover/index"])
        new = r["shelves"][0]["items"][0]
        self.assertEqual((new["id"], new["title"], new["artist"], new["quality"], new["date"], new["year"], new["tracks"]), ("alb1", "The Meeting", "AMG", "hires", "2026-12-11", 2026, 9))
        self.assertEqual(new["format"], {"bits": 24, "rate": 88200})
        self.assertTrue(new["cover"].startswith("/api/qobuz/cover/cyvigaa8g24sa?s="))
        self.assertEqual(r["shelves"][0]["items"][1]["quality"], "lossless")
        pl = r["shelves"][1]["items"]
        self.assertEqual(pl[0]["tags"], [{"slug": "advent", "name": "Noël"}])
        self.assertEqual(pl[1]["tags"], [])
        self.assertTrue(pl[0]["cover"].startswith("/api/qobuz/cover/l2h9yoec62hza"))
        self.assertEqual(r["shelves"][3]["items"], [{"slug": "advent", "name": "Noël"}, {"slug": "jazz", "name": "Jazz"}])
        cat.shelves("home", "fr")
        self.assertEqual(len(fake.bodies), 1)                  # kept in memory

    def test_picks_use_the_discover_album_of_the_week(self):
        cat, fake, _ = make()
        r = cat.shelves("picks")
        self.assertEqual(keys(r), ["aotw", "qobuzissims", "press", "top"])
        self.assertEqual(r["shelves"][0]["kind"], "feature")
        self.assertEqual(r["shelves"][0]["items"][0]["awards"], ["Album de la semaine Qobuz"])
        self.assertEqual([b[0] for b in fake.bodies], ["discover/index"])

    def test_index_refused_falls_back_to_the_older_calls_and_hides_what_fails(self):
        cat, fake, _ = make(**{"discover/index": http(503), "playlist/getTags": {"tags": [{"slug": "advent", "name_json": '{"fr":"Noël","en":"Christmas"}', "is_discover": "true"},
                                                                                         {"slug": "hidden", "name_json": '{"en":"H"}', "is_discover": "false"}]}})
        r = cat.shelves("home", "en")
        self.assertEqual(keys(r), ["new", "playlists", "ideal", "tags"])
        self.assertEqual(r["shelves"][3]["items"], [{"slug": "advent", "name": "Christmas"}])
        self.assertEqual(r["shelves"][1]["items"][0]["tags"], [{"slug": "advent", "name": "Christmas"}])

    def test_a_refused_shelf_is_left_out_not_an_error(self):
        cat, fake, _ = make(**{"discover/index": http(400), "album/getFeatured": http(400), "discover/albumOfTheWeek": http(404), "playlist/getFeatured": {"playlists": {"items": []}}, "playlist/getTags": http(404)})
        self.assertEqual(cat.shelves("home")["shelves"], [])
        self.assertEqual(cat.shelves("picks")["shelves"], [])

    def test_not_connected_and_pause_are_still_errors(self):
        s, client, fake, clk, _ = Q.make(answers(), connected=False)
        cat = qobuz.QobuzCatalog(client, clock=clk)
        with self.assertRaises(qobuz.QobuzError) as c:
            cat.shelves("home")
        self.assertEqual(c.exception.code, "qobuz_not_connected")
        cat, fake, _ = make(**{"discover/index": 403})
        with self.assertRaises(qobuz.QobuzError) as c:
            cat.shelves("home")
        self.assertEqual(c.exception.code, "qobuz_paused")

    def test_releases_of_followed_artists_newest_first(self):
        cat, fake, _ = make()
        r = cat.shelves("releases")
        self.assertEqual(keys(r), ["releases"])
        dates = [a["date"] for a in r["shelves"][0]["items"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        calls = [b[0] for b in fake.bodies]
        self.assertEqual(calls.count("artist/getReleasesList"), 3)
        self.assertEqual(calls.count("favorite/getUserFavorites"), 1)
        first = r["shelves"][0]["items"][0]
        self.assertEqual((first["artist"], first["quality"]), ("Herbie Hancock", "lossless"))
        self.assertIn("release_type=album", fake.calls[1][0])

    def test_no_followed_artists_means_no_personal_shelf(self):
        cat, fake, _ = make(**{"favorite/getUserFavorites": {"artists": {"items": [], "total": 0}}})
        for part in ("releases", "follow"):
            self.assertEqual(cat.shelves(part)["shelves"], [])
        self.assertLessEqual(set(keys(cat.shelves("foryou"))), {"favs"})

    def test_follow_excludes_followed_and_dedupes(self):
        cat, fake, _ = make()
        r = cat.shelves("follow")["shelves"][0]
        ids = [a["id"] for a in r["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn(10119, ids)                           # "New Fav" is followed
        self.assertTrue(all(a["picture"].startswith("/api/qobuz/cover/ar") for a in r["items"]))
        self.assertEqual([b[0] for b in fake.bodies].count("artist/getSimilarArtists"), 2)

    def test_more_pages(self):
        cat, fake, _ = make()
        r = cat.more("new", 30, 30)
        self.assertEqual((r["kind"], r["total"], len(r["items"])), ("albums", 485, 1))
        self.assertIn("type=new-releases", fake.calls[-1][0])
        self.assertIn("offset=30", fake.calls[-1][0])
        r = cat.more("aotw")
        self.assertEqual((r["total"], r["has_more"], len(r["items"])), (None, True, 2))
        r = cat.more("playlists", tag="advent", lang="fr")
        self.assertEqual((r["kind"], r["total"], r["items"][0]["tags"][0]["name"]), ("playlists", 6795, "Noël"))
        self.assertIn("tags=advent", fake.calls[-1][0])
        r = cat.more("similar:10118")
        self.assertEqual(r["kind"], "artists")
        for bad in ("nope", "similar:x"):
            with self.assertRaises(ValueError):
                cat.more(bad)
        with self.assertRaises(ValueError):
            cat.more("playlists", tag="a b;")
        with self.assertRaises(ValueError):
            cat.shelves("zzz")

    def test_only_get_calls_and_no_secret_in_urls(self):
        cat, fake, _ = make()
        for part in ("home", "picks", "releases", "follow", "foryou"):
            cat.shelves(part)
        self.assertTrue(all(b[2] == "GET" for b in fake.bodies))
        self.assertTrue(all("tok-1234567890" not in c[0] for c in fake.calls))


def search_answer(url, body):
    q = urllib.parse.unquote_plus(url.split("query=")[1].split("&")[0])
    ids = {"local band": 31001, "other local": 31002, "third local": 31003, "fourth local": 31004}
    return {"artists": {"items": [{"id": ids[q], "name": q.title()}] if q in ids else [{"id": 1, "name": "Someone Else"}]}}


class ForYou(unittest.TestCase):
    def build(self, tracks, **over):
        cat, fake, clk = make(**dict({"catalog/search": search_answer}, **over))
        clk.t = 100 * 86400.0 + 5
        listening(cat, clk, tracks)
        return cat, fake, clk

    def test_listens_ranking_recent_first_and_window(self):
        cat, fake, clk = self.build([(10118, "Aa", "x1", 1)] * 1 + [(10119, "Bb", "x2", 30)] * 3 + [(10120, "Old", "x3", 90)] + [(None, "Aa", "x4", 2)])
        got = cat.listens.artists()
        self.assertEqual([r["name"] for r in got], ["Aa", "Bb"])          # Old is out of the 60 days; the nameless id merged into Aa
        self.assertGreater(got[0]["score"], got[1]["score"])               # recent beats three old ones
        self.assertEqual(got[0]["id"], 10118)
        extra = cat.listens.artists(extra=[("Local Band", clk() - 86400, 3.0)])
        self.assertEqual(extra[0]["name"], "Local Band")
        self.assertIsNone(extra[0]["id"])

    def test_note_dedupes_the_same_track(self):
        cat, fake, clk = self.build([])
        t = {"id": 5, "artistId": 1, "artist": "A", "albumId": "al", "album": "T"}
        self.assertTrue(cat.listens.note(t))
        self.assertFalse(cat.listens.note(t))
        clk.t += 3600
        self.assertTrue(cat.listens.note(t))
        self.assertEqual(len(cat.listens.items()), 2)

    def test_rows_from_our_listening(self):
        cat, fake, clk = self.build([(10118 + k, "Name%d" % k, "alb%d" % k, k + 1) for k in range(6)])
        r = cat.shelves("foryou", "fr")
        ks = keys(r)
        self.assertEqual(ks[0], "mix")
        self.assertEqual(ks[1], "listened")
        self.assertEqual({k for k in ks if k.startswith("because")}, {"because1", "because2", "because3"})
        self.assertEqual({k for k in ks if k.startswith("similar")}, {"similar1", "similar2", "similar3"})
        self.assertIn("favs", ks)
        listened = r["shelves"][1]["items"]
        self.assertEqual(listened[0]["id"], "alb0")                      # the latest listened first, no request for it
        self.assertEqual(len(r["shelves"][0]["items"][0]["seeds"]), 3)
        n = len(fake.bodies)
        self.assertLessEqual(n, 12)
        self.assertTrue(all(b[2] == "GET" for b in fake.bodies))
        cat.shelves("foryou", "fr")
        self.assertEqual(len(fake.bodies), n)                              # kept in memory
        simi = [x for x in r["shelves"] if x["key"].startswith("similar")][0]
        self.assertIn("more", simi)
        self.assertTrue(simi["seed"]["name"].startswith("Name"))

    def test_because_skips_albums_already_listened_to(self):
        cat, fake, clk = self.build([(10119, "New Fav", "pa-listened", 1)], **{"artist/page": {"id": 10119, "name": {"display": "New Fav"}, "top_tracks": [],
                                    "releases": [{"type": "album", "items": [release(61, "2024-01-01", "Big album"), dict(release(62, "2023-01-01", "Heard"), id="pa-listened")]}]}})
        r = cat.shelves("foryou")
        b = [x for x in r["shelves"] if x["key"] == "because1"][0]
        self.assertEqual([a["title"] for a in b["items"]], ["Big album"])

    def test_names_are_resolved_a_few_times_and_remembered(self):
        cat, fake, clk = self.build([(None, n, "al%d" % i, i + 1) for i, n in enumerate(["Local Band", "Other Local", "Third Local", "Fourth Local", "Nobody Known"])],
                                    **{"favorite/getUserFavorites": lambda url, body: {"artists": {"items": [], "total": 0}, "albums": {"items": [], "total": 0}}})
        r = cat.shelves("foryou")
        searches = [c for c in fake.calls if "catalog/search" in c[0]]
        self.assertLessEqual(len(searches), 3)
        self.assertLessEqual(len(fake.bodies), 12)
        cat.clear()
        cat.shelves("foryou")                                               # rebuilt: the names already resolved cost nothing more
        self.assertLessEqual(len([c for c in fake.calls if "catalog/search" in c[0]]) - len(searches), 3)
        self.assertEqual(len([c for c in fake.calls if "query=local+band" in c[0]]), 1)     # resolved once, then remembered
        clk.t += 86400                                       # another day: other seeds may need resolving, never more than 3 per view
        before = len([c for c in fake.calls if "catalog/search" in c[0]])
        cat.shelves("foryou")
        self.assertLessEqual(len([c for c in fake.calls if "catalog/search" in c[0]]) - before, 3)

    def test_followed_artists_when_there_is_no_history(self):
        cat, fake, clk = make()
        r = cat.shelves("foryou")
        ks = keys(r)
        self.assertIn("mix", ks)
        self.assertNotIn("listened", ks)
        self.assertTrue(any(k.startswith("because") for k in ks) and any(k.startswith("similar") for k in ks))
        self.assertLessEqual(len(fake.bodies), 12)

    def test_no_seed_no_rows(self):
        cat, fake, clk = make(**{"favorite/getUserFavorites": lambda url, body: {"artists": {"items": [], "total": 0}, "albums": {"items": [], "total": 0}}})
        self.assertEqual(cat.shelves("foryou")["shelves"], [])

    def test_a_refused_row_is_left_out(self):
        cat, fake, clk = make(**{"artist/getSimilarArtists": http(503), "artist/page": http(404), "favorite/getUserFavorites": lambda url, body: {"artists": {"items": [artist(0, "A", 5)], "total": 1}, "albums": {"items": [], "total": 0}}})
        ks = keys(cat.shelves("foryou"))
        self.assertEqual(ks, ["mix"])

    def test_budget_of_twelve_requests(self):
        cat, fake, clk = self.build([(None, "Local Band", "a", 1), (None, "Other Local", "b", 2), (None, "Third Local", "c", 3)] + [(10118 + k, "Id%d" % k, "x%d" % k, k + 3) for k in range(6)])
        cat.shelves("foryou")
        self.assertLessEqual(len(fake.bodies), 12)

    def test_seeds_rotate_by_day_and_stay_within_a_day(self):
        cat, fake, clk = self.build([(10118 + k, "Name%d" % k, "x%d" % k, k + 1) for k in range(8)])
        def seeds(day):
            clk.t = day * 86400.0 + 100
            return [c["name"] for c in cat._candidates(int(clk() // 86400))[:3]]
        self.assertEqual(seeds(200), seeds(200))
        self.assertEqual(len({tuple(seeds(d)) for d in range(200, 212)}) > 1, True)
        a = seeds(300)
        clk.t += 3600
        self.assertEqual([c["name"] for c in cat._candidates(300)[:3]], a)

    def test_mix_is_built_only_when_asked(self):
        cat, fake, clk = make()
        cat.shelves("foryou")
        n = len(fake.bodies)
        self.assertFalse(any("dynamic" in b[0] for b in fake.bodies))
        got = cat.mix(rng=random.Random(1))
        self.assertGreater(len(got["items"]), 3)
        self.assertLessEqual(len(got["items"]), 40)
        self.assertGreater(len(fake.bodies), n)
        self.assertEqual(len({t["id"] for t in got["items"]}), len(got["items"]))

    def test_history_never_in_the_log(self):
        cat, fake, clk = self.build([(10118, "Secret Artist Name", "x1", 1)])
        logged = []
        cat.client.log = lambda *a: logged.append(" ".join(str(x) for x in a))
        cat.shelves("foryou")
        self.assertTrue(any("for-you" in l for l in logged))
        self.assertFalse(any("Secret" in l for l in logged))


class ServerSide(unittest.TestCase):
    def test_local_plays_are_the_librarys_recent_albums(self):
        now = 1_800_000_000
        plays = {"a1": [3, now - 86400], "a2": [1, now - 100 * 86400], "a3": [9, now - 3600]}
        lib = {"a1": {"artist": "Local Band"}, "a2": {"artist": "Long Ago"}, "a3": {"artist": "Busy Band"}}
        with mock.patch.object(S.PLAYS, "get", return_value=plays), mock.patch.object(S.LIB, "album", side_effect=lambda i: lib.get(i)), mock.patch.object(S.time, "time", return_value=now):
            got = S.qobuz_local_plays()
        self.assertEqual(sorted((n, w) for n, _t, w in got), [("Busy Band", 5.0), ("Local Band", 3.0)])      # 60 days; counts capped at 5

    def test_the_mix_play_kind_is_built_on_demand_from_the_catalog(self):
        player = S.QobuzPlayer.__new__(S.QobuzPlayer)
        tracks = [dict(Q.track(i), id=i) if hasattr(Q, "track") else {"id": i, "title": "T%d" % i, "artist": "A", "album": "B", "albumId": "x", "duration": 10, "available": True} for i in (1, 2)]
        calls = []
        player.catalog = types_namespace(mix=lambda: calls.append(1) or {"title": "Seed", "items": tracks})
        key, folder, title, artist, album_id, got = player.build("mix", "now", None)
        self.assertEqual((calls, title, artist, album_id, len(got)), ([1], "Mix", "Seed", None, 2))
        self.assertTrue(key.startswith("mix:") and folder.startswith("o"))


def types_namespace(**kw):
    import types
    return types.SimpleNamespace(**kw)


class Pictures(unittest.TestCase):
    def test_artist_picture_proxy(self):
        h = "157eabb4c9407476e34bf3a784a043ae"
        url = "https://static.qobuz.com/images/artists/covers/large/%s.jpg" % h
        path = qobuz.cover_path(url, 320)
        self.assertEqual(path, "/api/qobuz/cover/ar%s?s=320" % h)
        self.assertEqual(qobuz.cover_url("ar" + h, 320), "https://static.qobuz.com/images/artists/covers/medium/%s.jpg" % h)
        self.assertEqual(qobuz.cover_url("ar" + h, 600), "https://static.qobuz.com/images/artists/covers/large/%s.jpg" % h)
        self.assertTrue(qobuz.IMAGE_RE.match(qobuz.cover_url("ar" + h, 100)))
        self.assertEqual(qobuz.artist_json({"id": 1, "name": {"display": "X"}, "images": {"portrait": {"hash": h, "format": "jpg"}}})["picture"], path)

    def test_cached_artist_picture_file_name(self):
        import tempfile
        got = []
        c = qobuz.QobuzCovers(tempfile.mkdtemp(), lambda u: got.append(u) or b"\xff\xd8x")
        p = c.get("ar" + "a" * 32, 320)
        self.assertTrue(p and p.endswith("-300.jpg"))
        self.assertEqual(got, ["https://static.qobuz.com/images/artists/covers/medium/%s.jpg" % ("a" * 32)])


class Tags(unittest.TestCase):
    def test_tags_of(self):
        self.assertEqual(qobuz.tags_of({"tags": [{"slug": "a", "name_json": '{"fr":"A fr","en":"A en"}'}, {"slug": "b"}, {"name": "x"}]}, "fr"), [{"slug": "a", "name": "A fr"}])
        self.assertEqual(qobuz.tags_of({"tags": [{"slug": "a", "name_json": "{broken"}]}), [])


if __name__ == "__main__":
    unittest.main()
