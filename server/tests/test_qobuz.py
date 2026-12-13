import base64
import io
import json
import os
import random
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import qobuz  # noqa: E402

COVER = "https://static.qobuz.com/images/covers/ab/cd/abcdef1234567_600.jpg"
ALBUM = {"id": "abc123", "title": "Harbour Lights", "version": "Deluxe", "artist": {"id": 42, "name": "The Quiet Meridian"},
         "image": {"large": COVER, "small": COVER.replace("_600", "_230")}, "maximum_bit_depth": 24,
         "maximum_sampling_rate": 96.0, "hires": True, "hires_streamable": True, "streamable": True, "tracks_count": 2,
         "duration": 400, "release_date_original": "2019-05-03", "label": {"name": "Blue Door"}, "genre": {"name": "Jazz"},
         "upc": "0123456789012", "parental_warning": False, "product_type": "album", "media_count": 1,
         "description": "<p>A <b>quiet</b> record.</p>", "awards": [{"name": "Diapason d'or"}],
         "goodies": [{"name": "Livret numérique", "file_format_id": 21, "url": "https://x/y.pdf"}],
         "tracks": {"items": [
             {"id": 1001, "title": "Opening", "duration": 200, "track_number": 1, "media_number": 1, "streamable": True,
              "hires_streamable": True, "maximum_bit_depth": 24, "performers": "Ann Lee, Piano - Bo Ray, Bass, Producer",
              "composer": {"name": "C. Auteur"}, "performer": {"id": 42, "name": "The Quiet Meridian"}},
             {"id": 1002, "title": "Preview only", "duration": 200, "track_number": 2, "streamable": False, "previewable": True,
              "performer": {"id": 42, "name": "The Quiet Meridian"}}]}}


class FakeResp:
    def __init__(self, data):
        self.data = data

    def read(self):
        return json.dumps(self.data).encode()


def body_of(req):
    """The request's body: JSON, or the fields of a form (a dict of strings)."""
    if not req.data:
        return None
    if dict(req.header_items()).get("Content-type", "").startswith("text/plain"):
        return {"text": req.data.decode()}
    if dict(req.header_items()).get("Content-type") == "application/x-www-form-urlencoded":
        return {k: v[0] for k, v in urllib.parse.parse_qs(req.data.decode()).items()}
    return json.loads(req.data)


class Fake:
    """An opener: answers by method name, records the requests (url, headers)."""
    def __init__(self, answers):
        self.answers, self.calls, self.bodies = answers, [], []

    def __call__(self, req, timeout):
        self.calls.append((req.full_url, dict(req.header_items())))
        method = req.full_url.split("/0.2/")[1].split("?")[0]
        self.bodies.append((method, body_of(req), req.get_method()))
        a = self.answers[method]
        if callable(a):                                   # by the request: a(url, body)
            a = a(req.full_url, body_of(req))
        if isinstance(a, int):
            raise urllib.error.HTTPError(req.full_url, a, "x", {}, io.BytesIO(b""))
        return FakeResp(a)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def make(answers, connected=True, secret="0" * 32):
    d = tempfile.mkdtemp()
    path = os.path.join(d, "session.json")

    def write_private(p, data):
        with open(p, "w") as f:
            json.dump(data, f)
        os.chmod(p, 0o600)

    def read_json(p):
        try:
            with open(p) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    s = qobuz.QobuzSession(path, write_private, read_json)
    if connected:
        s.save("tok-1234567890", "123456789", secret)
    clk, fake = Clock(), Fake(answers)
    client = qobuz.QobuzClient(s, opener=fake, clock=clk, sleep=clk.sleep)
    return s, client, fake, clk, path


class ShapeTests(unittest.TestCase):
    def test_album_json_like_tidal(self):
        a = qobuz.album_json(ALBUM)
        self.assertEqual(a["id"], "abc123")
        self.assertEqual(a["title"], "Harbour Lights (Deluxe)")
        self.assertEqual((a["artist"], a["artistId"], a["year"], a["tracks"], a["quality"]), ("The Quiet Meridian", 42, 2019, 2, "hires"))
        self.assertEqual(a["format"], {"bits": 24, "rate": 96000})
        self.assertEqual(a["cover"], "/api/qobuz/cover/abcdef1234567?s=320")
        self.assertFalse(a["atmos"])

    def test_quality(self):
        self.assertEqual(qobuz.quality_of({"maximum_bit_depth": 16, "streamable": True}), "lossless")
        self.assertEqual(qobuz.quality_of({"hires_streamable": True}), "hires")
        self.assertEqual(qobuz.quality_of({"streamable": False}), "high")
        self.assertEqual(qobuz.quality_of({"streamable": False, "previewable": True}), "lossless")

    def test_a_foreign_image_is_never_used(self):
        self.assertIsNone(qobuz.image_of({"image": {"large": "https://evil.example/x.jpg"}}))
        self.assertIsNone(qobuz.cover_path("https://evil.example/images/covers/ab/cd/x_1.jpg", 320))

    def test_album_detail(self):
        d = qobuz.album_detail(ALBUM)
        self.assertEqual((d["label"], d["genre"], d["upc"], d["awards"], d["booklet"]), ("Blue Door", "Jazz", "0123456789012", ["Diapason d'or"], True))
        self.assertEqual(d["description"], "A quiet record.")
        self.assertEqual([t["n"] for t in d["items"]], [1, 2])
        self.assertTrue(d["items"][0]["available"] and not d["items"][0]["preview"])
        self.assertTrue(d["items"][1]["available"] and d["items"][1]["preview"])      # a 30 s extract is flagged, not hidden
        self.assertEqual(d["items"][0]["credits"][0], {"name": "Ann Lee", "roles": ["Piano"]})
        self.assertEqual(d["items"][0]["credits"][1], {"name": "Bo Ray", "roles": ["Bass", "Producer"]})
        self.assertEqual(d["items"][0]["credits"][2]["roles"], ["Composer"])

    def test_track_and_playlist_and_artist(self):
        t = qobuz.track_json(dict(ALBUM["tracks"]["items"][0], album={"id": "abc123", "title": "Harbour Lights", "image": ALBUM["image"]}))
        self.assertEqual((t["albumId"], t["quality"], t["cover"]), ("abc123", "hires", "/api/qobuz/cover/abcdef1234567?s=160"))
        p = qobuz.playlist_json({"id": 7, "name": "Calm", "tracks_count": 3, "duration": 600, "owner": {"name": "Qobuz"}, "images300": [COVER]})
        self.assertEqual((p["id"], p["title"], p["creator"]), ("7", "Calm", "Qobuz"))
        self.assertEqual(qobuz.artist_json({"id": 42, "name": "A", "image": {"large": COVER}})["picture"], "/api/qobuz/cover/abcdef1234567?s=320")


class SessionTests(unittest.TestCase):
    def test_token_file_is_private_and_validated(self):
        s, _, _, _, path = make({}, connected=False)
        self.assertFalse(s.connected)
        with self.assertRaises(qobuz.QobuzError):
            s.save("short", "123456789")
        with self.assertRaises(qobuz.QobuzError):
            s.save("tok-1234567890", "not-a-number")
        with self.assertRaises(qobuz.QobuzError):
            s.save("tok-1234567890", "123456789", "nothex")
        s.save("tok-1234567890", "123456789")
        self.assertTrue(s.connected)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        s.clear()
        self.assertFalse(s.connected)
        self.assertFalse(os.path.exists(path))


class ClientTests(unittest.TestCase):
    def test_headers_and_not_connected(self):
        s, c, fake, _, _ = make({"album/get": ALBUM})
        c.get("album/get", {"album_id": "abc123"})
        url, headers = fake.calls[0]
        self.assertIn("album_id=abc123", url)
        self.assertEqual(headers["X-app-id"], "123456789")
        self.assertEqual(headers["X-user-auth-token"], "tok-1234567890")
        s.clear()
        with self.assertRaises(qobuz.QobuzError) as cm:
            c.get("album/get", {"album_id": "abc123"})
        self.assertEqual((cm.exception.code, cm.exception.status), ("qobuz_not_connected", 401))
        self.assertEqual(len(fake.calls), 1)

    def test_requests_are_spaced_and_signed_ones_need_a_secret(self):
        s, c, fake, clk, _ = make({"a/b": {}, "favorite/getUserFavorites": {}})
        c.get("a/b")
        before = clk.t
        c.get("a/b")
        self.assertGreaterEqual(clk.t - before, qobuz.SPACING - 1e-6)
        c.get("favorite/getUserFavorites", {"type": "albums"}, signed=True)
        url = fake.calls[-1][0]
        self.assertIn("request_ts=", url)
        self.assertIn("request_sig=", url)
        s.save("tok-1234567890", "123456789", None)
        with self.assertRaises(qobuz.QobuzError) as cm:
            c.get("favorite/getUserFavorites", {"type": "albums"}, signed=True)
        self.assertEqual(cm.exception.code, "qobuz_no_secret")

    def test_list_calls_try_unsigned_first_and_ask_for_the_secret_only_when_refused(self):
        s, c, fake, _, _ = make({"favorite/getUserFavorites": {}})
        s.save("tok-1234567890", "123456789", None)
        c.get("favorite/getUserFavorites", {"type": "albums"}, signed="auto")
        self.assertNotIn("request_sig=", fake.calls[-1][0])                 # no secret: unsigned
        s.save("tok-1234567890", "123456789", "a" * 32)
        c.get("favorite/getUserFavorites", {"type": "albums"}, signed="auto")
        self.assertIn("request_sig=", fake.calls[-1][0])                    # a secret: signed
        s2, c2, _, _, _ = make({"favorite/getUserFavorites": 400})
        s2.save("tok-1234567890", "123456789", None)
        with self.assertRaises(qobuz.QobuzError) as cm:
            c2.get("favorite/getUserFavorites", {"type": "albums"}, signed="auto")
        self.assertEqual(cm.exception.code, "qobuz_no_secret")

    def test_file_url_signed_with_track_id_and_format_id_only(self):
        s, c, fake, _, _ = make({"track/getFileUrl": {"url": "https://stream.example/abc.flac", "mime_type": "audio/flac",
                                                        "bit_depth": 16, "sampling_rate": 44.1}})
        info = qobuz.file_url(c, 2520476, "lossless")
        self.assertEqual(info, {"url": "https://stream.example/abc.flac", "format": "flac", "bits": 16, "rate": 44.1, "mime": "audio/flac"})
        url, _ = fake.calls[-1]
        q = dict(x.split("=") for x in url.split("?", 1)[1].split("&"))
        self.assertEqual(set(q) - {"request_ts", "request_sig"}, {"track_id", "format_id", "intent"})   # the scheme of the open tools: format_id, intent=stream, track_id
        self.assertEqual(q["format_id"], "6")                                                  # lossless -> format_id 6

    def test_file_url_quality_picks_the_format_id(self):
        s, c, fake, _, _ = make({"track/getFileUrl": {"url": "u", "mime_type": "audio/mpeg"}})
        qobuz.file_url(c, 1, "mp3")
        self.assertIn("format_id=5", fake.calls[-1][0])
        qobuz.file_url(c, 1, "hires96")
        self.assertIn("format_id=7", fake.calls[-1][0])
        qobuz.file_url(c, 1, "hires")
        self.assertIn("format_id=27", fake.calls[-1][0])

    def test_file_url_without_a_secret_or_without_a_url_raises(self):
        s, c, fake, _, _ = make({"track/getFileUrl": {"url": "u"}}, secret=None)
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.file_url(c, 1, "hires")
        self.assertEqual(cm.exception.code, "qobuz_no_secret")
        s2, c2, fake2, _, _ = make({"track/getFileUrl": {"sample": True}})           # Qobuz refuses the quality: no url
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.file_url(c2, 1, "hires")
        self.assertEqual(cm.exception.code, "qobuz_hires_not_streamable")

    def test_signature_scheme(self):
        import hashlib
        sig = qobuz.request_sig("track/getFileUrl", {"format_id": 6, "track_id": 5, "app_id": "x"}, 111, "s" * 32)
        self.assertEqual(sig, hashlib.md5(("trackgetFileUrl" + "format_id6track_id5" + "111" + "s" * 32).encode()).hexdigest())

    def test_429_and_403_pause_everything_401_asks_for_a_login(self):
        _, c, fake, clk, _ = make({"a/b": 429})
        with self.assertRaises(qobuz.QobuzError) as cm:
            c.get("a/b")
        self.assertEqual(cm.exception.code, "qobuz_paused")
        self.assertGreater(c.paused_for(), 50)
        n = len(fake.calls)
        with self.assertRaises(qobuz.QobuzError):
            c.get("a/b")
        self.assertEqual(len(fake.calls), n)                         # nothing sent while paused
        clk.t += 61
        self.assertEqual(c.paused_for(), 0)
        _, c2, _, clk2, _ = make({"a/b": 403})
        with self.assertRaises(qobuz.QobuzError):
            c2.get("a/b")
        self.assertGreater(c2.paused_for(), 1500)
        _, c3, _, _, _ = make({"a/b": 401})
        with self.assertRaises(qobuz.QobuzError) as cm:
            c3.get("a/b")
        self.assertEqual((cm.exception.code, cm.exception.status), ("qobuz_login_required", 401))

    def test_the_token_never_reaches_the_log(self):
        s, _, _, clk, _ = make({"a/b": 500})
        logged = []
        c = qobuz.QobuzClient(s, opener=Fake({"a/b": 500}), log=lambda *a: logged.append(" ".join(map(str, a))), clock=clk, sleep=clk.sleep)
        with self.assertRaises(qobuz.QobuzError):
            c.get("a/b")
        self.assertTrue(logged)
        self.assertFalse(any("tok-1234567890" in x or "123456789" in x for x in logged))


class CatalogTests(unittest.TestCase):
    def catalog(self, answers):
        s, c, fake, clk, _ = make(answers)
        return qobuz.QobuzCatalog(c, clock=clk), fake

    def test_home_has_one_row_per_non_empty_shelf_and_survives_a_missing_one(self):
        answers = {"album/getFeatured": {"albums": {"items": [ALBUM]}}}
        cat, fake = self.catalog(answers)
        rows = cat.home()["rows"]
        self.assertEqual([r["key"] for r in rows], list(qobuz.FEATURED))
        self.assertEqual(rows[0]["items"][0]["title"], "Harbour Lights (Deluxe)")
        n = len(fake.calls)
        cat.home()
        self.assertEqual(len(fake.calls), n)                          # cached
        cat2, _ = self.catalog({"album/getFeatured": 500})
        self.assertEqual(cat2.home(), {"rows": []})

    def test_search_album_artist_playlist(self):
        cat, _ = self.catalog({"catalog/search": {"albums": {"items": [ALBUM]}, "tracks": {"items": ALBUM["tracks"]["items"]},
                                                  "artists": {"items": [{"id": 42, "name": "A"}]}, "playlists": {"items": []}},
                               "album/get": ALBUM,
                               "artist/page": {"id": 42, "name": "A", "biography": {"content": "<i>Bio</i>"}, "top_tracks": ALBUM["tracks"]["items"][:1],
                                               "similar_artists": {"items": [{"id": 43, "name": "B"}]}},
                               "playlist/get": {"id": 7, "name": "Calm", "tracks": {"items": ALBUM["tracks"]["items"]}}})
        r = cat.search(" harbour ")
        self.assertEqual((len(r["albums"]), len(r["tracks"]), len(r["artists"])), (1, 2, 1))
        self.assertEqual(cat.search("   "), {"albums": [], "tracks": [], "artists": [], "playlists": []})
        self.assertEqual(cat.album("abc123")["upc"], "0123456789012")
        a = cat.artist(42)
        self.assertEqual((a["bio"], len(a["top"]), a["similar"][0]["name"]), ("Bio", 1, "B"))
        self.assertEqual(len(cat.playlist(7)["items"]), 2)
        for bad in ("../x", "a b", ""):
            with self.assertRaises(ValueError):
                cat.album(bad)
        with self.assertRaises(ValueError):
            cat.artist("x")

    def test_favourite_ids_and_changes(self):
        cat, fake = self.catalog({"favorite/getUserFavoriteIds": {"albums": ["abc123", "x9"], "tracks": [1001], "artists": [{"id": 42}]},
                                  "favorite/create": {"status": "success"}, "favorite/delete": {"status": "success"},
                                  "favorite/getUserFavorites": {"albums": {"items": [ALBUM], "total": 1}}})
        ids = cat.fav_ids()
        self.assertEqual(ids, {"album": {"abc123", "x9"}, "track": {"1001"}, "artist": {"42"}})
        cat.favorites("albums")
        self.assertEqual(cat.favorite("album", "abc123", False), {"ok": True, "kind": "album", "id": "abc123", "favorite": False})
        self.assertEqual(cat.favorite("track", 1001, True)["favorite"], True)
        posts = [(m, b, v) for m, b, v in fake.bodies if m.startswith("favorite/") and v == "POST"]
        self.assertEqual(posts, [("favorite/delete", {"album_ids": "abc123"}, "POST"), ("favorite/create", {"track_ids": "1001"}, "POST")])
        self.assertTrue(all("request_sig" not in u for u, _ in fake.calls if "favorite/create" in u or "favorite/delete" in u))
        n = len(fake.calls)
        cat.fav_ids(); cat.favorites("albums")
        self.assertEqual(len(fake.calls), n + 2)          # the caches were dropped by the change
        for kind, ident in (("playlist", "1"), ("album", "../x"), ("track", "abc"), ("artist", "")):
            with self.assertRaises(ValueError):
                cat.favorite(kind, ident, True)

    def test_favourites_and_purchases_are_signed_and_bounded(self):
        cat, fake = self.catalog({"favorite/getUserFavorites": {"albums": {"items": [ALBUM], "total": 1}},
                                  "purchase/getUserPurchases": {"albums": {"items": [ALBUM], "total": 1}}})
        self.assertEqual(cat.favorites("albums")["total"], 1)
        self.assertEqual(cat.purchases("albums")["items"][0]["id"], "abc123")
        self.assertTrue(all("request_sig=" in u for u, _ in fake.calls))
        self.assertIn("limit=100", fake.calls[0][0])
        cat.favorites("albums", 0, 100000)
        self.assertNotIn("limit=100000", fake.calls[-1][0])
        for bad in ("playlists", "x"):
            with self.assertRaises(ValueError):
                cat.favorites(bad)
        with self.assertRaises(ValueError):
            cat.purchases("artists")

    def test_errors_of_the_client_reach_the_caller(self):
        cat, _ = self.catalog({"album/get": 401})
        with self.assertRaises(qobuz.QobuzError) as cm:
            cat.album("abc123")
        self.assertEqual(cm.exception.code, "qobuz_login_required")

    def test_track_by_id(self):
        cat, _ = self.catalog({"track/get": ALBUM["tracks"]["items"][0]})
        t = cat.track(1001)
        self.assertEqual((t["id"], t["title"]), (1001, "Opening"))
        with self.assertRaises(ValueError):
            cat.track("not-a-number")


class TrackFileTests(unittest.TestCase):
    """QobuzTrackFile: the quality fallback (hires -> hires96 -> lossless -> mp3 on qobuz_hires_not_streamable) and the
    direct download (its own opener, never the throttled API client)."""

    def client(self, answers):
        s, c, fake, clk, _ = make(answers)
        return c, fake

    def test_stream_steps_down_on_hires_not_streamable_only(self):
        c, fake = self.client({"track/getFileUrl": [{"sample": True}, {"sample": True}, {"url": "https://cdn/x.flac", "mime_type": "audio/flac"}]})
        # getFileUrl answered in order: hires refused, hires96 refused, lossless accepted
        def side(method, params=None, signed=False, auth=True):
            return fake.answers["track/getFileUrl"].pop(0)
        c.get = side
        tf = qobuz.QobuzTrackFile(c)
        info = tf.stream(1, "hires")
        self.assertEqual(info["url"], "https://cdn/x.flac")

    def test_stream_stops_at_mp3_and_reraises_the_last_refusal(self):
        c, fake = self.client({"track/getFileUrl": {"sample": True}})    # always refused
        tf = qobuz.QobuzTrackFile(c)
        with self.assertRaises(qobuz.QobuzError) as cm:
            tf.stream(1, "hires")
        self.assertEqual(cm.exception.code, "qobuz_hires_not_streamable")
        self.assertEqual(len(fake.calls), len(qobuz.QUALITY_STEPS))        # one try per step, no more

    def test_stream_does_not_step_down_on_a_different_refusal(self):
        s, c, fake, _, _ = make({}, secret=None)       # no secret: file_url always raises qobuz_no_secret
        tf = qobuz.QobuzTrackFile(c)
        with self.assertRaises(qobuz.QobuzError) as cm:
            tf.stream(1, "hires")
        self.assertEqual(cm.exception.code, "qobuz_no_secret")
        self.assertEqual(fake.calls, [])        # file_url never reached the network: no secret, refused before the call

    def test_fetch_downloads_to_dest_and_renames_from_part(self):
        c, fake = self.client({"track/getFileUrl": {"url": "https://cdn/x.flac", "mime_type": "audio/flac", "bit_depth": 24, "sampling_rate": 96.0}})
        d = tempfile.mkdtemp()
        dest = os.path.join(d, "01 - Track.flac")

        class FakeBody:
            def __init__(self, data):
                self.data = data
            def read(self, n=-1):
                chunk, self.data = self.data[:n] if n > 0 else self.data, self.data[n:] if n > 0 else b""
                return chunk
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        downloaded = []
        def opener(req, timeout):
            downloaded.append(req.full_url)
            return FakeBody(b"x" * 5000)
        tf = qobuz.QobuzTrackFile(c, opener=opener)
        got = tf.fetch({"id": 1}, dest, threading.Event(), "hires")
        self.assertEqual(downloaded, ["https://cdn/x.flac"])
        self.assertTrue(os.path.isfile(dest) and not os.path.isfile(dest + ".part"))
        self.assertEqual(os.path.getsize(dest), 5000)
        self.assertEqual((got["format"], got["bits"], got["rate"]), ("flac", 24, 96.0))

    def test_fetch_aborted_removes_the_part_file_and_raises(self):
        c, _ = self.client({"track/getFileUrl": {"url": "https://cdn/x.flac", "mime_type": "audio/flac"}})
        d = tempfile.mkdtemp()
        dest = os.path.join(d, "01 - Track.flac")

        class SlowBody:
            def read(self, n=-1):
                return b"y" * 100
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        tf = qobuz.QobuzTrackFile(c, opener=lambda req, timeout: SlowBody())
        abort = threading.Event()
        abort.set()
        with self.assertRaises(RuntimeError):
            tf.fetch({"id": 1}, dest, abort, "hires")
        self.assertFalse(os.path.isfile(dest) or os.path.isfile(dest + ".part"))

    def test_fetch_refuses_a_too_small_answer(self):
        c, _ = self.client({"track/getFileUrl": {"url": "https://cdn/x.flac", "mime_type": "audio/flac"}})
        d = tempfile.mkdtemp()
        dest = os.path.join(d, "01 - Track.flac")

        class TinyBody:
            def __init__(self):
                self.sent = False
            def read(self, n=-1):
                if self.sent:
                    return b""
                self.sent = True
                return b"x" * 10
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        tf = qobuz.QobuzTrackFile(c, opener=lambda req, timeout: TinyBody())
        with self.assertRaises(qobuz.QobuzError) as cm:
            tf.fetch({"id": 1}, dest, threading.Event(), "hires")
        self.assertEqual(cm.exception.code, "qobuz_empty")
        self.assertFalse(os.path.isfile(dest) or os.path.isfile(dest + ".part"))


class CoverTests(unittest.TestCase):
    def test_url_rebuild_sizes_and_host(self):
        qobuz.COVER_DIRS.clear()
        self.assertEqual(qobuz.cover_url("0060075353774", 320), "https://static.qobuz.com/images/covers/74/37/0060075353774_300.jpg")
        self.assertEqual(qobuz.cover_url("0060075353774", 600).rsplit("_", 1)[1], "600.jpg")
        self.assertEqual(qobuz.cover_url("0060075353774", 9999).rsplit("_", 1)[1], "600.jpg")
        self.assertIsNone(qobuz.cover_url("../etc", 300))
        self.assertIsNone(qobuz.cover_url("a/b", 300))

    def test_cache_cap_and_refusal(self):
        d = tempfile.mkdtemp()
        n = []
        c = qobuz.QobuzCovers(d, lambda url: n.append(url) or b"x" * 100)
        c.CAP = 250
        for i in ("aaaa1", "aaaa2", "aaaa3"):
            self.assertTrue(c.get(i, 50))
        self.assertLess(len(os.listdir(d)), 3)
        self.assertIsNone(qobuz.QobuzCovers(d, lambda url: None).get("zzzz9", 50))


class LoginTests(unittest.TestCase):
    def test_login_keeps_valid_forgets_refused(self):
        s, client, fake, clk, path = make({"user/get": {"display_name": "Someone"}}, connected=False)
        cat = qobuz.QobuzCatalog(client, clock=clk)
        self.assertEqual(qobuz.login(s, client, cat, "tok-1234567890", "123456789"), "Someone")
        self.assertEqual(s.load()["user"], "Someone")
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        fake.answers["user/get"] = 401
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.login(s, client, cat, "tok-1234567890", "123456789")
        self.assertEqual(cm.exception.code, "qobuz_bad_token")
        self.assertFalse(s.connected)



PW, MAIL = "Zx9-hunter2-SENTINEL", "someone.sentinel@example.org"
LOGIN_OK = {"user_auth_token": "tok-from-qobuz-123", "user": {"display_name": "Some One", "credential": {"label": "Studio Premier", "parameters": {"hires_streaming": True, "lossless_streaming": True}}}}


class SignInTests(unittest.TestCase):
    def setUp(self):
        self.logs = []

    def build(self, login, connected=False, app=True):
        s, client, fake, clk, path = make({"user/login": login, "user/get": LOGIN_OK["user"] | {"login": "so"}}, connected=False)
        client.log = lambda *a: self.logs.append(" ".join(str(x) for x in a))
        if app:
            s.save_app("123456789")
        return s, client, fake, qobuz.QobuzCatalog(client, clock=clk), path

    def test_sign_in_keeps_only_the_token_and_the_name(self):
        s, client, fake, cat, path = self.build(LOGIN_OK)
        self.assertEqual(qobuz.sign_in(s, client, cat, MAIL, PW), "Some One")
        self.assertEqual(len(fake.calls), 1)                              # ONE call
        url, headers = fake.calls[0]
        self.assertIn("/user/login?", url)
        self.assertNotIn("X-user-auth-token", headers)
        d = s.load()
        self.assertEqual((d["token"], d["user"], d["app_id"]), ("tok-from-qobuz-123", "Some One", "123456789"))
        self.assertTrue(s.connected)
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")

    def test_the_password_and_the_mail_are_nowhere(self):
        for login in (LOGIN_OK, 401, 400, 429, 403, 500, {"nothing": 1}, {"user_auth_token": 5}):
            s, client, fake, cat, path = self.build(login)
            err = ""
            try:
                qobuz.sign_in(s, client, cat, MAIL, PW)
            except qobuz.QobuzError as ex:
                err = "%s %s %r %r" % (ex.code, ex.status, ex, ex.args)
            with open(path) as f:
                stored = f.read()
            for secret in (PW, MAIL, "hunter2"):
                self.assertNotIn(secret, stored)
                self.assertNotIn(secret, err)
                self.assertNotIn(secret, "\n".join(self.logs))
                self.assertNotIn(secret, repr(s.load()))
        self.assertTrue(self.logs)                                       # (the refusals were logged, without it)

    def test_error_codes(self):
        cases = ((401, "qobuz_bad_credentials"), (400, "qobuz_bad_app_id"), (429, "qobuz_paused"), (403, "qobuz_paused"), ({"x": 1}, "qobuz_error"))
        for login, code in cases:
            s, client, fake, cat, path = self.build(login)
            with self.assertRaises(qobuz.QobuzError) as cm:
                qobuz.sign_in(s, client, cat, MAIL, PW)
            self.assertEqual(cm.exception.code, code)
            self.assertFalse(s.connected)

    def test_no_app_id_runs_the_discovery_and_its_failure_is_a_stable_code(self):
        s, client, fake, cat, path = self.build(LOGIN_OK, app=False)

        def failing():
            raise qobuz.QobuzError("qobuz_discovery_failed", 502)
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.sign_in(s, client, cat, MAIL, PW, discover=failing)
        self.assertEqual((cm.exception.code, fake.calls), ("qobuz_discovery_failed", []))      # no login attempted
        self.assertFalse(s.load().get("app_id"))

    def test_unreachable_and_bad_input(self):
        s, client, fake, cat, path = self.build(LOGIN_OK)
        for bad in (("", PW), (MAIL, ""), (None, PW), (MAIL, 5)):
            with self.assertRaises(qobuz.QobuzError) as cm:
                qobuz.sign_in(s, client, cat, *bad, discover=lambda: 1 / 0)
            self.assertEqual(cm.exception.code, "qobuz_bad_credentials")
        self.assertEqual(fake.calls, [])
        client.opener = lambda req, timeout: (_ for _ in ()).throw(urllib.error.URLError("down " + req.full_url))
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.sign_in(s, client, cat, MAIL, PW)
        self.assertEqual(cm.exception.code, "qobuz_unreachable")
        self.assertNotIn(PW, str(cm.exception))

    def test_sign_in_keeps_the_secret_given_with_the_app(self):
        s, client, fake, cat, path = self.build(LOGIN_OK)
        s.save_app("123456789", "ab" * 16)
        qobuz.sign_in(s, client, cat, MAIL, PW)
        self.assertEqual(s.load()["secret"], "ab" * 16)

    def test_check_reports_the_account_and_an_expired_token_asks_for_a_new_sign_in(self):
        s, client, fake, cat, path = self.build(LOGIN_OK)
        qobuz.sign_in(s, client, cat, MAIL, PW)
        self.assertEqual(qobuz.check(client), {"user": "Some One", "plan": "Studio Premier", "quality": "hires"})
        fake.answers["user/get"] = {"display_name": "Free", "credential": {}}
        self.assertEqual(qobuz.check(client)["quality"], "none")
        fake.answers["user/get"] = 401
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.check(client)
        self.assertEqual(cm.exception.code, "qobuz_login_required")
        d = s.load()
        self.assertTrue(d.get("expired") and not d.get("token") and d["app_id"] == "123456789" and d["user"] == "Some One")

    def test_track_test_never_returns_the_url(self):
        s, client, fake, cat, path = self.build(LOGIN_OK)
        s.save_app("123456789", "ab" * 16)
        qobuz.sign_in(s, client, cat, MAIL, PW)
        fake.answers["track/getFileUrl"] = {"url": "https://cdn/x?sig=SECRETSIG", "mime_type": "audio/flac", "bit_depth": 24, "sampling_rate": 96}
        out = qobuz.test_track(client, 1001, "hires")
        self.assertEqual(out, {"format": "flac", "bits": 24, "rate": 96})
        self.assertNotIn("SECRETSIG", repr(out))


SECRET_OK = "ab" * 16
FAKE_APP = "987654321"
FAKE_KEY = "Zk3pQ9wLm2"


def fake_bundle(app_id=FAKE_APP, secrets=("0" * 32, SECRET_OK)):
    """A fake of the web player's script, in the shape the parser reads: seeds, then info and extras per time zone.
    Each secret is stored as base64 split in three, with 44 junk characters after the extras (dropped by the scheme)."""
    zones = ["alpha", "bravo", "charlie"]
    out = 'x={production:{api:{appId:"%s",appSecret:"%s"}},privateKey: "%s"};' % (app_id, "f" * 32, FAKE_KEY)
    for i, sec in enumerate(secrets):
        b = base64.b64encode(sec.encode()).decode()
        z = zones[i]
        out += 'a.initialSeed("%s",window.utimezone.%s);' % (b[:10], z)
        out += '{name:"Europe/%s",info:"%s",extras:"%s"}' % (z.capitalize(), b[10:20], b[20:] + "J" * 44)
    return out


def fake_web(bundle, login_page=None, calls=None):
    def opener(req, timeout):
        url = req.full_url
        if calls is not None:
            calls.append((url, dict(req.header_items())))
        if url.endswith("/login"):
            body = login_page if login_page is not None else '<html><script src="/resources/9.9.9-b001/bundle.js"></script></html>'
        elif url.endswith("/bundle.js"):
            body = bundle
        else:
            raise urllib.error.URLError("unexpected " + url)
        return io.BytesIO(body.encode())
    return opener


class mock_limit:
    def __init__(self, n):
        self.n = n

    def __enter__(self):
        self.old, qobuz.FETCH_LIMIT = qobuz.FETCH_LIMIT, self.n

    def __exit__(self, *a):
        qobuz.FETCH_LIMIT = self.old


class DiscoverTests(unittest.TestCase):
    def test_parse_and_discover(self):
        calls = []
        found = qobuz.discover(fake_web(fake_bundle(), calls=calls))
        self.assertEqual(found, {"app_id": FAKE_APP, "candidates": ["0" * 32, SECRET_OK], "private_key": FAKE_KEY})
        self.assertEqual([c[0] for c in calls], ["https://play.qobuz.com/login", "https://play.qobuz.com/resources/9.9.9-b001/bundle.js"])
        self.assertEqual(calls[0][1]["User-agent"], "OPPO-USB-Music")

    def test_a_changed_site_fails_cleanly(self):
        for web in (fake_web("", login_page="<html>no script</html>"), fake_web("nothing useful"), fake_web(fake_bundle(app_id="12")),
                    lambda req, timeout: (_ for _ in ()).throw(urllib.error.URLError("offline"))):
            with self.assertRaises(qobuz.QobuzError) as cm:
                qobuz.discover(web)
            self.assertEqual(cm.exception.code, "qobuz_discovery_failed")
            self.assertNotIn(SECRET_OK, repr(cm.exception))

    def test_only_https_qobuz_hosts_and_a_size_limit(self):
        self.assertTrue(qobuz.allowed_url("https://play.qobuz.com/login"))
        for bad in ("http://play.qobuz.com/login", "https://qobuz.com.evil.example/x", "https://evilqobuz.com/x", "file:///etc/passwd"):
            self.assertFalse(qobuz.allowed_url(bad))
        with self.assertRaises(qobuz.QobuzError):
            qobuz.discover(fake_web("x", login_page='<script src="https://evil.example/bundle.js"></script>'))
        with mock_limit(100):
            with self.assertRaises(qobuz.QobuzError):
                qobuz.discover(fake_web("y" * 500))


def sig_of(url, secret):
    ts = int(url.split("request_ts=")[1].split("&")[0])
    return qobuz.request_sig("trackgetFileUrl", {"format_id": 5, "intent": "stream", "track_id": 77}, ts, secret)


class AutoSignInTests(unittest.TestCase):
    """The one-form flow with fake values: discovery, login, then the secret is found by trying the candidates."""
    def setUp(self):
        self.logs = []
        self.answers = {"user/login": LOGIN_OK,
                        "catalog/search": {"tracks": {"items": [{"id": 76, "streamable": False}, {"id": 77, "streamable": True}]}},
                        "track/getFileUrl": lambda url, body: {"url": "https://cdn/never-read"} if sig_of(url, SECRET_OK) in url else 400}
        self.s, self.client, self.fake, self.clk, self.path = make(self.answers, connected=False)
        self.client.log = lambda *a: self.logs.append(" ".join(map(str, a)))
        self.cat = qobuz.QobuzCatalog(self.client, clock=self.clk)

    def test_full_flow_keeps_app_id_and_the_validated_secret_only_in_the_private_file(self):
        found = qobuz.discover(fake_web(fake_bundle()))
        self.assertEqual(qobuz.sign_in(self.s, self.client, self.cat, MAIL, PW, discover=lambda: found), "Some One")
        d = self.s.load()
        self.assertEqual((d["app_id"], d["secret"], d["auto"]), (FAKE_APP, SECRET_OK, True))
        self.assertNotIn("candidates", d)                               # the unused ones are dropped once one works
        self.assertEqual([m for m, b, g in self.fake.bodies], ["user/login", "catalog/search", "track/getFileUrl", "track/getFileUrl"])
        self.assertEqual(self.fake.calls[0][1]["X-app-id"], FAKE_APP)
        stored = open(self.path).read()
        for v in (PW, MAIL, "never-read"):
            self.assertNotIn(v, stored)
            self.assertNotIn(v, "\n".join(self.logs))
        self.assertNotIn(SECRET_OK, "\n".join(self.logs))

    def test_the_secret_state_is_marked_and_reset_when_the_secret_changes(self):
        found = qobuz.discover(fake_web(fake_bundle()))
        qobuz.sign_in(self.s, self.client, self.cat, MAIL, PW, discover=lambda: found)
        self.assertEqual(self.s.load()["secret_state"], "validated")
        self.s.mark_secret("refused")
        self.assertEqual(self.s.load()["secret_state"], "refused")
        d = self.s.load()
        self.s.save(d["token"], d["app_id"], "cd" * 16, user=d["user"])               # a new secret: nothing is known about it yet
        self.assertNotIn("secret_state", self.s.load())

    def test_no_working_candidate_keeps_browsing_and_says_so(self):
        self.answers["track/getFileUrl"] = 400
        self.assertEqual(qobuz.sign_in(self.s, self.client, self.cat, MAIL, PW, discover=lambda: {"app_id": FAKE_APP, "candidates": ["1" * 32, "2" * 32]}), "Some One")
        d = self.s.load()
        self.assertTrue(self.s.connected and not d.get("secret"))
        self.assertEqual(d["candidates"], ["1" * 32, "2" * 32])           # kept for "detect again"
        self.assertTrue(qobuz.detect_secret(self.s, self.client) is False)

    def test_a_probe_is_accepted_whatever_else_the_account_gets(self):
        for code in (401, 403):                                          # a free account: refused for another reason than the signature
            self.answers["track/getFileUrl"] = code
            s, client, fake, clk, path = make(self.answers, connected=False)
            cat = qobuz.QobuzCatalog(client, clock=clk)
            qobuz.sign_in(s, client, cat, MAIL, PW, discover=lambda: {"app_id": FAKE_APP, "candidates": ["1" * 32]})
            self.assertEqual(s.load()["secret"], "1" * 32)
            self.assertTrue(s.connected and client.paused_for() == 0)     # no pause, the token is not dropped

    def test_manual_app_id_is_not_flagged_auto_and_discovery_is_skipped(self):
        self.s.save_app("123456789")
        qobuz.sign_in(self.s, self.client, self.cat, MAIL, PW, discover=lambda: 1 / 0)
        self.assertFalse(self.s.load().get("auto"))
        self.assertEqual([m for m, b, g in self.fake.bodies], ["user/login"])


class OAuthTests(unittest.TestCase):
    CODE = "code-FAKE-1234abcd"

    def setUp(self):
        self.logs = []
        self.seen = {}

        def callback(url, body):
            q = dict(urllib.parse.parse_qsl(url.split("?", 1)[1]))
            self.seen["cb"] = q
            if q.get("code") != self.CODE or q.get("private_key") != FAKE_KEY or q.get("app_id") != FAKE_APP:
                return 401
            return {"token": "oauth-token-123456"}
        self.answers = {"oauth/callback": callback, "user/login": LOGIN_OK["user"] and {"user": {"display_name": "Oauth Person"}},
                        "user/get": {"display_name": "Oauth Person"},
                        "catalog/search": {"tracks": {"items": [{"id": 77, "streamable": True}]}},
                        "track/getFileUrl": lambda url, body: {"url": "https://cdn/never-read"} if sig_of(url, SECRET_OK) in url else 400}
        self.s, self.client, self.fake, self.clk, self.path = make(self.answers, connected=False)
        self.client.log = lambda *a: self.logs.append(" ".join(map(str, a)))
        self.cat = qobuz.QobuzCatalog(self.client, clock=self.clk)
        self.found = lambda: {"app_id": FAKE_APP, "candidates": ["0" * 32, SECRET_OK], "private_key": FAKE_KEY}

    def test_code_of_accepts_the_address_or_the_bare_code(self):
        c = self.CODE
        for pasted in (c, "http://localhost:47283/?code=%s" % c, "http://localhost:47283/?code_autorisation=%s&x=1" % c, "localhost:47283/?code=%s" % c,
                       "  http://localhost:1/#code=%s " % c, "?code=%s" % c):
            self.assertEqual(qobuz.code_of(pasted), c, pasted)
        for bad in ("", None, "http://localhost:1/", "has space in it", "<script>", "http://localhost:1/?error=denied", "a"):
            self.assertIsNone(qobuz.code_of(bad), bad)

    def test_the_address_to_open(self):
        url = qobuz.oauth_url(self.s, "http://localhost:47283", discover=self.found)
        self.assertEqual(url, "https://www.qobuz.com/signin/oauth?ext_app_id=%s&redirect_url=http://localhost:47283" % FAKE_APP)
        d = self.s.load()
        self.assertEqual((d["app_id"], d["private_key"], d["auto"]), (FAKE_APP, FAKE_KEY, True))
        self.assertNotIn(FAKE_KEY, url)
        for bad in ("https://evil.example", "http://evil.example:80", "javascript:alert(1)", ""):
            with self.assertRaises(qobuz.QobuzError):
                qobuz.oauth_url(self.s, bad, discover=self.found)

    def test_no_private_key_in_the_player_means_unavailable(self):
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.oauth_url(self.s, "http://localhost:47283", discover=lambda: {"app_id": FAKE_APP, "candidates": [], "private_key": None})
        self.assertEqual(cm.exception.code, "qobuz_oauth_unavailable")

    def test_finish_exchanges_the_code_and_keeps_only_the_token_and_the_name(self):
        qobuz.oauth_url(self.s, "http://localhost:47283", discover=self.found)
        name = qobuz.oauth_finish(self.s, self.client, self.cat, "http://localhost:47283/?code=" + self.CODE)
        self.assertEqual(name, "Oauth Person")
        self.assertEqual(self.seen["cb"], {"code": self.CODE, "private_key": FAKE_KEY, "app_id": FAKE_APP})
        d = self.s.load()
        self.assertEqual((d["token"], d["user"], d["secret"]), ("oauth-token-123456", "Oauth Person", SECRET_OK))
        methods = [(m, g) for m, b, g in self.fake.bodies]
        self.assertEqual(methods[:2], [("oauth/callback", "GET"), ("user/login", "POST")])
        profile = self.fake.bodies[1][1]
        self.assertEqual(profile, {"text": "extra=partner"})
        self.assertEqual(self.fake.calls[1][1]["X-user-auth-token"], "oauth-token-123456")
        self.assertNotIn("X-user-auth-token", self.fake.calls[0][1])
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        with open(self.path) as f:
            stored = f.read()
        for v in (self.CODE, "never-read"):
            self.assertNotIn(v, stored)
        for v in (self.CODE, FAKE_KEY, "oauth-token-123456", SECRET_OK):
            self.assertNotIn(v, "\n".join(self.logs))

    def test_refusals_are_coded_and_never_pause_or_leak(self):
        qobuz.oauth_url(self.s, "http://localhost:47283", discover=self.found)
        for status in (401, 403, 400):
            self.answers["oauth/callback"] = status
            with self.assertRaises(qobuz.QobuzError) as cm:
                qobuz.oauth_finish(self.s, self.client, self.cat, self.CODE)
            self.assertEqual(cm.exception.code, "qobuz_oauth_refused")
            self.assertEqual(self.client.paused_for(), 0)                  # a refused code does not pause Qobuz for half an hour
            self.assertNotIn(self.CODE, repr(cm.exception))
        self.assertFalse(self.s.connected)
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.oauth_finish(self.s, self.client, self.cat, "nothing usable here")
        self.assertEqual(cm.exception.code, "qobuz_oauth_bad_code")
        self.answers["oauth/callback"] = {"nope": 1}
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.oauth_finish(self.s, self.client, self.cat, self.CODE)
        self.assertEqual(cm.exception.code, "qobuz_error")

    def test_finish_without_start_is_unavailable_and_a_rejected_token_is_not_kept(self):
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.oauth_finish(self.s, self.client, self.cat, self.CODE)
        self.assertEqual(cm.exception.code, "qobuz_oauth_unavailable")
        self.s.save_app(FAKE_APP, private_key=FAKE_KEY)
        self.answers["user/login"] = 401                                       # profile refused, then user/get refused too
        self.answers["user/get"] = 401
        with self.assertRaises(qobuz.QobuzError) as cm:
            qobuz.oauth_finish(self.s, self.client, self.cat, self.CODE)
        self.assertEqual(cm.exception.code, "qobuz_oauth_refused")
        self.assertFalse(self.s.connected)


class FileRouteTests(unittest.TestCase):
    def mk(self, filedata):
        s, client, fake, clk, path = make({"user/get": {"display_name": "F"}}, connected=False)
        fp = os.path.join(os.path.dirname(path), "qobuz.json")
        if filedata is not None:
            with open(fp, "w") as f:
                json.dump(filedata, f)
        s.file_path = fp
        return s, client, fake, path

    def test_file_values_fill_what_session_lacks_and_are_reported(self):
        s, client, fake, path = self.mk({"app_id": "123456789", "secret": "cd" * 16, "token": "tok-file-1234567", "email": "x@y.z", "password": "nope"})
        d = s.load()
        self.assertEqual((d["app_id"], d["token"], d["from_file_token"]), ("123456789", "tok-file-1234567", True))
        self.assertTrue(s.connected)
        self.assertEqual(s.file_keys(), ["app_id", "secret", "token"])             # no e-mail, no password key is ever taken
        client.get("user/get")                                                      # and it is used
        self.assertEqual(fake.calls[0][1]["X-user-auth-token"], "tok-file-1234567")

    def test_disconnect_and_refused_token_are_not_undone_by_the_file(self):
        s, client, fake, path = self.mk({"app_id": "123456789", "token": "tok-file-1234567"})
        s.clear()
        self.assertFalse(s.connected)
        s2 = qobuz.QobuzSession(path, s._write, s._read, file_path=s.file_path)     # after a restart
        self.assertFalse(s2.connected)
        s3, client3, fake3, path3 = self.mk({"app_id": "123456789", "token": "tok-file-1234567"})
        fake3.answers["user/get"] = 401
        with self.assertRaises(qobuz.QobuzError):
            client3.get("user/get")
        self.assertFalse(s3.connected)
        self.assertTrue(s3.load()["app_id"])

    def test_no_file_no_change(self):
        s, client, fake, path = self.mk(None)
        self.assertEqual((s.load(), s.file_keys()), ({}, []))


def raw_track(i, artist="Band %d", title="Song %d", streamable=True, previewable=True, **extra):
    """A track as dynamic/suggest and track/get give it (performer, album with image, flags at the top)."""
    return dict({"id": i, "title": title % i if "%d" in title else title, "duration": 200, "streamable": streamable, "previewable": previewable,
                 "hires_streamable": False, "maximum_bit_depth": 16, "performer": {"id": 500 + i, "name": artist % i if "%d" in artist else artist},
                 "album": {"id": "al%d" % i, "title": "Album %d" % i, "image": {"large": COVER}}}, **extra)


def page_track(i, artist_id, name, title=None):
    """A track as artist/page's top_tracks gives it: the artist's name is {"display": ...}, the flags are under "rights"."""
    return {"id": i, "title": title or "Top %d" % i, "duration": 180, "artist": {"id": artist_id, "name": {"display": name}},
            "rights": {"streamable": True, "hires_streamable": True, "previewable": True},
            "album": {"id": "pa%d" % i, "title": "Disc %d" % i, "image": {"large": COVER}}}


def page(artist_id, name, tops):
    return {"id": artist_id, "name": {"display": name}, "biography": {"content": "Bio of " + name},
            "top_tracks": [page_track(i, artist_id, name) for i in tops], "similar_artists": {"items": []}}


class RadioTests(unittest.TestCase):
    """Qobuz has no radio: tracks from dynamic/suggest (POST), the similar artists (artist/getSimilarArtists) and their top
    tracks (artist/page), shaped like track_json's. Fake client, no network."""
    def catalog(self, answers):
        _, client, fake, clk, _ = make(answers)
        return qobuz.QobuzCatalog(client, clock=clk), fake, clk

    def test_artist_page_shapes_name_and_flags(self):
        cat, _, _ = self.catalog({"artist/page": page(7, "Pink Band", [70, 71])})
        a = cat.artist(7)
        self.assertEqual(a["name"], "Pink Band")                                  # {"display": ...} -> a string
        self.assertEqual((a["top"][0]["artist"], a["top"][0]["artistId"], a["top"][0]["quality"], a["top"][0]["available"]), ("Pink Band", 7, "hires", True))
        t = qobuz.track_json(dict(page_track(1, 7, "X"), rights={"streamable": False, "previewable": True}))
        self.assertEqual((t["available"], t["preview"]), (True, True))

    def test_track_radio_posts_the_seed_and_keeps_only_streamable_unique_tracks(self):
        suggest = {"algorithm": "reco", "tracks": {"items": [
            raw_track(11), raw_track(12), raw_track(13, streamable=False, previewable=False),        # not available
            raw_track(14, streamable=False, previewable=True),                                         # a 30 s extract
            raw_track(15, title="Song 11", artist="Band 11"),                                          # the same song as #11
            raw_track(16, title="Song 11 (2020 Remaster)", artist="Band 11"),                          # a remaster of it
            raw_track(99), raw_track(17), raw_track(18), raw_track(19)]}}                                # 99: the seed itself
        seed = raw_track(99, album={"id": "al99", "title": "Seed album", "image": {"large": COVER}, "genre": {"id": 112}, "label": {"id": 31}})
        cat, fake, _ = self.catalog({"track/get": seed, "dynamic/suggest": suggest})
        r = cat.track_radio(99)
        self.assertEqual([t["id"] for t in r["items"]], [11, 12, 17, 18, 19])
        method, body, verb = [b for b in fake.bodies if b[0] == "dynamic/suggest"][0]
        self.assertEqual(verb, "POST")
        self.assertEqual(body, {"limit": 30, "listened_tracks_ids": [99], "track_to_analyse": [{"track_id": 99, "artist_id": 599, "genre_id": 112, "label_id": 31}]})
        n = len(fake.calls)
        self.assertEqual(cat.track_radio("99"), r)                                  # kept a few minutes
        self.assertEqual(len(fake.calls), n)
        self.assertEqual([t["id"] for t in cat.track_radio(99, skip_ids={"11"}, skip_titles=set())["items"]], [12, 17, 18, 19])
        self.assertEqual(cat.track(11)["title"], "Song 11")                          # the radio's tracks need no track/get each
        self.assertEqual(len([b for b in fake.bodies if b[0] == "track/get"]), 1)

    def test_suggest_is_asked_once_a_minute_then_the_similar_artists_stand_in(self):
        answers = {"track/get": raw_track(99), "dynamic/suggest": {"tracks": {"items": [raw_track(i) for i in range(11, 21)]}},
                   "artist/getSimilarArtists": {"artists": {"items": [{"id": 8, "name": "Close Band"}]}},
                   "artist/page": lambda url, body: page(int(url.split("artist_id=")[1].split("&")[0]), "Band", [80, 81, 82])}
        cat, fake, clk = self.catalog(answers)
        self.assertEqual(len(cat.track_radio(99)["items"]), 10)
        n = len([b for b in fake.bodies if b[0] == "dynamic/suggest"])
        second = cat.track_radio(98)                                                 # a second seed within the minute: not asked again (Qobuz would answer the first seed's list)
        self.assertEqual(len([b for b in fake.bodies if b[0] == "dynamic/suggest"]), n)
        self.assertEqual({t["id"] for t in second["items"]}, {80, 81, 82})          # from artist/page instead
        clk.t += 61
        cat.track_radio(97)
        self.assertEqual(len([b for b in fake.bodies if b[0] == "dynamic/suggest"]), n + 1)

    def test_suggest_refused_falls_back_to_artist_radio(self):
        answers = {"track/get": raw_track(99), "dynamic/suggest": 400,
                   "artist/getSimilarArtists": {"artists": {"items": [{"id": 8, "name": "Close Band"}]}},
                   "artist/page": lambda url, body: (lambda i: page(i, "Band", [i * 10 + k for k in range(4)]))(int(url.split("artist_id=")[1].split("&")[0]))}
        cat, _, _ = self.catalog(answers)
        ids = [t["id"] for t in cat.track_radio(99)["items"]]
        self.assertTrue(ids)
        self.assertTrue(set(ids) <= {5990, 5991, 5992, 5993, 80, 81, 82, 83})
        with self.assertRaises(ValueError):
            cat.track_radio("x")

    def test_artist_radio_starts_with_the_artist_then_alternates_with_similar_artists(self):
        tops = {7: [70, 71, 72, 73, 74, 75], 8: [80, 81, 82], 9: [90, 91], 10: [100]}
        answers = {"artist/getSimilarArtists": {"artists": {"items": [{"id": 8, "name": "B8"}, {"id": 9, "name": "B9"}, {"id": 10, "name": "B10"}, {"id": 7, "name": "Himself"}]}},
                   "artist/page": lambda url, body: (lambda i: page(i, "Lead" if i == 7 else "B%d" % i, tops[i]))(int(url.split("artist_id=")[1].split("&")[0]))}
        cat, _, _ = self.catalog(answers)
        r = cat.artist_radio(7, rng=random.Random(3))
        self.assertEqual(r["artist"], "Lead")
        self.assertEqual(r["similar"], ["B8", "B9", "B10"])                            # himself is not his own neighbour
        ids = [t["id"] for t in r["items"]]
        self.assertTrue(70 <= ids[0] <= 75)                                           # his own track first
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len([i for i in ids if 70 <= i <= 75]), 5)                   # RADIO_OWN
        self.assertEqual(len([i for i in ids if i >= 80]), 5)                         # 2 + 2 + 1 of the three neighbours
        self.assertEqual(cat.artist_radio(7, own=2, rng=random.Random(3))["items"].__len__(), 2 + 5)

    def test_artist_radio_without_qobuz_neighbours_uses_our_graph_by_search(self):
        answers = {"artist/getSimilarArtists": {"artists": {"items": []}},
                   "catalog/search": lambda url, body: {"artists": {"items": [{"id": 8, "name": "The Close Band"}, {"id": 9, "name": "Close Band Tribute"}]}} if "close" in url.lower() else {"artists": {"items": []}},
                   "artist/page": lambda url, body: (lambda i: page(i, "Lead" if i == 7 else "Close", [i * 10, i * 10 + 1]))(int(url.split("artist_id=")[1].split("&")[0]))}
        cat, fake, _ = self.catalog(answers)
        asked = []
        r = cat.artist_radio(7, extra=lambda name: asked.append(name) or ["close band", "unknown one"], same=lambda a, b: a.casefold().replace("the ", "") == b.casefold(),
                             rng=random.Random(1))
        self.assertEqual(asked, ["Lead"])
        self.assertEqual(r["similar"], [])                                            # nothing learnt back from our own graph
        self.assertTrue({80, 81} & {t["id"] for t in r["items"]})
        self.assertFalse({90, 91} & {t["id"] for t in r["items"]})                    # only the exact match was kept
        self.assertEqual([b[0] for b in fake.bodies].count("catalog/search"), 2)

    def test_radio_calls_are_read_only_and_never_ask_for_a_stream(self):
        answers = {"track/get": raw_track(99), "dynamic/suggest": {"tracks": {"items": [raw_track(11)]}},
                   "artist/getSimilarArtists": {"artists": {"items": []}}, "artist/page": page(599, "Band 99", [1, 2, 3, 4, 5])}
        cat, fake, _ = self.catalog(answers)
        cat.track_radio(99)
        cat.artist_radio(599)
        self.assertFalse([m for m, _, _ in fake.bodies if "getFileUrl" in m or "favorite" in m or "create" in m])
        self.assertTrue(all("request_sig" not in u for u, _ in fake.calls))


if __name__ == "__main__":
    unittest.main()
