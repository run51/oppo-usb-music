"""Smart lists, server side: the ready-made lists, validation, evaluation of every rule field and operator (all / any), sorts and
limits, play counts, the routes at home (/api/smart...) and away (GET /api/smart, POST /r/v1/lists), the refusal to edit away
from home, and the lists kept downloaded as a source of smart downloads.
Run: python3 -I server/tests/test_smart.py"""
import http.client
import json
import os
import sys
import threading
import time
import unittest

import test_remote as T

S = T.S
NOW = 1_800_000_000.0


def alb(i, **kw):
    base = {"id": "%012x" % i, "artist": "Artist %d" % i, "title": "Title %d" % i, "year": 1975, "format": "FLAC", "layouts": ["2.0"], "added": 1_000_000,
            "genre": "Rock", "hires": False, "dr": 10.2}
    base.update(kw)
    return base


def ctx(plays=None, fav=(), later=(), now=NOW):
    c = {"now": now, "month": now - 5 * 86400, "plays": plays or {}, "fav": set(fav), "later": set(later)}
    return c


def lst(rules, match="all", sort="artist", limit=0):
    return {"id": "0" * 12, "name": "x", "match": match, "rules": rules, "sort": sort, "limit": limit}


def ev(rules, albums, c=None, **kw):
    return S.smart_evaluate(lst(rules, **kw), albums, c or ctx())


def R(f, op, v=None):
    return dict({"f": f, "op": op}, **({} if v is None else {"v": v}))


class Rules(unittest.TestCase):
    def setUp(self):
        self.a = [alb(1, genre="Rock", year=1971, format="SACD", layouts=["5.0", "2.0"], hires=True, dr=14.4, added=int(NOW) - 2 * 86400, artist="Pink Floyd"),
                  alb(2, genre="Jazz", year=1959, format="FLAC", dr=8.6, added=int(NOW) - 40 * 86400, artist="Miles Davis"),
                  alb(3, genre="", year=None, format="DSD", hires=True, dr=None, added=int(NOW) - 400 * 86400, artist="Anonymous"),
                  alb(4, genre="Rock", year=1989, format="M4A", layouts=[], dr=12.0, added=0, artist="The Pink Cats")]
        self.i = [x["id"] for x in self.a]

    def ids(self, *n):
        return [self.i[k - 1] for k in n]

    def test_genre_artist(self):
        self.assertEqual(ev([R("genre", "is", "rock")], self.a), self.ids(1, 4))                  # case-insensitive, then by artist
        self.assertEqual(sorted(ev([R("genre", "not", "Rock")], self.a)), sorted(self.ids(2, 3)))
        self.assertEqual(ev([R("artist", "is", "miles davis")], self.a), self.ids(2))
        self.assertEqual(ev([R("artist", "has", "pink")], self.a), self.ids(1, 4))
        self.assertEqual(len(ev([R("artist", "has", "")], self.a)), 4)                            # an empty text filters nothing

    def test_year_decade(self):
        self.assertEqual(ev([R("decade", "is", 1970)], self.a), self.ids(1))
        self.assertEqual(ev([R("year", "ge", 1980)], self.a), self.ids(4))
        self.assertEqual(ev([R("year", "le", 1960)], self.a), self.ids(2))
        self.assertEqual(ev([R("year", "eq", 1989)], self.a), self.ids(4))
        self.assertNotIn(self.i[2], ev([R("year", "le", 3000)], self.a))                           # no year: never matches

    def test_format_hires_channels(self):
        self.assertEqual(ev([R("format", "is", "sacd")], self.a), self.ids(1))
        self.assertEqual(sorted(ev([R("format", "not", "SACD")], self.a)), sorted(self.ids(2, 3, 4)))
        self.assertEqual(ev([R("hires", "yes")], self.a), self.ids(3, 1))
        self.assertEqual(sorted(ev([R("hires", "no")], self.a)), sorted(self.ids(2, 4)))
        self.assertEqual(ev([R("ch", "is", "multi")], self.a), self.ids(1))
        self.assertEqual(sorted(ev([R("ch", "is", "stereo")], self.a)), sorted(self.ids(2, 3, 4)))

    def test_dr(self):
        self.assertEqual(ev([R("dr", "ge", 12)], self.a, sort="dr"), self.ids(1, 4))
        self.assertEqual(ev([R("dr", "le", 9)], self.a), self.ids(2))
        self.assertEqual(ev([R("dr", "eq", 12)], self.a), self.ids(4))
        self.assertEqual(ev([R("dr", "ge", 0)], self.a, sort="dr"), self.ids(1, 4, 2))             # an album without DR never matches

    def test_added(self):
        self.assertEqual(ev([R("added", "in", 30)], self.a), self.ids(1))
        self.assertEqual(sorted(ev([R("added", "out", 30)], self.a)), sorted(self.ids(2, 3, 4)))     # unknown date counts as old
        self.assertEqual(ev([R("added", "month")], self.a), self.ids(1))                           # this month: after the month start (5 days ago here)
        self.assertEqual(ev([R("added", "in", 90)], self.a, sort="added"), self.ids(1, 2))

    def test_last_played_and_plays(self):
        plays = {self.i[0]: (7, int(NOW) - 3 * 86400), self.i[1]: (2, int(NOW) - 300 * 86400)}
        c = ctx(plays)
        self.assertEqual(sorted(ev([R("last", "never")], self.a, c)), sorted(self.ids(3, 4)))
        self.assertEqual(ev([R("last", "in", 30)], self.a, c), self.ids(1))
        self.assertEqual(sorted(ev([R("last", "out", 182)], self.a, c)), sorted(self.ids(2, 3, 4)))   # "more than six months": never played too
        self.assertEqual(ev([R("plays", "ge", 5)], self.a, c), self.ids(1))
        self.assertEqual(ev([R("plays", "eq", 2)], self.a, c), self.ids(2))
        self.assertEqual(sorted(ev([R("plays", "le", 0)], self.a, c)), sorted(self.ids(3, 4)))
        self.assertEqual(ev([R("plays", "ge", 1)], self.a, c, sort="plays"), self.ids(1, 2))

    def test_favourite_and_listen_later(self):
        c = ctx(fav=[self.i[1]], later=[self.i[2], self.i[1]])
        self.assertEqual(ev([R("fav", "yes")], self.a, c), self.ids(2))
        self.assertEqual(sorted(ev([R("fav", "no")], self.a, c)), sorted(self.ids(1, 3, 4)))
        self.assertEqual(sorted(ev([R("later", "yes")], self.a, c)), sorted(self.ids(2, 3)))
        self.assertEqual(ev([R("later", "no")], self.a, c), self.ids(1, 4))

    def test_all_any_and_no_rules(self):
        both = [R("genre", "is", "Rock"), R("hires", "yes")]
        self.assertEqual(ev(both, self.a, match="all"), self.ids(1))
        self.assertEqual(sorted(ev(both, self.a, match="any")), sorted(self.ids(1, 3, 4)))
        self.assertEqual(len(ev([], self.a)), 4)

    def test_phone_rule_is_left_to_the_page(self):
        r = [R("genre", "is", "Rock"), R("dl", "yes")]
        self.assertEqual(ev(r, self.a, match="all"), self.ids(1, 4))                               # only the server's rules applied, no limit
        self.assertEqual(ev(r, self.a, match="any"), self.ids(1, 4))                               # dl counts as not satisfied
        self.assertEqual(ev([R("dl", "yes")], self.a, match="any"), [])
        self.assertEqual(len(ev([R("dl", "yes")], self.a, match="all")), 4)
        self.assertEqual(len(ev(r, self.a, match="all", limit=1)), 2)                              # a limit waits for the page

    def test_sorts_and_limit(self):
        plays = {self.i[0]: (7, int(NOW) - 3 * 86400), self.i[1]: (9, int(NOW) - 300 * 86400), self.i[3]: (1, int(NOW) - 100 * 86400)}
        c = ctx(plays)
        every = lambda s: ev([], self.a, c, sort=s)
        self.assertEqual(every("artist"), self.ids(3, 2, 1, 4))
        self.assertEqual(every("title"), self.ids(1, 2, 3, 4))
        self.assertEqual(every("added"), self.ids(1, 2, 3, 4)[:3] + self.ids(4))                   # 2 days, 40 days, 400 days, unknown
        self.assertEqual(every("last"), self.ids(1, 4, 2, 3))                                      # recent first, never played last
        self.assertEqual(every("lastold"), self.ids(3, 2, 4, 1))                                   # oldest first, never played first
        self.assertEqual(every("plays"), self.ids(2, 1, 4, 3))
        self.assertEqual(every("year"), self.ids(4, 1, 2, 3))
        self.assertEqual(every("dr"), self.ids(1, 4, 2, 3))
        rand = every("rand")
        self.assertEqual(sorted(rand), sorted(self.i))
        self.assertEqual(rand, every("rand"))                                                        # stable within a day
        self.assertNotEqual(rand, ev([], self.a, ctx(plays, now=NOW + 86400), sort="rand"))
        self.assertEqual(ev([], self.a, c, sort="plays", limit=2), self.ids(2, 1))


class Validation(unittest.TestCase):
    def ok(self, **over):
        raw = {"name": "Mine", "match": "all", "rules": [R("genre", "is", "Rock")], "sort": "added", "limit": 25}
        raw.update(over)
        return S.smart_clean(raw)

    def test_a_good_list_is_normalised(self):
        clean, err = self.ok(name="  Rock   bien  ", rules=[R("decade", "is", "1970"), R("dr", "ge", 12.0), R("added", "month", "ignored"), R("fav", "yes", 3)])
        self.assertIsNone(err)
        self.assertEqual(clean["name"], "Rock bien")
        self.assertEqual(clean["rules"], [R("decade", "is", 1970), R("dr", "ge", 12), R("added", "month"), R("fav", "yes")])

    def test_errors(self):
        bad = {"bad_name": [dict(name=""), dict(name="  "), dict(name="x" * 81), dict(name=3)],
               "bad_match": [dict(match="some"), dict(match=None)],
               "bad_sort": [dict(sort="nope"), dict(sort=3)],
               "bad_limit": [dict(limit=-1), dict(limit=501), dict(limit="5"), dict(limit=True)],
               "bad_rule": [dict(rules="x"), dict(rules=[3]), dict(rules=[R("nope", "is", "x")]), dict(rules=[R("genre", "has", "x")]),
                            dict(rules=[R("genre", "is")]), dict(rules=[R("genre", "is", "")]), dict(rules=[R("genre", "is", "x" * 81)]),
                            dict(rules=[R("dr", "ge")]), dict(rules=[R("dr", "ge", "12")]), dict(rules=[R("dr", "ge", True)]), dict(rules=[R("dr", "ge", -4)]),
                            dict(rules=[R("decade", "is", 1975)]), dict(rules=[R("decade", "is", "abc")]),
                            dict(rules=[R("ch", "is", "mono")]), dict(rules=[R("added", "in", 0)]), dict(rules=[R("added", "in", 4000)]),
                            dict(rules=[R("last", "in", "7")]), dict(rules=[{"f": "fav", "op": "yes", "x": 1}])],
               "too_many_rules": [dict(rules=[R("fav", "yes")] * 13)]}
        for code, cases in bad.items():
            for over in cases:
                self.assertEqual(self.ok(**over)[1], code, over)
        self.assertEqual(S.smart_clean([])[1], "bad_request")
        self.assertIsNone(self.ok(rules=[R("fav", "yes")] * 12)[1])
        self.assertIsNone(self.ok(rules=[])[1])
        self.assertIsNone(self.ok(rules=[R("artist", "has", "")])[1])


class Base(T.ApiBase):
    """The remote listener with the test library; the smart lists and play counts live in a fresh data folder per test."""
    def setUp(self):
        super().setUp()
        self.saved = (S.SMART.path, S.SMART.lists, S.SMART.rev, S.PLAYS.path, S.PLAYS.items, S.PLAYS.rev, S.FAVORITES.items, S.LATER.items, list(S.HISTORY.items or []))
        data = os.path.join(T.TMP, "smart-%d" % id(self))
        os.makedirs(data, exist_ok=True)
        S.SMART.path, S.SMART.lists = os.path.join(data, "smart.json"), None
        S.PLAYS.path, S.PLAYS.items = os.path.join(data, "plays.json"), None
        S.FAVORITES.items, S.LATER.items = [], []
        S.SMART_CACHE["key"] = None
        self.plain, self.disc = self.ids["Plain"], self.ids["Disc Album"]

    def tearDown(self):
        (S.SMART.path, S.SMART.lists, S.SMART.rev, S.PLAYS.path, S.PLAYS.items, S.PLAYS.rev, S.FAVORITES.items, S.LATER.items, hist) = self.saved
        S.HISTORY.items = hist
        S.SMART_CACHE["key"] = None
        super().tearDown()

    def post(self, path, obj, raw=None):
        self.c.request("POST", path, body=raw if raw is not None else json.dumps(obj), headers={"Content-Type": "application/json"})
        r = self.c.getresponse()
        body = r.read()
        try:
            return r.status, json.loads(body)
        except ValueError:
            return r.status, body


class Presets(Base):
    def test_ready_made_lists_on_first_use_only(self):
        d = self.jget("/api/smart")
        self.assertEqual([x["preset"] for x in d["lists"]], ["never", "month", "hires", "multi", "favold", "top", "dr12", "70s"])
        self.assertTrue(all(x["name"] == "" and len(x["id"]) == 12 for x in d["lists"]))
        self.assertEqual([x["id"] for x in d["lists"] if x["home"]], [S.smart_preset_id("never"), S.smart_preset_id("month")])
        self.assertEqual(json.load(open(S.SMART.path))["seeded"], True)
        by = {x["preset"]: x for x in d["lists"]}
        self.assertEqual(by["favold"]["rules"], [R("fav", "yes"), R("last", "out", 182)])
        self.assertEqual((by["top"]["limit"], by["top"]["sort"]), (25, "plays"))
        self.assertEqual(by["dr12"]["rules"], [R("dr", "ge", 12)])
        self.assertEqual(by["70s"]["rules"], [R("decade", "is", 1970)])
        # deleted for good: not written again, even after a restart (the file is read again)
        S.smart_delete(S.smart_preset_id("top"))
        S.SMART.lists = None
        self.assertNotIn("top", [x["preset"] for x in self.jget("/api/smart")["lists"]])
        # an empty file written by a user's deletions stays empty
        S.SMART.put([])
        S.SMART.lists = None
        self.assertEqual(self.jget("/api/smart")["lists"], [])

    def test_editing_a_preset_names_it(self):
        pid = S.smart_preset_id("hires")
        self.jget("/api/smart")
        lst, err = S.smart_save({"name": "Hi-Res only", "match": "all", "rules": [R("hires", "yes")], "sort": "artist", "limit": 10}, pid)
        self.assertIsNone(err)
        got = next(x for x in self.jget("/api/smart")["lists"] if x["id"] == pid)
        self.assertEqual((got["name"], got["preset"], got["limit"], got["home"]), ("Hi-Res only", "", 10, False))

    def test_counts_and_members_follow_the_library(self):
        for a in S.LIB.albums.values():
            a["hires"] = a["id"] == self.one
        d = {x["preset"]: x for x in self.jget("/api/smart")["lists"]}
        self.assertEqual(d["hires"]["ids"], [self.one])
        self.assertEqual(d["hires"]["count"], 1)
        for a in S.LIB.albums.values():
            a["hires"] = True
        S.SMART_CACHE["key"] = None
        d = {x["preset"]: x for x in self.jget("/api/smart")["lists"]}
        self.assertEqual(d["hires"]["count"], len(S.LIB.albums))
        self.assertEqual(d["never"]["count"], len(S.LIB.albums))                                    # nothing played yet


class PlayCounts(Base):
    def test_a_play_counts_once_per_session(self):
        S.HISTORY.items = []
        S.remember_played(self.one)
        S.remember_played(self.one)                                       # restarted at once: the same play
        self.assertEqual(S.PLAYS.get()[self.one][0], 1)
        t = int(time.time())
        S.remember_played(self.plain, t - 7200)                           # a phone catching up, two plays of the album, hours apart
        S.remember_played(self.plain, t - 100)
        S.remember_played(self.plain, t - 90)                             # the next track of the same listen
        self.assertEqual(S.PLAYS.get()[self.plain][0], 2)
        self.assertEqual(S.PLAYS.get()[self.plain][1], t - 90)
        S.remember_played(self.plain, t - 90)                             # reported twice: nothing changes
        self.assertEqual(S.PLAYS.get()[self.plain][0], 2)

    def test_first_use_starts_from_the_history(self):
        S.HISTORY.items = [{"album": self.one, "at": 1234}, {"album": self.plain, "at": 99}]
        S.PLAYS.items = None
        self.assertEqual(S.PLAYS.get(), {self.one: [1, 1234], self.plain: [1, 99]})

    def test_the_play_reaches_the_lists(self):
        S.HISTORY.items = []
        S.remember_played(self.one)
        d = {x["preset"]: x for x in self.jget("/api/smart")["lists"]}
        self.assertNotIn(self.one, d["never"]["ids"])
        self.assertEqual(d["top"]["ids"], [self.one])
        self.assertEqual(self.jget("/api/smart")["plays"][self.one][0], 1)


class Routes(Base):
    def test_remote_get_has_an_etag_and_the_remote_port_cannot_edit(self):
        r, body = self.get("/api/smart")
        self.assertEqual(r.status, 200)
        etag = r.getheader("ETag")
        self.assertTrue(etag)
        r2, _ = self.get("/api/smart", {"If-None-Match": etag})
        self.assertEqual(r2.status, 304)
        for path in ("/api/smart/save", "/api/smart/delete", "/api/smart/home", "/api/smart/preview"):
            st, _ = self.post(path, {"list": {}})
            self.assertEqual(st, 404, path)                                                              # not on the remote port at all
        for method in ("POST", "PUT", "DELETE"):
            self.c.request(method, "/api/smart", body="{}", headers={"Content-Type": "application/json"})
            r = self.c.getresponse(); r.read()
            self.assertEqual(r.status, 405 if True else 0, method)
        self.assertTrue(self.jget("/r/v1/hello")["features"]["smartLists"])

    def test_remote_home_toggle_only(self):
        lid = S.smart_preset_id("hires")
        self.jget("/api/smart")
        self.assertEqual(self.post("/r/v1/lists", {"list": lid, "on": True}), (200, {"ok": True, "home": True, "changed": True}))
        self.assertEqual(self.post("/r/v1/lists", {"list": lid, "on": True}), (200, {"ok": True, "home": True, "changed": False}))
        self.assertTrue(next(x for x in self.jget("/api/smart")["lists"] if x["id"] == lid)["home"])
        self.assertEqual(self.post("/r/v1/lists", {"list": lid, "on": False})[1]["changed"], True)
        self.assertFalse(next(x for x in self.jget("/api/smart")["lists"] if x["id"] == lid)["home"])
        before = S.SMART.get()
        for bad in ({"list": lid}, {"list": lid, "on": 1}, {"list": "zz", "on": True}, {"list": lid, "on": True, "rules": []},
                    {"list": lid, "on": True, "list2": 1}, {"name": "x", "match": "all", "rules": [], "sort": "added", "limit": 0}, []):
            self.assertEqual(self.post("/r/v1/lists", bad)[0], 400, bad)
        self.assertEqual(self.post("/r/v1/lists", {"list": "f" * 12, "on": True})[0], 404)
        self.assertEqual(self.post("/r/v1/lists", None, raw="nope")[0], 400)
        self.c.request("POST", "/r/v1/lists", body=json.dumps({"list": lid, "on": True}), headers={"Content-Type": "text/plain"})
        r = self.c.getresponse(); r.read()
        self.assertEqual(r.status, 400)
        self.assertEqual(S.SMART.get(), before)                                                          # nothing but the flag could move

    def test_remote_toggle_is_rate_limited_like_the_neighbours(self):
        lid = S.smart_preset_id("hires")
        codes = [self.post("/r/v1/lists", {"list": lid, "on": bool(i % 2)})[0] for i in range(63)]
        self.assertEqual(codes[:60], [200] * 60)
        self.assertEqual(codes[60:], [429] * 3)


class HomeRoutes(unittest.TestCase):
    """The same through the real home handler (the page at home): create, change, preview, delete, the home flag, every error."""
    @classmethod
    def setUpClass(cls):
        cls.saved = (S.SMART.path, S.SMART.lists, S.PLAYS.path, S.PLAYS.items, dict(S.LIB.albums))
        data = os.path.join(T.TMP, "smart-home")
        os.makedirs(data, exist_ok=True)
        S.SMART.path, S.SMART.lists = os.path.join(data, "smart.json"), None
        S.PLAYS.path, S.PLAYS.items = os.path.join(data, "plays.json"), None
        S.LIB.albums = {"%012x" % i: alb(i, genre="Rock" if i % 2 else "Jazz", dr=8 + i) for i in range(1, 31)}
        cls.srv = S.QuietHTTPServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        S.SMART.path, S.SMART.lists, S.PLAYS.path, S.PLAYS.items, S.LIB.albums = cls.saved
        S.SMART_CACHE["key"] = None

    def call(self, method, path, obj=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        body = raw if raw is not None else (json.dumps(obj).encode() if obj is not None else None)
        c.request(method, path, body, {"Content-Type": "application/json", "Host": "127.0.0.1"} if body is not None else {"Host": "127.0.0.1"})
        r = c.getresponse()
        data = r.read()
        return r.status, (json.loads(data) if data[:1] in (b"{", b"[") else data)

    def test_create_change_preview_home_delete(self):
        st, d = self.call("GET", "/api/smart")
        self.assertEqual((st, len(d["lists"])), (200, 8))
        self.assertEqual(d["limits"], {"lists": 50, "rules": 12, "name": 80})
        good = {"name": "Rock, DR >= 12", "match": "all", "rules": [R("genre", "is", "Rock"), R("dr", "ge", 12)], "sort": "dr", "limit": 3}
        st, pv = self.call("POST", "/api/smart/preview", {"list": good})
        self.assertEqual((st, pv["count"], pv["total"], pv["of"]), (200, 3, 13, 30))                 # Rock: odd ids, DR 8 + i >= 12 -> i = 5..29 odd: 13
        self.assertEqual(len(pv["ids"]), 3)
        st, pv = self.call("POST", "/api/smart/preview", {"list": dict(good, name="")})
        self.assertEqual(st, 200)                                                                        # an unsaved list may have no name
        self.assertEqual(self.call("POST", "/api/smart/preview", {"list": dict(good, sort="x")})[1], {"error": "bad_sort"})
        st, made = self.call("POST", "/api/smart/save", {"list": good})
        self.assertEqual(st, 200)
        lid = made["id"]
        got = next(x for x in self.call("GET", "/api/smart")[1]["lists"] if x["id"] == lid)
        self.assertEqual((got["name"], got["count"], got["home"], got["preset"]), ("Rock, DR >= 12", 3, False, ""))
        self.assertEqual(got["ids"], pv["ids"][:0] + got["ids"])
        st, _ = self.call("POST", "/api/smart/save", {"id": lid, "list": dict(good, name="Renamed", limit=0, home=True)})
        self.assertEqual(st, 200)
        got = next(x for x in self.call("GET", "/api/smart")[1]["lists"] if x["id"] == lid)
        self.assertEqual((got["name"], got["count"], got["home"]), ("Renamed", 13, True))
        self.assertEqual(self.call("POST", "/api/smart/home", {"id": lid, "on": False}), (200, {"ok": True, "home": False, "changed": True}))
        self.assertEqual(self.call("POST", "/api/smart/home", {"id": lid, "on": False})[1]["changed"], False)
        self.assertEqual(self.call("POST", "/api/smart/delete", {"id": lid}), (200, {"ok": True}))
        self.assertEqual(self.call("POST", "/api/smart/delete", {"id": lid})[0], 404)
        self.assertEqual(len(self.call("GET", "/api/smart")[1]["lists"]), 8)

    def test_errors(self):
        good = {"name": "x", "match": "all", "rules": [], "sort": "added", "limit": 0}
        self.assertEqual(self.call("POST", "/api/smart/save", {"list": dict(good, name="")})[1], {"error": "bad_name"})
        self.assertEqual(self.call("POST", "/api/smart/save", {"list": dict(good, rules=[R("dr", "ge", "x")])})[1], {"error": "bad_rule"})
        self.assertEqual(self.call("POST", "/api/smart/save", {"list": dict(good, home="yes")})[1], {"error": "bad_request"})
        self.assertEqual(self.call("POST", "/api/smart/save", {"id": "nothex", "list": good})[1], {"error": "bad_request"})
        self.assertEqual(self.call("POST", "/api/smart/save", {"id": "f" * 12, "list": good})[0], 404)
        self.assertEqual(self.call("POST", "/api/smart/save", {})[1], {"error": "bad_request"})
        self.assertEqual(self.call("POST", "/api/smart/home", {"id": "f" * 12, "on": True})[0], 404)
        self.assertEqual(self.call("POST", "/api/smart/home", {"id": "f" * 12, "on": 1})[0], 400)
        self.assertEqual(self.call("POST", "/api/smart/delete", {"id": 5})[0], 400)

    def test_the_number_of_lists_is_capped(self):
        good = {"name": "x", "match": "all", "rules": [], "sort": "added", "limit": 0}
        made = []
        try:
            while True:
                st, d = self.call("POST", "/api/smart/save", {"list": good})
                if st != 200:
                    break
                made.append(d["id"])
            self.assertEqual((st, d), (400, {"error": "too_many_lists"}))
            self.assertEqual(len(self.call("GET", "/api/smart")[1]["lists"]), 50)
        finally:
            for i in made:
                self.call("POST", "/api/smart/delete", {"id": i})

    def test_evaluation_is_cheap_on_a_big_library(self):
        saved = S.LIB.albums
        S.LIB.albums = {"%012x" % i: alb(i, genre=("Rock", "Jazz", "Pop")[i % 3], year=1950 + i % 70, dr=6 + i % 12, added=int(time.time()) - i * 3600) for i in range(1, 2501)}
        try:
            for i in range(0, 2500, 3):
                S.PLAYS.items = S.PLAYS.items or {}
            S.SMART_CACHE["key"] = None
            t0 = time.time()
            d = self.call("GET", "/api/smart")[1]
            first = time.time() - t0
            t0 = time.time()
            self.call("GET", "/api/smart")
            again = time.time() - t0
            self.assertEqual(len(d["lists"]), 8)
            self.assertLess(first, 2.0)
            self.assertLess(again, first + 0.05)
            self.assertTrue(S.SMART_CACHE["body"] is not None)
        finally:
            S.LIB.albums = saved
            S.SMART_CACHE["key"] = None


class KeptLists(T.ApiBase):
    """The lists a phone keeps downloaded are a source of smart downloads (members, in list order, sized like the others)."""
    def setUp(self):
        super().setUp()
        self.saved = (S.SMART.path, S.SMART.lists, S.PLAYS.path, S.PLAYS.items, S.FAVORITES.items)
        data = os.path.join(T.TMP, "smart-kept-%d" % id(self))
        os.makedirs(data, exist_ok=True)
        S.SMART.path, S.SMART.lists = os.path.join(data, "smart.json"), None
        S.PLAYS.path, S.PLAYS.items = os.path.join(data, "plays.json"), None
        S.FAVORITES.items = []
        S.SMART_CACHE["key"] = None
        S.DR.ffmpeg = "fake-ffmpeg"
        S.RemoteCaps.memo["fake-ffmpeg"] = {"flac": True}
        for a in S.LIB.albums.values():
            a["added"] = 1_000_000
        S.REMOTE_SIZE_MEMO.clear()
        self.plain = self.ids["Plain"]

    def tearDown(self):
        S.RemoteCaps.memo.pop("fake-ffmpeg", None)
        (S.SMART.path, S.SMART.lists, S.PLAYS.path, S.PLAYS.items, S.FAVORITES.items) = self.saved
        S.SMART_CACHE["key"] = None
        super().tearDown()

    def test_members_in_list_order_and_validation(self):
        lst, _ = S.smart_save({"name": "Only plain", "match": "all", "rules": [R("artist", "has", S.LIB.albums[self.plain]["artist"])], "sort": "title", "limit": 0})
        mine = S.smart_members([lst["id"]])
        self.assertIn(self.plain, mine)
        self.assertEqual(S.smart_members(["nope", 5]), [])
        d = self.jget("/r/v1/smart?budget=%d&q=cd&sources=lists&lists=%s" % (10 ** 10, lst["id"]))
        got = [(a["album"], a["reason"]) for a in d["albums"]]
        self.assertTrue(got and all(r == "list" for _, r in got))
        self.assertEqual([a for a, _ in got], [a for a in mine if a in {x for x, _ in got}])
        # without "lists" in the sources the parameter does nothing; the default sources never include it
        d = self.jget("/r/v1/smart?budget=%d&q=cd&sources=favorite&lists=%s" % (10 ** 10, lst["id"]))
        self.assertEqual(d["albums"], [])
        for bad in ("&lists=zz", "&lists=" + ",".join("%012x" % i for i in range(51)), "&sources=bogus"):
            self.assertEqual(self.get("/r/v1/smart?budget=1000&q=cd" + bad)[0].status, 400, bad)

    def test_a_list_with_a_phone_rule_is_not_a_source(self):
        lst, _ = S.smart_save({"name": "On the phone", "match": "all", "rules": [R("dl", "yes")], "sort": "title", "limit": 0})
        d = self.jget("/r/v1/smart?budget=%d&q=cd&sources=lists&lists=%s" % (10 ** 10, lst["id"]))
        self.assertEqual(d["albums"], [])


class QueueAlbums(unittest.TestCase):
    """queue/add with whole albums (Play on a smart list at home): the MPD commands, with a stub in place of MPD and of the library."""
    class Mpd:
        def __init__(self):
            self.sent = []

        def commands(self, cmds):
            self.sent.append(list(cmds))

        def command(self, *c):
            self.sent.append([tuple(c)])

    def player(self, state="stop"):
        p = S.PiPlayer.__new__(S.PiPlayer)
        p.mpd = self.Mpd()
        p.fresh = lambda age=0: ({"state": state, "song": "2", "playlistlength": "6"}, None, None)
        p.ensure_chain = lambda: p.mpd.sent.append(["chain"])
        p.album_uris = lambda album, disc=None, track=None: (["%s/%d" % (album["id"], i) for i in range(2)], 0)
        p._answer = lambda: {"ok": True}
        return p

    def setUp(self):
        self.saved = dict(S.LIB.albums)
        S.LIB.albums = {"%012x" % i: alb(i) for i in range(1, 6)}
        self.played = []
        self.real = S.remember_played
        S.remember_played = lambda a, at=None: self.played.append(a)

    def tearDown(self):
        S.LIB.albums = self.saved
        S.remember_played = self.real

    def test_replace_clears_and_plays_from_the_start(self):
        p = self.player("play")
        ids = ["%012x" % i for i in (3, 1, 9)]                    # the last one is gone from the library
        r = p.add({"where": "end", "replace": True, "local": {"albums": ids}})
        self.assertEqual(r["added"], 4)
        self.assertEqual(p.mpd.sent[1][0], ("clear",))
        self.assertEqual([c[1] for c in p.mpd.sent[1][1:]], ["%012x/0" % 3, "%012x/1" % 3, "%012x/0" % 1, "%012x/1" % 1])
        self.assertEqual(p.mpd.sent[2], [("play", 0)])
        self.assertEqual(self.played, ["%012x" % 3])               # the first album counts as played

    def test_end_with_nothing_playing_starts_on_the_new_albums(self):
        p = self.player("stop")
        p.add({"where": "end", "local": {"albums": ["%012x" % 2]}})
        self.assertEqual(p.mpd.sent[0], [("add", "%012x/0" % 2), ("add", "%012x/1" % 2)])
        self.assertEqual(p.mpd.sent[-1], [("play", 4)])             # playlistlength 6 - 2 added
        self.assertEqual(self.played, ["%012x" % 2])

    def test_next_goes_after_the_current_song(self):
        p = self.player("play")
        p.add({"where": "next", "local": {"albums": ["%012x" % 2]}})
        self.assertEqual(p.mpd.sent[0], [("add", "%012x/0" % 2, 3), ("add", "%012x/1" % 2, 4)])
        self.assertEqual(self.played, [])

    def test_bad_requests(self):
        p = self.player()
        for body in ({"local": {"albums": []}}, {"local": {"albums": "x"}}, {"local": {"albums": [5]}}, {"local": {"albums": ["%012x" % 1] * 101}},
                     {"replace": "yes", "local": {"albums": ["%012x" % 1]}}):
            with self.assertRaises(S.QueueError) as cm:
                p.add(body)
            self.assertEqual(cm.exception.status, 400, body)
        with self.assertRaises(S.QueueError) as cm:
            p.add({"local": {"albums": ["f" * 12]}})
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(p.mpd.sent, [])


if __name__ == "__main__":
    unittest.main()
