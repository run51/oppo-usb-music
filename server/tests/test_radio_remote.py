"""Radio away from home (milestone 9, radio items): the endless smart radio (GET /r/v1/radio/next, radio_picks shared with the
Pi player) and the internet radio list (GET /r/v1/radio/stations). Run: python3 -I server/tests/test_radio_remote.py
Reuses the fixtures of test_remote.py (a started listener, a paired phone, a small library)."""
import json
import os
import random
import sys
import http.client
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402

S = T.S


class RadioBase(T.ApiBase):
    @classmethod
    def setUpClass(cls):
        cls._toc, S.sacd_toc = S.sacd_toc, T.fake_toc
        cls.music = os.path.join(T.TMP, "music-radio-%d" % id(cls))
        S.MUSIC_ROOT = cls.music_root = cls.music
        for artist, n in (("Delta", 3), ("Epsilon", 3), ("Zeta", 2)):          # more artists to pick from
            for i in range(n):
                p = os.path.join(cls.music, artist, "Record %s (2021)" % artist, "%02d Song %d.flac" % (i + 1, i + 1))
                os.makedirs(os.path.dirname(p), exist_ok=True)
                T.fake_flac(p, seed=10 + i)
        cls.ids = T.build_library(cls.music)
        cls.one = cls.ids["Album One"]
        S.SimGraph.learn("Alpha", [("Delta", 3), ("Epsilon", 2)])

    @classmethod
    def tearDownClass(cls):
        S.SimGraph.graph = {}
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.saved_radio = (S.RADIO.favorites, S.RADIO.known, S.RADIO.home, S.RADIO.search, S.RADIO.tag, S.RADIO.genre, S.RADIO.explore, S.RADIO.countries)

    def tearDown(self):
        S.RADIO.favorites, S.RADIO.known, S.RADIO.home, S.RADIO.search, S.RADIO.tag, S.RADIO.genre, S.RADIO.explore, S.RADIO.countries = self.saved_radio
        super().tearDown()

    def nxt(self, seed, n=10, exclude=(), expect=200):
        q = "/r/v1/radio/next?seed=%s&n=%d" % (seed, n) + ("&exclude=" + ",".join(exclude) if exclude else "")
        r, body = self.get(q)
        self.assertEqual(r.status, expect, (q, body[:200]))
        return json.loads(body) if body else None


class RadioPicksTests(RadioBase):
    def test_pi_selection_is_unchanged(self):
        """PiPlayer._local_picks keeps choosing as before the refactor: golden values taken from the pre-refactor code."""
        pi = S.PiPlayer.__new__(S.PiPlayer)
        pi.album_uris = lambda album: (["%s/%s" % (album["dir"].replace(os.sep, "/"), t["file"]) for t in album["tracks"]], 0)
        random.seed(7)
        picks, learnt = pi._local_picks("Alpha", {"Delta/Record Delta (2021)/01 Song 1.flac"}, 3)
        self.assertEqual((learnt, len(picks)), (2, 2))
        self.assertEqual(sorted(p.split("/")[0] for p in picks), ["Delta", "Epsilon"])
        self.assertNotIn("Delta/Record Delta (2021)/01 Song 1.flac", picks)
        self.assertEqual(picks, GOLDEN_PI_PICKS)

    def test_radio_picks_is_library_level(self):
        random.seed(3)
        picks, learnt = S.radio_picks("Alpha", {(self.ids["Record Delta"], "f:1")}, 5, S.remote_radio_tracks)
        self.assertEqual(learnt, 2)
        self.assertTrue(all(isinstance(p, tuple) and len(p) == 2 for p in picks))
        self.assertEqual(len({p[0] for p in picks}), len(picks))                  # one per artist
        self.assertNotIn((self.ids["Record Delta"], "f:1"), picks)


class RadioNextTests(RadioBase):
    def test_refs_have_the_players_shape(self):
        out = self.nxt(self.one + ":f:1", n=5)
        self.assertTrue(out["items"])
        album_page = self.jget("/api/album/" + out["items"][0]["album"])
        for ref in out["items"]:
            self.assertEqual(sorted(ref), ["album", "albumTitle", "artist", "cover", "duration", "key", "mode", "source", "title"])
            self.assertRegex(ref["album"], r"^[0-9a-f]{12}$")
            self.assertRegex(ref["key"], r"^f:\d{1,3}$")
            self.assertNotEqual(ref["album"], self.one)                            # other artists
            self.assertIn(ref["mode"], ("orig", "convert"))
        first = out["items"][0]
        page_track = next(t for t in album_page["tracks"] if t["key"] == first["key"])
        self.assertEqual(first["title"], page_track["title"])
        self.assertEqual(first["source"], page_track["source"])

    def test_every_ref_streams(self):
        for ref in self.nxt(self.one, n=6)["items"]:
            r, _ = self.get("/r/v1/stream/%s/%s?q=orig" % (ref["album"], ref["key"]), headers={"Range": "bytes=0-9"})
            self.assertIn(r.status, (200, 206, 503), ref)

    def test_seed_forms(self):
        artist = next(a["id"] for a in S.LIB.artists if a["name"] == "Alpha")
        for seed in (self.one, self.one + ":f:2", "artist:" + artist):
            self.assertTrue(self.nxt(seed, n=3)["items"], seed)

    def test_exclude_and_seed_track_are_never_returned(self):
        delta = self.ids["Record Delta"]
        for _ in range(8):
            ex = ["%s:f:%d" % (delta, i) for i in (1, 2)]
            keys = {(r["album"], r["key"]) for r in self.nxt(self.one + ":f:1", n=10, exclude=ex)["items"]}
            self.assertFalse(keys & {(delta, "f:1"), (delta, "f:2")})
            self.assertNotIn((self.one, "f:1"), keys)

    def test_n_is_respected_and_one_track_per_artist(self):
        items = self.nxt(self.one, n=2)["items"]
        self.assertLessEqual(len(items), 2)
        full = self.nxt(self.one, n=20)["items"]
        self.assertEqual(len({r["artist"] for r in full}), len(full))

    def test_bad_requests(self):
        self.nxt("nothex", expect=404)
        self.nxt("0" * 12, expect=404)
        self.nxt("artist:" + "0" * 12, expect=404)
        self.nxt(self.one, n=0, expect=400)
        self.nxt(self.one, n=21, expect=400)
        self.nxt(self.one, exclude=["../etc"], expect=400)
        self.nxt(self.one, exclude=["%s:f:1" % self.one] * 201, expect=400)
        r, _ = self.get("/r/v1/radio/next?seed=%s&n=abc" % self.one)
        self.assertEqual(r.status, 400)
        r, _ = self.get("/r/v1/radio/next")
        self.assertEqual(r.status, 404)

    def test_no_tidal_ever(self):
        """The library/Tidal mix of the Pi does not apply remotely: even with Tidal on, nothing asks it and nothing from it is returned."""
        calls = []

        class Boom:
            def __getattr__(self, name):
                calls.append(name)
                raise AssertionError("Tidal was used: " + name)
        saved = S.TIDAL_ENABLED, S.TIDAL_CATALOG
        S.TIDAL_ENABLED, S.TIDAL_CATALOG = True, Boom()
        try:
            r, body = self.get("/r/v1/radio/next?seed=%s&n=20" % self.one)
        finally:
            S.TIDAL_ENABLED, S.TIDAL_CATALOG = saved
        self.assertEqual((r.status, calls), (200, []))
        self.assertNotIn(b"tidal", body.lower())
        for ref in json.loads(body)["items"]:
            self.assertRegex(ref["album"], r"^[0-9a-f]{12}$")                   # a library album id, never a Tidal id

    def test_hello_and_library_say_radio(self):
        self.assertTrue(self.jget("/r/v1/hello")["features"]["radio"])
        self.assertTrue(self.jget("/api/library")["radio"])


STATIONS = [
    {"id": "11111111-2222-3333-4444-555555555555", "name": "Jazz FM", "url": "https://stream.example/jazz.mp3", "favicon": "", "codec": "MP3",
     "bitrate": 128, "country": "France", "countrycode": "FR", "tags": ["jazz"], "homepage": "", "votes": 3},
    {"id": "c0ffee", "name": "Mine", "url": "http://192.0.2.7/mine.aac", "favicon": "", "codec": "AAC", "bitrate": 192, "custom": True,
     "country": "", "countrycode": "", "tags": [], "homepage": "", "votes": 0},
    {"id": "bad", "name": "Not a stream", "url": "file:///etc/passwd", "favicon": "", "codec": "MP3", "bitrate": 64, "country": "", "countrycode": "",
     "tags": [], "homepage": "", "votes": 0},
]


class RadioStationsTests(RadioBase):
    def setUp(self):
        super().setUp()
        S.RADIO.favorites = [dict(s) for s in STATIONS]
        S.RADIO.known = {s["id"]: dict(s) for s in STATIONS}
        S.RADIO.home = lambda cc="", lang="fr": {"favorites": [S.RADIO.view(s) for s in S.RADIO.favorites], "genres": [{"key": "jazz", "name": "Jazz"}, {"key": "../x", "name": "bad"}],
                                                  "country": cc, "lossless": [S.RADIO.view(STATIONS[0])]}
        S.RADIO.search = lambda q, hq=False: [S.RADIO.view(STATIONS[0])] if "jazz" in q else []
        S.RADIO.tag = lambda tag, hq=False: [S.RADIO.view(STATIONS[0])] if tag == "jazz" else []
        self.calls = []
        S.RADIO.genre = lambda key, cc="", lang="fr": ({"key": key, "name": "Jazz", "country": cc, "local": [S.RADIO.view(STATIONS[0])] if cc else [],
                                                        "lossless": [], "high": [S.RADIO.view(STATIONS[0])], "other": [S.RADIO.view(STATIONS[2])]} if key == "jazz" else None)
        S.RADIO.explore = lambda cc="", genre="", quality="", query="": (self.calls.append((cc, genre, quality, query)) or [S.RADIO.view(STATIONS[0])])
        S.RADIO.countries = lambda: [{"code": "FR", "name": "France", "count": 900}, {"code": "x", "name": "bad", "count": 1}, {"code": "DE", "name": "Germany", "count": 800}]

    def test_favorites_carry_stream_urls_and_hide_the_rest(self):
        out = self.jget("/r/v1/radio/stations")
        self.assertEqual([s["name"] for s in out["stations"]], ["Jazz FM", "Mine"])         # the file: address is dropped
        jazz = out["stations"][0]
        self.assertEqual(jazz["url"], "https://stream.example/jazz.mp3")
        self.assertNotIn("homepage", jazz)
        self.assertNotIn("ownLogo", jazz)

    def test_home_search_tag(self):
        home = self.jget("/r/v1/radio/stations?list=home&country=FR")
        self.assertEqual(sorted(home["sections"]), ["favorites", "lossless"])               # lists of stations only (no genres)
        self.assertEqual([s["name"] for s in self.jget("/r/v1/radio/stations?list=search&q=jazz")["stations"]], ["Jazz FM"])
        self.assertEqual(self.jget("/r/v1/radio/stations?list=search&q=zzz")["stations"], [])
        self.assertEqual([s["name"] for s in self.jget("/r/v1/radio/stations?list=tag&tag=jazz")["stations"]], ["Jazz FM"])

    def test_home_lists_the_genres_next_to_the_sections(self):
        home = self.jget("/r/v1/radio/stations?list=home&country=FR")
        self.assertEqual(home["genres"], [{"key": "jazz", "name": "Jazz"}])                  # a key that is not a plain word is dropped
        self.assertNotIn("genres", home["sections"])

    def test_a_genre_has_the_homes_sections_and_only_playable_stations(self):
        g = self.jget("/r/v1/radio/stations?list=genre&key=jazz&country=FR")
        self.assertEqual((g["key"], g["name"]), ("jazz", "Jazz"))
        self.assertEqual({k: [s["name"] for s in v] for k, v in g["sections"].items()}, {"local": ["Jazz FM"], "lossless": [], "high": ["Jazz FM"], "other": []})   # the file: address is dropped
        self.assertEqual(self.jget("/r/v1/radio/stations?list=genre&key=jazz")["sections"]["local"], [])
        for bad in ("nope", "../etc", "", "JAZZ", "jazz;x"):
            r, body = self.get("/r/v1/radio/stations?list=genre&key=" + urllib.parse.quote(bad))
            self.assertEqual((r.status, json.loads(body)), (404, {"error": "not_found"}), bad)

    def test_explore_passes_clean_parameters_only(self):
        out = self.jget("/r/v1/radio/stations?list=explore&country=fr&genre=jazz&quality=hires&q=" + "a" * 200)
        self.assertEqual([s["name"] for s in out["stations"]], ["Jazz FM"])
        self.assertEqual(self.calls[-1], ("FR", "jazz", "hires", "a" * 80))
        self.jget("/r/v1/radio/stations?list=explore&country=France&genre=../x&quality=drop")
        self.assertEqual(self.calls[-1], ("", "", "", ""))

    def test_countries_are_names_and_codes(self):
        out = self.jget("/r/v1/radio/stations?list=countries")
        self.assertEqual(out, {"countries": [{"code": "FR", "name": "France"}, {"code": "DE", "name": "Germany"}]})

    def test_the_new_lists_are_rate_limited_like_search(self):
        codes = [self.get("/r/v1/radio/stations?list=countries")[0].status for _ in range(14)]
        self.assertEqual((codes[0], codes[-1]), (200, 429))

    def test_bad_list_and_upstream_error(self):
        r, _ = self.get("/r/v1/radio/stations?list=play")
        self.assertEqual(r.status, 400)

        def down(*a, **k):
            raise RuntimeError("radio_unavailable")
        S.RADIO.search = down
        r, body = self.get("/r/v1/radio/stations?list=search&q=jazz")
        self.assertEqual((r.status, json.loads(body)), (502, {"error": "radio_unavailable"}))

    def test_logo_path_is_remote_safe(self):
        d = tempfile.mkdtemp(dir=T.TMP)
        png = os.path.join(d, "a.png")
        svg = os.path.join(d, "a.svg")
        with open(png, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"x" * 20)
        with open(svg, "wb") as f:
            f.write(b"<svg/>")
        S.RADIO.logo_url = lambda st: "/api/radio/logo/%s" % st["id"]
        saved = S.RADIO.logo
        try:
            S.RADIO.logo = lambda ident: (png, "image/png") if ident == "c0ffee" else (svg, "image/svg+xml")
            logo = self.jget("/r/v1/radio/stations")["stations"][1]["logo"]
            self.assertEqual(logo, "/r/v1/radio/logo/c0ffee")
            r, body = self.get(logo)
            self.assertEqual((r.status, r.getheader("Content-Type")), (200, "image/png"))
            self.assertEqual(self.get("/r/v1/radio/logo/11111111-2222-3333-4444-555555555555")[0].status, 404)      # svg: refused
            self.assertEqual(self.get("/r/v1/radio/logo/unknown")[0].status, 404)                                  # not a listed station
            self.assertEqual(self.get("/r/v1/radio/logo/..%2f..%2fetc")[0].status, 404)
        finally:
            S.RADIO.logo = saved
            del S.RADIO.logo_url


class ControlUnreachableTests(RadioBase):
    def test_radio_control_endpoints_do_not_exist_remotely(self):
        played = []
        saved = S.RADIO.get
        S.PI, pi = type("P", (), {"play_radio": lambda self, st: played.append(st)})(), S.PI
        try:
            for path in ("/api/radio/play", "/api/radio/favorite", "/api/radio/custom", "/api/radio/edit", "/api/radio/delete", "/api/radio/order",
                         "/api/radio/image", "/api/pi/radio", "/api/pi/play", "/r/v1/radio/play", "/r/v1/radio/favorite", "/r/v1/radio/custom"):
                for method in ("POST", "PUT", "DELETE"):
                    self.c.request(method, path, body=json.dumps({"id": "c0ffee", "url": "http://x/y", "name": "x"}), headers={"Content-Type": "application/json"})
                    r = self.c.getresponse()
                    r.read()
                    self.assertIn(r.status, (404, 405), (method, path))
            for path in ("/api/radio/home", "/api/radio/favorites", "/api/radio/search?q=jazz", "/api/radio/station/c0ffee", "/api/radio/logo/c0ffee"):
                self.assertEqual(self.get(path)[0].status, 404, path)
        finally:
            S.PI = pi
            S.RADIO.get = saved
        self.assertEqual(played, [])

    def test_route_table_has_only_the_read_only_radio_paths(self):
        h = S.RemoteHandler
        names = {n for (m, p), n in h.ROUTES.items() if "radio" in p} | {n for m, rx, n in h.PATTERNS if "radio" in rx.pattern}
        self.assertEqual(names, {"radio_next", "radio_stations", "radio_logo", "radio_stream", "radio_title"})
        self.assertTrue(all(m == "GET" for (m, p) in h.ROUTES if "radio" in p))


class RadioSafetyTests(RadioBase):
    def test_public_url_checks_every_resolved_address(self):
        real = S.socket.getaddrinfo

        def fake(table):
            return lambda host, port, **k: [(2, 1, 6, "", (ip, port)) for ip in table[host]]
        try:
            S.socket.getaddrinfo = fake({"ok.test": ["93.184.216.34"], "lo.test": ["127.0.0.1"], "lan.test": ["192.168.1.10"],
                                         "ll.test": ["169.254.169.254"], "mc.test": ["224.0.0.1"], "v6.test": ["::1"],
                                         "mapped.test": ["::ffff:10.0.0.1"], "mixed.test": ["93.184.216.34", "10.1.2.3"],
                                         "cgn.test": ["100.64.0.1"]})
            self.assertTrue(S.public_url("https://ok.test/logo.png"))
            for h in ("lo", "lan", "ll", "mc", "v6", "mapped", "mixed", "cgn"):
                self.assertFalse(S.public_url("http://%s.test/x" % h), h)
            self.assertFalse(S.public_url("ftp://ok.test/x"))
            self.assertFalse(S.public_url("file:///etc/passwd"))
        finally:
            S.socket.getaddrinfo = real
        self.assertFalse(S.public_url("http://127.0.0.1:8098/api/x"))
        self.assertFalse(S.public_url("http://[::1]/x"))
        self.assertFalse(S.public_url("http:///x"))

    def test_a_logo_on_the_home_network_is_never_fetched(self):
        import http.server
        import threading
        hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                self.wfile.write(b"\x89PNG\r\n\x1a\n" + b"0" * 400)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.assertIsNone(S.RadioDirectory._image("http://127.0.0.1:%d/logo.png" % srv.server_address[1], 32))
            self.assertEqual(S.RadioDirectory._site_icons("http://127.0.0.1:%d/" % srv.server_address[1]), [])
            self.assertEqual(hits, [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_a_redirect_to_the_home_network_is_refused(self):
        real = S.socket.getaddrinfo
        S.socket.getaddrinfo = lambda host, port, **k: [(2, 1, 6, "", ("10.0.0.5" if host == "inner.test" else "93.184.216.34", port))]
        try:
            req = S.urllib.request.Request("http://ok.test/a")
            h = S.PublicRedirects()
            with self.assertRaises(S.urllib.error.URLError):
                h.redirect_request(req, None, 302, "Found", {}, "http://inner.test/secret")
            self.assertIsNotNone(h.redirect_request(req, None, 302, "Found", {}, "http://ok.test/b"))
        finally:
            S.socket.getaddrinfo = real

    def test_known_and_cache_are_bounded(self):
        d = S.RADIO
        saved = (d.KNOWN_MAX, d.CACHE_MAX, dict(d.known), dict(d.cache))
        d.KNOWN_MAX, d.CACHE_MAX = 50, 5
        try:
            keep = next(iter(d.known))
            for i in range(200):
                d._remember({"id": "t%d" % i, "name": "n"})
            self.assertEqual(len([k for k in d.known if k.startswith("t")]), 50)
            self.assertIn(keep, d.known)
            self.assertIn("t199", d.known)
            self.assertNotIn("t0", d.known)
            real = S.urllib.request.urlopen
            S.urllib.request.urlopen = lambda *a, **k: __import__("io").BytesIO(b"[]")
            try:
                for i in range(20):
                    d.api("x/%d" % i)
            finally:
                S.urllib.request.urlopen = real
            self.assertEqual(len(d.cache), 5)
            self.assertIn("x/19?", list(d.cache)[-1])
        finally:
            d.KNOWN_MAX, d.CACHE_MAX = saved[0], saved[1]
            for k in [k for k in d.known if k.startswith("t")]:
                d.known.pop(k)
            d.cache.clear()
            d.cache.update(saved[3])

    def test_search_is_rate_limited_per_device_favourites_are_not(self):
        S.RADIO.search = lambda q, hq=False: []
        codes = [self.get("/r/v1/radio/stations?list=search&q=jazz")[0].status for _ in range(14)]
        self.assertEqual(codes[:10], [200] * 10)
        self.assertEqual(codes[-1], 429)
        r, _ = self.get("/r/v1/radio/stations?list=search&q=jazz")
        self.assertEqual(r.getheader("Retry-After"), "5")
        self.assertEqual(self.get("/r/v1/radio/stations?list=favorites")[0].status, 200)


class FakeUpstream:
    """A station's answer for S.open_public: `data` (a short FLAC made by ffmpeg), then silence until closed (a live stream) or EOF."""
    def __init__(self, data, ctype="audio/flac", live=True):
        self.data, self.live, self.closed = data, live, threading.Event()
        self.headers = {"Content-Type": ctype}

    def read(self, n=-1):
        if self.data:
            out, self.data = self.data[:n], self.data[n:]
            return out
        if self.live:
            self.closed.wait(30)
        return b""

    def close(self):
        self.closed.set()


def make_station_audio(codec_args, fmt):
    import subprocess
    r = subprocess.run([T.FFMPEG, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3", "-ac", "2"] + codec_args + ["-f", fmt, "pipe:1"],
                       capture_output=True, timeout=60)
    assert r.returncode == 0 and r.stdout, r.stderr
    return r.stdout


@unittest.skipUnless(T.FFMPEG, "no ffmpeg for the relay tests")
class RadioRelayTests(RadioBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.audio = make_station_audio(["-c:a", "flac"], "flac")

    def setUp(self):
        super().setUp()
        self.stations = [
            {"id": "flacstation", "name": "Gold FLAC", "url": "https://stream.example/gold", "favicon": "", "codec": "OGG", "bitrate": 1536, "country": "France",
             "countrycode": "FR", "tags": [], "homepage": "", "votes": 3, "quality": "lossless", "label": "FLAC"},
            {"id": "mp3station", "name": "Jazz FM", "url": "https://stream.example/jazz.mp3", "favicon": "", "codec": "MP3", "bitrate": 128, "country": "",
             "countrycode": "", "tags": [], "homepage": "", "votes": 1, "quality": "standard", "label": "MP3 128"},
            {"id": "lan", "name": "Inner", "url": "http://127.0.0.1:9/inner", "favicon": "", "codec": "FLAC", "bitrate": 0, "country": "", "countrycode": "",
             "tags": [], "homepage": "", "votes": 0, "quality": "lossless", "label": "FLAC"}]
        S.RADIO.favorites = [dict(x) for x in self.stations[:2]]
        S.RADIO.known = {x["id"]: dict(x) for x in self.stations}
        self.saved_ffmpeg2 = S.DR.ffmpeg
        S.DR.ffmpeg = T.FFMPEG
        self.opened, self.ups = [], []
        self.real_open = S.open_public

        def fake_open(url, headers=None, timeout=6):
            self.opened.append(url)
            up = FakeUpstream(self.audio)
            self.ups.append(up)
            return up
        S.open_public = fake_open

    def tearDown(self):
        S.open_public = self.real_open
        S.DR.ffmpeg = self.saved_ffmpeg2
        for u in self.ups:
            u.close()
        super().tearDown()

    def first_chunk(self, path, conn=None):
        c = conn or self.phone.conn(self.port)
        c.request("GET", path)
        r = c.getresponse()
        data = r.read1(4096) if r.status == 200 else r.read()
        return c, r, data

    def test_codec_bitrate_and_relay_hint_in_the_station_list(self):
        out = {s["id"]: s for s in self.jget("/r/v1/radio/stations")["stations"]}
        self.assertEqual((out["flacstation"]["codec"], out["flacstation"]["bitrate"], out["flacstation"]["relay"]), ("flac", 1536, True))
        self.assertEqual((out["mp3station"]["codec"], out["mp3station"]["relay"]), ("mp3", False))
        self.assertTrue(self.jget("/r/v1/hello")["features"]["radioRelay"])

    def test_codec_decisions(self):
        c = S.remote_station_codec
        self.assertEqual(c({"codec": "OGG", "bitrate": 1536})["codec"], "flac")                 # FLAC in Ogg: the directory says OGG
        self.assertTrue(c({"codec": "OGG", "bitrate": 1536})["relay"])
        self.assertEqual(c({"codec": "FLAC", "bitrate": 128})["relay"], True)
        self.assertEqual(c({"codec": "OGG", "bitrate": 128, "name": "Radio Paradise FLAC"})["codec"], "flac")
        self.assertEqual(c({"codec": "OGG", "bitrate": 128})["relay"], False)                  # Vorbis plays directly
        self.assertEqual(c({"codec": "AAC+", "bitrate": 64})["codec"], "aac")
        self.assertEqual(c({"codec": "MP3", "bitrate": 320})["relay"], False)
        self.assertEqual(c({"codec": "UNKNOWN", "url": "https://x/live.m3u8"})["codec"], "hls")
        self.assertFalse(c({"codec": "UNKNOWN", "url": "https://x/live.m3u8"})["relay"])
        self.assertTrue(c({"codec": "MP3", "bitrate": 128}, {"codec": "FLAC", "kbps": 900})["relay"])    # a measured format wins
        self.assertTrue(c({"codec": "AAC", "quality": "lossless"})["relay"])

    CAPS = {"soxr": False, "libopus": True, "libmp3lame": True, "aac": True, "flac": True}

    def test_ffmpeg_arguments_per_level(self):
        plan = S.remote_relay_plan("flac", 48000, 24)
        def args(level, live="", plan=plan, caps=None):
            caps = caps or self.CAPS
            return S.remote_relay_args(plan, S.remote_relay_spec(plan, level, live, caps), "ffmpeg", caps)
        for level, kbit in (("balanced", "320k"), ("bandwidth", "128k")):
            a = args(level)
            self.assertIn("libmp3lame", a)
            self.assertNotIn("libopus", a)
            self.assertEqual(a[a.index("-b:a") + 1], kbit)
            self.assertEqual(a[a.index("-f", a.index("libmp3lame")) + 1], "mp3")
            self.assertEqual(a[a.index("-write_xing") + 1], "0")
            self.assertEqual(a[a.index("-id3v2_version") + 1], "0")
            self.assertEqual(a[a.index("-flush_packets") + 1], "1")
        for level, kbit in (("balanced", "256k"), ("bandwidth", "128k")):          # no libmp3lame: AAC-LC in ADTS
            a = args(level, caps={"aac": True, "flac": True})
            self.assertEqual((a[a.index("-c:a") + 1], a[a.index("-b:a") + 1], a[a.index("-f", a.index("aac")) + 1]), ("aac", kbit, "adts"))
        self.assertIsNone(S.remote_relay_spec(plan, "balanced", "", {"flac": True}))                # neither encoder
        cd = args("cd")
        self.assertIn("flac", cd)
        self.assertEqual(cd[cd.index("-sample_fmt") + 1], "s16")
        self.assertNotIn("libmp3lame", cd)
        hi = args("hires96", plan=S.remote_relay_plan("flac", 192000, 24))
        self.assertEqual(hi[hi.index("-sample_fmt") + 1], "s32")
        self.assertIn("aresample=96000", ",".join(hi))                                       # capped at 96 kHz
        orig = args("orig", plan=S.remote_relay_plan("flac", 96000, 24))
        self.assertEqual(orig[orig.index("-bits_per_raw_sample") + 1], "24")
        # live=wav: 16-bit PCM at cd, 24-bit at hires96 / orig, the rate as the level says
        w = args("cd", "wav")
        self.assertEqual((w[w.index("-c:a") + 1], w[w.index("-f", w.index("pcm_s16le")) + 1], w[w.index("-ar") + 1]), ("pcm_s16le", "wav", "48000"))
        w = args("hires96", "wav", plan=S.remote_relay_plan("flac", 192000, 24))
        self.assertEqual((w[w.index("-c:a") + 1], w[w.index("-ar") + 1]), ("pcm_s24le", "96000"))
        w = args("orig", "wav", plan=S.remote_relay_plan("flac", 96000, 24))
        self.assertEqual((w[w.index("-c:a") + 1], w[w.index("-ar") + 1]), ("pcm_s24le", "96000"))
        # live=lossy: MP3 320 at any level, "opus" is its older name; a lossy level ignores live=wav
        for live in ("lossy", "opus"):
            for level in ("cd", "orig"):
                a = args(level, live)
                self.assertEqual((a[a.index("-c:a") + 1], a[a.index("-b:a") + 1]), ("libmp3lame", "320k"))
        self.assertEqual(args("bandwidth", "lossy")[args("bandwidth", "lossy").index("-b:a") + 1], "128k")
        self.assertIn("libmp3lame", args("balanced", "wav"))
        for a in (args("balanced"), cd, hi, orig, w):
            self.assertEqual(a[a.index("-i") + 1], "pipe:0")                                  # the server fetched the station, ffmpeg reads stdin
            self.assertNotIn("-progress", a)                                                  # stdout carries the sound only
            self.assertEqual(a[-1], "pipe:1")
            self.assertNotIn("-ss", a)

    def test_caps_hello_and_formats(self):
        self.assertEqual(S.remote_relay_formats({"libmp3lame": True, "flac": True}), ["mp3", "flac", "wav"])
        self.assertEqual(S.remote_relay_formats({"aac": True, "flac": True}), ["aac", "flac", "wav"])
        caps = S.RemoteCaps.get(T.FFMPEG)
        self.assertTrue(caps["libmp3lame"] == ("libmp3lame" in self.encoders()))
        hello = self.jget("/r/v1/hello")
        self.assertIn("libmp3lame", hello["capabilities"])
        self.assertIn("aac", hello["capabilities"])
        self.assertEqual(hello["features"]["radioRelayFormats"], S.remote_relay_formats(caps))
        self.assertEqual([S.remote_relay_live(x) for x in ("", "wav", "lossy", "opus", "junk")], ["", "wav", "lossy", "lossy", ""])

    @staticmethod
    def encoders():
        import subprocess
        return subprocess.run([T.FFMPEG, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout

    def test_it_relays_mp3_flac_and_wav_with_the_signal_headers(self):
        enc = self.encoders()
        cases = [("balanced", "", "audio/mpeg", "mp3", "mp3"), ("bandwidth", "", "audio/mpeg", "mp3", "mp3"),
                 ("cd", "", "audio/flac", b"fLaC", "flac"), ("hires96", "", "audio/flac", b"fLaC", "flac"),
                 ("cd", "&live=wav", "audio/wav", b"RIFF", "wav"), ("hires96", "&live=wav", "audio/wav", b"RIFF", "wav"),
                 ("cd", "&live=lossy", "audio/mpeg", "mp3", "mp3"), ("cd", "&live=opus", "audio/mpeg", "mp3", "mp3")]
        if "libmp3lame" not in enc:
            self.skipTest("this ffmpeg has no libmp3lame")
        for level, live, ctype, magic, codec in cases:
            c, r, data = self.first_chunk("/r/v1/radio/stream/flacstation?q=" + level + live)
            self.assertEqual(r.status, 200, (level, live))
            self.assertEqual(r.getheader("Content-Type"), ctype)
            if magic == "mp3":
                self.assertTrue(data[:2] in (b"\xff\xfb", b"\xff\xfa", b"\xff\xf3", b"\xff\xf2") and data[:3] != b"ID3", (level, data[:8]))   # a bare frame, no ID3 / Xing header
            else:
                self.assertEqual(data[:4], magic, (level, live))
            if codec == "wav":
                self.assertEqual(data[8:12], b"WAVE")
                self.assertEqual(data[4:8], b"\xff\xff\xff\xff")                              # a live header: the length is unknown
            self.assertEqual(r.getheader("X-Cache"), "live")
            self.assertEqual(r.getheader("X-Delivered"), codec)
            self.assertEqual(r.getheader("X-Level"), level)
            self.assertEqual(r.getheader("X-Source-Format"), "FLAC")
            src = json.loads(r.getheader("X-OUM-Source"))
            dl = json.loads(r.getheader("X-OUM-Delivered"))
            self.assertEqual(src["fmt"], "flac")
            self.assertEqual(dl["codec"], codec)
            if codec == "mp3":
                self.assertEqual(dl["br"], 128000 if level == "bandwidth" else 320000)
                self.assertEqual(r.getheader("X-Delivered-Bitrate"), str(dl["br"]))
            if codec == "wav":
                self.assertEqual(dl["bits"], 16 if level == "cd" else 24)             # unknown source depth counts as deep
            self.assertEqual(r.getheader("Transfer-Encoding"), "chunked")
            self.assertIsNone(r.getheader("Content-Length"))
            c.close()
        self.assertEqual(self.opened, ["https://stream.example/gold"] * len(cases))

    @staticmethod
    def icy_stream(audio, metaint, titles):
        """`audio` with an ICY block after every `metaint` bytes: the titles in turn (one per block), then empty blocks."""
        out, k = b"", 0
        for i in range(0, len(audio), metaint):
            chunk = audio[i:i + metaint]
            out += chunk
            if len(chunk) < metaint:
                break
            if k < len(titles):
                raw = ("StreamTitle='%s';StreamUrl='';" % titles[k]).encode()
                out += bytes([(len(raw) + 15) // 16]) + raw + b"\0" * (-len(raw) % 16)
            else:
                out += b"\x00"
            k += 1
        return out

    def test_icy_reader_gives_audio_only_and_reports_titles(self):
        audio = bytes(range(256)) * 40
        seen = []
        for chunk in (1, 7, 300, 8192):
            seen.clear()
            r = S.IcyReader(FakeUpstream(self.icy_stream(audio, 512, ["Miles Davis - So What", "Don't Stop - Queen", "Don't Stop - Queen"]), live=False), 512, seen.append)
            got = b""
            while True:
                d = r.read(chunk)
                if not d:
                    break
                got += d
            self.assertEqual(got, audio[:len(got)], chunk)
            self.assertGreaterEqual(len(got), len(audio) - 512)
            self.assertEqual(seen, ["Miles Davis - So What", "Don't Stop - Queen"], chunk)          # a repeated title is said once
        self.assertEqual(S.icy_title(b"StreamTitle='Caf\xe9';\0\0"), "Caf\u00e9")                        # Latin-1 when it is not UTF-8
        self.assertEqual(S.icy_title(b"StreamUrl='x';\0"), "")
        self.assertEqual(S.icy_title(("StreamTitle='%s';" % ("x" * 500)).encode()), "x" * 200)
        r = S.IcyReader(FakeUpstream(b"abcd\x01StreamTitle='cut", live=False), 4, None)          # cut in the middle of a block: the stream ends, no error
        self.assertEqual((r.read(10), r.read(10)), (b"abcd", b""))
        self.assertEqual(S.icy_metaint(FakeUpstream(b"")), 0)
        for v, want in (("16000", 16000), ("0", 0), ("x", 0), ("-5", 0), ("99999999", 0), ("", 0)):
            up = FakeUpstream(b"")
            up.headers = {"icy-metaint": v}
            self.assertEqual(S.icy_metaint(up), want, v)

    def test_the_relay_takes_icy_titles_out_of_the_audio_and_serves_them(self):
        self.assertEqual(self.jget("/r/v1/radio/title"), {"station": None, "title": ""})
        raw = self.icy_stream(self.audio, 1024, ["Bill Evans - Waltz for Debby"])

        def icy_open(url, headers=None, timeout=6):
            self.assertEqual((headers or {}).get("Icy-MetaData"), "1")
            up = FakeUpstream(raw)
            up.headers["icy-metaint"] = "1024"
            self.ups.append(up)
            return up
        S.open_public = icy_open
        c, r, data = self.first_chunk("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual((r.status, data[:4]), (200, b"fLaC"))                          # the metadata did not reach the decoder
        deadline = time.time() + 5
        while time.time() < deadline and not self.jget("/r/v1/radio/title")["title"]:
            time.sleep(0.05)
        self.assertEqual(self.jget("/r/v1/radio/title"), {"station": "flacstation", "title": "Bill Evans - Waltz for Debby"})
        c.close()
        deadline = time.time() + 5
        while time.time() < deadline and self.jget("/r/v1/radio/title")["station"]:
            time.sleep(0.05)
        self.assertEqual(self.jget("/r/v1/radio/title"), {"station": None, "title": ""})      # the phone left: no relay, no title

    def test_a_station_without_icy_plays_as_before_and_has_no_title(self):
        c, r, data = self.first_chunk("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual((r.status, data[:4]), (200, b"fLaC"))
        self.assertEqual(self.jget("/r/v1/radio/title"), {"station": None, "title": ""})
        c.close()

    def test_only_listed_stations_unknown_id_and_bad_level(self):
        self.assertEqual(self.get("/r/v1/radio/stream/nothere?q=cd")[0].status, 404)
        self.assertEqual(self.get("/r/v1/radio/stream/flacstation?q=nope")[0].status, 400)
        self.assertEqual(self.get("/r/v1/radio/stream/bad..id")[0].status, 404)             # not even a route
        self.assertEqual(self.get("/r/v1/radio/stream/%s" % ("a" * 65))[0].status, 404)
        self.assertEqual(self.opened, [])
        # the station is looked up in what the server listed, never asked for from the directory
        S.RADIO.known = {}
        S.RADIO.favorites = []
        self.assertEqual(self.get("/r/v1/radio/stream/11111111-2222-3333-4444-555555555555?q=cd")[0].status, 404)

    def test_the_station_address_goes_through_the_public_guard(self):
        S.open_public = self.real_open                      # the real one: a loopback address is refused, nothing is fetched
        r, body = self.get("/r/v1/radio/stream/lan?q=cd")
        self.assertEqual((r.status, json.loads(body)), (502, {"error": "station_unreachable"}))
        self.assertEqual(self.get("/r/v1/radio/stream/lan?q=cd")[0].status, 502)

    def test_a_refusing_station_is_answered_at_once_and_not_asked_again_for_ten_seconds(self):
        import io
        calls = []
        closed = []

        def refuse(url, headers=None, timeout=6):
            calls.append((url, dict(headers or {})))
            err = urllib.error.HTTPError(url, 403, "Too many clients connected", {}, io.BytesIO(b"no"))
            err.close = lambda: closed.append(1)
            raise err
        S.open_public = refuse
        clock = [1000.0]
        self.remote.server.relay_refused = S.RelayRefusals(lambda: clock[0])
        r, body = self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual((r.status, json.loads(body)), (503, {"error": "station_refused", "status": 403, "reason": "Too many clients connected"}))
        self.assertEqual(r.getheader("Retry-After"), "10")
        self.assertEqual(len(calls), 1)
        self.assertEqual(closed, [1])                                                       # the error's own connection let go
        self.assertEqual(calls[0][1].get("Icy-MetaData"), "1")
        self.assertTrue(calls[0][1]["User-Agent"].startswith("VLC/"))
        for _ in range(3):                                                                  # a phone retrying: the same answer, no upstream attempt
            r, body = self.get("/r/v1/radio/stream/flacstation?q=cd")
            self.assertEqual((r.status, json.loads(body)["status"]), (503, 403))
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.remote.server.streams.slots), 0)
        clock[0] += 11                                                                      # the memo ends
        self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.remote.server.relay_up, {})

    def test_radio_paradise_has_mirrors_by_rule_and_extra_ones_come_first(self):
        st = {"url": "http://stream.radioparadise.com/flacm"}
        self.assertEqual(S.radio_mirrors(st), ["http://%s.radioparadise.com/flacm" % h for h in ("stream-uk1", "stream-dc1", "stream-tx1", "stream-tx3")])
        self.assertEqual(S.radio_mirrors({"url": "http://other.example/a"}), [])
        st = {"url": "http://stream.radioparadise.com/mellow-flacm", "mirrors": ["http://m.example/x", "not a url", "http://stream-uk1.radioparadise.com/mellow-flacm"]}
        self.assertEqual(S.radio_mirrors(st)[:2], ["http://m.example/x", "http://stream-uk1.radioparadise.com/mellow-flacm"])
        self.assertEqual(len(S.radio_mirrors(st)), 5)                                       # no duplicate
        self.assertEqual(S.radio_mirrors({"url": "http://a.example/s", "mirrors": ["http://b.example/s"]}), ["http://b.example/s"])

    def test_mirrors_are_tried_in_order_on_capacity_refusals_only(self):
        import io
        asked = []
        st = {"url": "http://stream.radioparadise.com/flacm"}

        def opener(answers):
            def f(url, headers=None, timeout=6):
                asked.append(url)
                a = answers.get(url.split("//")[1].split(".")[0], 200)
                if a == "down":
                    raise ConnectionRefusedError("x")
                if a != 200:
                    raise urllib.error.HTTPError(url, a, "no", {}, io.BytesIO(b""))
                return "up"
            return f
        S.open_public = opener({"stream": 403, "stream-uk1": 429, "stream-dc1": "down"})
        up, used, tried = S.radio_open_upstream(st, {})
        self.assertEqual((up, used), ("up", "http://stream-tx1.radioparadise.com/flacm"))
        self.assertEqual([u.split("//")[1].split(".")[0] for u in asked], ["stream", "stream-uk1", "stream-dc1", "stream-tx1"])
        self.assertEqual(tried, asked)
        asked.clear()
        S.open_public = opener({"stream": 404})
        with self.assertRaises(urllib.error.HTTPError) as c:
            S.radio_open_upstream(st, {})
        self.assertEqual((c.exception.code, len(asked)), (404, 1))                          # not a capacity refusal: final
        asked.clear()
        S.open_public = opener({h: 503 for h in ("stream", "stream-uk1", "stream-dc1", "stream-tx1", "stream-tx3")})
        with self.assertRaises(urllib.error.HTTPError) as c:
            S.radio_open_upstream(st, {})
        self.assertEqual((c.exception.code, len(c.exception.tried)), (503, 5))

    def test_the_guard_applies_to_mirrors(self):
        real = self.real_open

        def main_down(url, headers=None, timeout=6):
            if "stream.example" in url:
                raise ConnectionRefusedError("down")
            return real(url, headers, timeout)                                              # the real guard for the mirrors
        S.open_public = main_down
        st = {"url": "http://stream.example/x", "mirrors": ["http://127.0.0.1:1/x", "http://10.0.0.5/x"]}
        with self.assertRaises(OSError) as c:
            S.radio_open_upstream(st, {})
        self.assertEqual(len(c.exception.tried), 3)                                         # every one asked through the guard, none fetched

    def test_the_relay_remembers_a_refusal_only_after_all_mirrors_refused(self):
        import io
        calls = []

        def refuse(url, headers=None, timeout=6):
            calls.append(url)
            raise urllib.error.HTTPError(url, 403, "Too many clients connected", {}, io.BytesIO(b""))
        S.open_public = refuse
        S.RADIO.known["flacstation"]["mirrors"] = ["http://mirror.example/gold"]
        clock = [0.0]
        self.remote.server.relay_refused = S.RelayRefusals(lambda: clock[0])
        r, body = self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual((r.status, r.getheader("Retry-After")), (503, "10"))
        self.assertEqual(calls, ["https://stream.example/gold", "http://mirror.example/gold"])
        self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual(len(calls), 2)                                                     # remembered
        clock[0] = 10.5
        self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual(len(calls), 4)

    def run_relay_ffmpeg(self, body, level="balanced", live=""):
        import subprocess
        plan = S.remote_relay_plan("flac", 44100, 16)
        caps = S.RemoteCaps.get(T.FFMPEG)
        spec = S.remote_relay_spec(plan, level, live, caps)
        args = S.remote_relay_args(plan, spec, T.FFMPEG, caps)
        r = subprocess.run(args, input=body, capture_output=True, timeout=60)
        return args, r

    def test_relay_ffmpeg_reads_only_the_pipe_and_station_formats(self):
        import subprocess
        args, _ = self.run_relay_ffmpeg(self.audio)
        self.assertEqual(args[args.index("-protocol_whitelist") + 1], "pipe")
        self.assertLess(args.index("-format_whitelist"), args.index("-i"))
        for bad in ("dash", "hls", "concat", "ffconcat", "mov", "m3u8"):
            self.assertNotIn(bad, args[args.index("-format_whitelist") + 1].split(","))
        enc = self.encoders()
        inputs = [("native FLAC", ["-c:a", "flac"], "flac"), ("Ogg-FLAC", ["-c:a", "flac"], "ogg")]
        if "libmp3lame" in enc:
            inputs.append(("MP3", ["-c:a", "libmp3lame", "-b:a", "128k"], "mp3"))
        if " aac " in enc:
            inputs.append(("AAC ADTS", ["-c:a", "aac"], "adts"))
        for name, codec, fmt in inputs:
            body = make_station_audio(codec, fmt)
            for level in ("balanced", "cd"):
                if level == "balanced" and "libmp3lame" not in enc:
                    continue
                _a, r = self.run_relay_ffmpeg(body, level)
                self.assertEqual(r.returncode, 0, (name, level, r.stderr[-200:]))
                self.assertGreater(len(r.stdout), 5000, (name, level))

    def test_relay_ffmpeg_rejects_manifests_without_any_network_access(self):
        import socket
        lsock = socket.socket()
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(5)
        lsock.settimeout(0.5)
        url = "http://127.0.0.1:%d/seg.mp3" % lsock.getsockname()[1]
        bodies = {
            "dash": ('<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT5S" minBufferTime="PT1S">'
                     '<Period><AdaptationSet mimeType="audio/mp4"><Representation id="1" bandwidth="128000"><BaseURL>%s</BaseURL>'
                     '<SegmentBase indexRange="0-10"/></Representation></AdaptationSet></Period></MPD>' % url).encode(),
            "hls": ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\n%s\n#EXT-X-ENDLIST\n" % url).encode(),
            "concat": ("ffconcat version 1.0\nfile '%s'\n" % url).encode(),
            "playlist": ("[playlist]\nFile1=%s\nNumberOfEntries=1\n" % url).encode(),
        }
        if " aac " in self.encoders():                                  # the whitelist itself: a demuxer outside it is refused (mp4 is not a station format)
            bodies["mp4"] = make_station_audio(["-c:a", "aac", "-movflags", "frag_keyframe+empty_moov"], "mp4")
        try:
            for name, body in bodies.items():
                for level in ("balanced", "cd"):
                    _a, r = self.run_relay_ffmpeg(body, level)
                    self.assertNotEqual(r.returncode, 0, name)
                    self.assertEqual(len(r.stdout), 0, name)
                    with self.assertRaises(OSError):                                         # nobody connected to the listener
                        lsock.accept()
        finally:
            lsock.close()

    def test_a_bad_status_line_is_a_refusal_of_that_address_on_the_relay(self):
        import http.client
        calls = []

        def odd(url, headers=None, timeout=6):
            calls.append(url)
            raise http.client.BadStatusLine("ICY 200 OK")
        S.open_public = odd
        S.RADIO.known["flacstation"]["mirrors"] = ["http://mirror.example/gold"]
        self.remote.server.relay_refused = S.RelayRefusals()
        r, body = self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertIn(r.status, (502, 503))
        self.assertEqual(calls, ["https://stream.example/gold", "http://mirror.example/gold"])
        for exc in (http.client.LineTooLong("status line"), http.client.IncompleteRead(b"x")):
            S.open_public = lambda url, headers=None, timeout=6, exc=exc: (_ for _ in ()).throw(exc)
            with self.assertRaises(http.client.HTTPException) as c:
                S.radio_open_upstream({"url": "http://a.example/x", "mirrors": ["http://b.example/x"]}, {})
            self.assertEqual(len(c.exception.tried), 2)

    def test_home_probe_survives_odd_answers_and_never_waits_more_than_its_budget(self):
        import http.client
        st = {"url": "http://stream.radioparadise.com/flacm"}
        seen = []

        def icy(url, headers=None, timeout=6):
            seen.append(url)
            raise http.client.BadStatusLine("ICY 200 OK\r\n")
        self.assertEqual(S.radio_home_url(st, st["url"], opener=icy), st["url"])           # a SHOUTcast answer is a working stream: kept
        self.assertEqual(len(seen), 1)

        def odd(url, headers=None, timeout=6):
            raise http.client.IncompleteRead(b"")
        self.assertEqual(S.radio_home_url(st, st["url"], opener=odd), st["url"])
        def boom(url, headers=None, timeout=6):
            raise RuntimeError("anything")
        self.assertEqual(S.radio_home_url(st, st["url"], opener=boom), st["url"])
        stop = threading.Event()

        def stuck(url, headers=None, timeout=6):                                           # a name lookup that never ends
            stop.wait(30)
            raise OSError("late")
        t0 = time.time()
        self.assertEqual(S.radio_home_url(st, st["url"], opener=stuck, budget=0.3), st["url"])
        self.assertLess(time.time() - t0, 2.0)
        stop.set()

    def test_play_radio_starts_on_the_main_address_whatever_the_probe_does(self):
        real = S.radio_home_url
        S.radio_home_url = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("probe"))
        try:
            pi = S.PiPlayer.__new__(S.PiPlayer)
            pi.radio, pi.mpd = {}, type("M", (), {"commands": lambda self_, c: self_.__dict__.setdefault("got", c)})()
            pi.ensure_chain = lambda: None
            pi.dsp_follow = lambda u: None
            pi.refresh = lambda: None
            st = {"name": "X", "url": "http://x.example/a", "label": "MP3"}
            old = S.RADIO.clicked
            S.RADIO.clicked = lambda s: s["url"]
            try:
                self.assertEqual(pi.play_radio(st), {"ok": True, "player": "pi"})
            finally:
                S.RADIO.clicked = old
            self.assertIn(("add", "http://x.example/a"), pi.mpd.got)
        finally:
            S.radio_home_url = real

    def test_one_relay_per_device_start_and_stop_are_one_step(self):
        srv = self.remote.server
        self.assertIs(srv.relay_lock("dev1"), srv.relay_lock("dev1"))
        self.assertIsNot(srv.relay_lock("dev1"), srv.relay_lock("dev2"))
        # two requests at once: at the end exactly one relay is registered and no process is left running
        results = []

        def go():
            c = self.phone.conn(self.port)
            c.request("GET", "/r/v1/radio/stream/flacstation?q=cd")
            r = c.getresponse()
            results.append(r.status)
            r.read1(1024)
            time.sleep(0.5)
            c.close()
        ts = [threading.Thread(target=go) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        time.sleep(1.0)
        self.assertEqual(len(srv.relays), 0)
        self.assertEqual(len(srv.streams.live()), 0)

    def test_home_url_is_the_first_mirror_that_answers_200_within_the_budget(self):
        class R:
            status = 200
            closed = False
            def close(self): R.closed = True
        st = {"url": "http://stream.radioparadise.com/flacm"}
        seen = []

        def opener(url, headers=None, timeout=6):
            seen.append((url.split("//")[1].split(".")[0], round(timeout, 1)))
            if "uk1" in url or url.startswith("http://stream."):
                raise urllib.error.HTTPError(url, 403, "full", {}, None)
            return R()
        got = S.radio_home_url(st, st["url"], opener=opener)
        self.assertEqual(got, "http://stream-dc1.radioparadise.com/flacm")
        self.assertEqual([x[0] for x in seen], ["stream", "stream-uk1", "stream-dc1"])
        self.assertTrue(R.closed)
        self.assertEqual(S.radio_home_url(st, st["url"], opener=lambda u, headers=None, timeout=6: R()), st["url"])      # main answers: kept

        def none(url, headers=None, timeout=6):
            raise OSError("down")
        self.assertEqual(S.radio_home_url(st, st["url"], opener=none), st["url"])                                          # none answers: main kept
        t = [0.0]

        def slow(url, headers=None, timeout=6):
            t[0] += 2.0
            raise OSError("slow")
        n = []
        self.assertEqual(S.radio_home_url(st, st["url"], opener=lambda u, headers=None, timeout=6: (n.append(u), slow(u))[1], clock=lambda: t[0]), st["url"])
        self.assertEqual(len(n), 2)                                                          # 3 s budget: two slow tries, then stop
        calls = []
        self.assertEqual(S.radio_home_url({"url": "http://x.example/a"}, "http://x.example/a", opener=lambda *a, **k: calls.append(1)), "http://x.example/a")
        self.assertEqual(calls, [])                                                          # no mirror: no probe

    def test_a_refused_lossless_station_names_a_lossy_twin_without_switching(self):
        S.RADIO.known["twin"] = {"id": "twin", "name": "Gold AAC", "url": "https://stream.example/gold.aac", "homepage": "https://gold.example",
                                 "quality": "high", "label": "AAC 320", "codec": "AAC", "bitrate": 320, "favicon": "", "country": "", "countrycode": "", "tags": [], "votes": 0}
        S.RADIO.known["flacstation"]["homepage"] = "https://gold.example/"
        opened = []

        def refuse(url, headers=None, timeout=6):
            opened.append(url)
            raise urllib.error.URLError("down")
        S.open_public = refuse
        self.remote.server.relay_refused = S.RelayRefusals()
        r, body = self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual(json.loads(body)["alt"], "AAC 320")
        self.assertEqual(opened, ["https://stream.example/gold"])                          # nothing else was tried by itself

    def test_a_connect_error_is_a_refusal_too_with_status_zero(self):
        def down(url, headers=None, timeout=6):
            raise ConnectionRefusedError("refused")
        S.open_public = down
        self.remote.server.relay_refused = S.RelayRefusals()
        r, body = self.get("/r/v1/radio/stream/flacstation?q=cd")
        d = json.loads(body)
        self.assertEqual((r.status, d["error"], d["status"]), (502, "station_refused", 0))

    def test_the_refusal_memo_expires_and_is_per_station(self):
        now = [0.0]
        m = S.RelayRefusals(lambda: now[0])
        m.note("a", 403, "x")
        self.assertEqual(m.get("a"), (403, "x"))
        self.assertIsNone(m.get("b"))
        now[0] = 9.9
        self.assertEqual(m.get("a"), (403, "x"))
        now[0] = 10.1
        self.assertIsNone(m.get("a"))

    def test_a_new_relay_closes_the_previous_stations_connection_at_once(self):
        c1, r1, d1 = self.first_chunk("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual(r1.status, 200)
        self.assertEqual(len(self.remote.server.relay_up), 1)
        c2, r2, d2 = self.first_chunk("/r/v1/radio/stream/mp3station?q=balanced", self.phone.conn(self.port))
        self.assertEqual(r2.status, 200)
        self.assertTrue(self.ups[0].closed.wait(5))
        self.assertEqual(len(self.remote.server.relay_up), 1)                              # never two upstream connections for one device
        c1.close(); c2.close()

    def test_a_closed_upstream_stream_is_not_an_error_in_the_feed_thread(self):
        class Dead:
            def read(self, n):
                raise AttributeError("'NoneType' object has no attribute 'read'")
        class Proc:
            class stdin:
                @staticmethod
                def close(): pass
            @staticmethod
            def poll(): return None
        S.remote_relay_feed(Dead(), Proc())                                                 # returns quietly

    def test_a_playlist_is_not_relayed(self):
        S.open_public = lambda url, headers=None, timeout=6: FakeUpstream(b"#EXTM3U\n", "audio/x-mpegurl", live=False)
        r, body = self.get("/r/v1/radio/stream/mp3station?q=cd")
        self.assertEqual((r.status, json.loads(body)["error"]), (415, "unsupported_stream"))

    def test_one_relay_per_device_a_new_one_stops_the_previous(self):
        c1, r1, d1 = self.first_chunk("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual(r1.status, 200)
        c2, r2, d2 = self.first_chunk("/r/v1/radio/stream/mp3station?q=balanced", self.phone.conn(self.port))
        self.assertEqual(r2.status, 200)
        c1.sock.settimeout(10)
        rest = b""
        try:
            while True:
                x = r1.read1(65536)
                if not x:
                    break
                rest += x
        except (OSError, http.client.HTTPException):
            pass
        self.assertTrue(self.ups[0].closed.is_set())                  # the first relay ended and let go of its station
        self.assertEqual(len(self.remote.server.streams.slots), 1)    # one slot left
        c1.close(); c2.close()

    def test_a_phone_that_leaves_frees_the_process_and_the_slot(self):
        c, r, d = self.first_chunk("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual(r.status, 200)
        proc = self.remote.server.streams.live()[0]
        c.close()
        end = time.time() + 15
        while time.time() < end and (proc.poll() is None or self.remote.server.streams.slots):
            time.sleep(0.1)
        self.assertIsNotNone(proc.poll())
        self.assertEqual(self.remote.server.streams.slots, [])
        self.assertTrue(self.ups[0].closed.is_set())

    def test_a_revoked_device_loses_its_relay(self):
        c, r, d = self.first_chunk("/r/v1/radio/stream/flacstation?q=cd")
        proc = self.remote.server.streams.live()[0]
        self.remote.admin("POST", "/api/remote/device/%s/revoke" % self.paired["deviceId"], {})
        end = time.time() + 15
        while time.time() < end and proc.poll() is None:
            time.sleep(0.1)
        self.assertIsNotNone(proc.poll())
        c.close()

    def test_slots_are_counted_and_the_start_is_rate_limited(self):
        srv = self.remote.server
        slots = [srv.streams.reserve("other-%d" % i) for i in range(srv.streams.total)]
        r, body = self.get("/r/v1/radio/stream/flacstation?q=cd")
        self.assertEqual((r.status, json.loads(body)["error"]), (429, "busy"))
        for sl in slots:
            srv.streams.release(sl)
        codes = []
        for _ in range(14):
            rr, _ = self.get("/r/v1/radio/stream/nothere?q=cd")
            codes.append(rr.status)
        self.assertEqual(set(codes), {404})                           # unknown ids cost no relay budget

    def test_no_cache_files_are_written(self):
        before = set(os.listdir(self.remote.server.cache.dir)) if os.path.isdir(self.remote.server.cache.dir) else set()
        c, r, d = self.first_chunk("/r/v1/radio/stream/flacstation?q=balanced")
        c.close()
        time.sleep(0.5)
        after = set(os.listdir(self.remote.server.cache.dir)) if os.path.isdir(self.remote.server.cache.dir) else set()
        self.assertEqual(before, after)


GOLDEN_PI_PICKS = ['Delta/Record Delta (2021)/02 Song 2.flac', 'Epsilon/Record Epsilon (2021)/02 Song 2.flac']

if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]] + [a for a in sys.argv[1:] if a != "-v"] , verbosity=1)
