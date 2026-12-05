"""Remote access, milestone 7: the download endpoint (SHA-256, Range resume, 202 until a conversion is ready), the size
endpoint, prepare's estimate and /r/v1/smart.
Run: python3 -I server/tests/test_downloads.py   (FFMPEG_FOR_TESTS=<ffmpeg> for the conversion tests)"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as T       # noqa: E402  (sets up the temporary data and music folders, imports the server)

S = T.S
FFMPEG = T.FFMPEG


FULL_CAPS = {"libopus": True, "libmp3lame": True, "aac": True, "soxr": False, "dst": True, "dsd": True, "flac": True}


class DownloadBase(T.ApiBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media = os.path.join(T.TMP, "media-m7")
        os.makedirs(cls.media, exist_ok=True)
        if FFMPEG:
            surround = os.path.join(cls.media, "surround.flac")
            subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=48000:duration=2", "-af",
                            "pan=5.1|c0=c0|c1=0.5*c0|c2=0.7*c0|c3=0.1*c0|c4=0.3*c0|c5=0.3*c0", "-sample_fmt", "s16", surround], check=True)
            dsf = os.path.join(cls.media, "dsd.dsf")
            T.make_dsf(dsf, 0.3, 0.4)
            folder = os.path.join(cls.music, "Alpha", "Album One (2020)")
            shutil.copy(surround, os.path.join(folder, "04 Four.flac"))
            shutil.copy(dsf, os.path.join(folder, "03 Three.dsf"))
            artists, albums, problems = {}, {}, []
            S.LIB._scan_artist("", "Alpha", os.path.join(cls.music, "Alpha"), artists, albums, problems)
            S.LIB.albums[cls.one] = albums[cls.one]
            S.LIB._tracks = None

    def setUp(self):
        super().setUp()
        saved_memo = dict(S.RemoteCaps.memo)
        def restore_memo():
            S.RemoteCaps.memo.clear()
            S.RemoteCaps.memo.update(saved_memo)
        self.addCleanup(restore_memo)
        S.DR.ffmpeg = FFMPEG
        S.FAVORITES.items = []
        self.remote.server.cache.cap = 1 << 30

    def fetch(self, path, headers=None):
        r, body = self.get(path, headers)
        return r, body

    def wait_download(self, path, headers=None, limit=60):
        end = time.time() + limit
        while time.time() < end:
            r, body = self.get(path, headers)
            if r.status != 202:
                return r, body
            self.assertTrue(r.getheader("Retry-After"))
            self.assertIn(json.loads(body)["state"], ("running", "waiting", "busy", "hashing"))
            time.sleep(0.2)
        self.fail("the download never became ready")


class OriginalDownloadTests(DownloadBase):
    def test_original_has_sha_and_resumes(self):
        path = "/r/v1/download/%s/f:1?q=orig" % self.one
        r, body = self.fetch(path)
        self.assertEqual(r.status, 200)
        sha = hashlib.sha256(body).hexdigest()
        self.assertEqual(r.getheader("X-OUM-SHA256"), sha)
        self.assertEqual(r.getheader("ETag"), '"%s"' % sha)
        self.assertEqual(r.getheader("Accept-Ranges"), "bytes")
        self.assertEqual(r.getheader("Content-Type"), "audio/flac")
        self.assertEqual(int(r.getheader("Content-Length")), len(body))
        src, dlv = json.loads(r.getheader("X-OUM-Source")), json.loads(r.getheader("X-OUM-Delivered"))
        self.assertEqual((src["fmt"], src["ch"], src["rate"], src["bits"]), ("flac", 2, 44100, 16))
        self.assertEqual((dlv["codec"], dlv["rate"], dlv["ch"]), ("flac", 44100, 2))
        with open(os.path.join(self.music, "Alpha", "Album One (2020)", "01 One.flac"), "rb") as f:
            self.assertEqual(f.read(), body)
        # resume from the middle
        half = len(body) // 2
        r2, tail = self.fetch(path, {"Range": "bytes=%d-" % half, "If-Range": '"%s"' % sha})
        self.assertEqual(r2.status, 206)
        self.assertEqual(r2.getheader("Content-Range"), "bytes %d-%d/%d" % (half, len(body) - 1, len(body)))
        self.assertEqual(body[:half] + tail, body)
        self.assertEqual(r2.getheader("X-OUM-SHA256"), sha)
        # a changed file: the whole of it again, never a splice
        r3, whole = self.fetch(path, {"Range": "bytes=%d-" % half, "If-Range": '"deadbeef"'})
        self.assertEqual((r3.status, whole), (200, body))
        # past the end
        r4, _ = self.fetch(path, {"Range": "bytes=%d-" % len(body)})
        self.assertEqual(r4.status, 416)

    def test_cd_of_a_cd_flac_is_the_original(self):
        r, body = self.fetch("/r/v1/download/%s/f:1" % self.one)           # no q: cd, the default of a download
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(r.getheader("X-OUM-Delivered"))["codec"], "flac")
        self.assertEqual(r.getheader("X-OUM-SHA256"), hashlib.sha256(body).hexdigest())

    def test_lossy_passes_through(self):
        r, body = self.fetch("/r/v1/download/%s/f:2?q=bandwidth" % self.one)
        self.assertEqual(r.status, 200)
        self.assertEqual(json.loads(r.getheader("X-OUM-Delivered"))["codec"], "mp3")
        self.assertEqual(len(body), 3 + 256 * 40)

    def test_bad_requests(self):
        for path, status in (("/r/v1/download/%s/f:1?q=bogus" % self.one, 400),
                             ("/r/v1/download/%s/f:99?q=cd" % self.one, 404),
                             ("/r/v1/download/%s/f:1?q=cd" % ("0" * 12), 404),
                             ("/r/v1/download/%s/x:1" % self.one, 404),
                             ("/r/v1/download/../../etc/passwd", 404)):
            r, _ = self.fetch(path)
            self.assertEqual(r.status, status, path)

    def test_no_ffmpeg_gives_a_clean_error_for_a_conversion(self):
        S.DR.ffmpeg = None
        r, body = self.fetch("/r/v1/download/%s/f:4?q=cd" % self.one)
        self.assertEqual((r.status, json.loads(body)), (503, {"error": "no_ffmpeg"}))


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class ConvertedDownloadTests(DownloadBase):
    def test_conversion_answers_202_then_the_whole_file(self):
        path = "/r/v1/download/%s/f:4?q=cd" % self.one
        r, body = self.wait_download(path)
        self.assertEqual(r.status, 200, body[:100])
        self.assertEqual(r.getheader("Content-Type"), "audio/flac")
        sha = hashlib.sha256(body).hexdigest()
        self.assertEqual((r.getheader("X-OUM-SHA256"), r.getheader("ETag")), (sha, '"%s"' % sha))
        self.assertEqual(int(r.getheader("Content-Length")), len(body))      # whole file, a known size (no chunking)
        dlv = json.loads(r.getheader("X-OUM-Delivered"))
        self.assertEqual((dlv["codec"], dlv["rate"], dlv["ch"], dlv["bits"], dlv["cached"]), ("flac", 48000, 2, 16, True))
        self.assertIn("downmix", dlv["steps"])
        self.assertEqual(json.loads(r.getheader("X-OUM-Source"))["ch"], 6)
        out = os.path.join(self.tmp, "dl.flac")
        open(out, "wb").write(body)
        probe = subprocess.run([FFMPEG, "-nostdin", "-i", out, "-f", "null", "-"], capture_output=True, text=True)
        self.assertEqual(probe.returncode, 0)
        # the same again is served from the cache, and resumes
        half = len(body) // 3
        r2, tail = self.get(path, {"Range": "bytes=%d-" % half})
        self.assertEqual((r2.status, body[:half] + tail), (206, body))
        self.assertEqual(r2.getheader("X-OUM-SHA256"), sha)

    def test_dsd_downloads_as_flac(self):
        r, body = self.wait_download("/r/v1/download/%s/f:3?q=orig" % self.one)
        self.assertEqual(r.status, 200)
        dlv = json.loads(r.getheader("X-OUM-Delivered"))
        self.assertEqual((dlv["codec"], dlv["rate"], dlv["bits"]), ("flac", 88200, 24))
        self.assertEqual(json.loads(r.getheader("X-OUM-Source"))["fmt"], "dsf")

    def test_opus_level(self):
        if not S.RemoteCaps.get(FFMPEG).get("libopus"):
            self.skipTest("no libopus")
        r, body = self.wait_download("/r/v1/download/%s/f:4?q=bandwidth" % self.one)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Type"), "audio/ogg")
        self.assertEqual(json.loads(r.getheader("X-OUM-Delivered"))["br"], 96000)
        self.assertEqual(r.getheader("X-OUM-SHA256"), hashlib.sha256(body).hexdigest())

    def test_202_carries_the_signal_path_and_a_retry_hint(self):
        # a conversion that has not finished: a slow ffmpeg stands in
        slow = [sys.executable, "-c", "import sys,time\ntime.sleep(60)"]
        saved = S.remote_convert_args
        S.remote_convert_args = lambda plan, start=0.0, ffmpeg=None, out=None, **kw: slow
        try:
            r, body = self.get("/r/v1/download/%s/f:4?q=cd" % self.one)
            self.assertEqual(r.status, 202)
            self.assertEqual(r.getheader("Retry-After"), "2")
            self.assertEqual(json.loads(body)["state"], "running")
            self.assertEqual(json.loads(r.getheader("X-OUM-Delivered"))["rate"], 48000)
            self.assertIn(json.loads(self.get("/r/v1/download/%s/f:4?q=cd" % self.one)[1])["state"], ("running", "busy"))
        finally:
            S.remote_convert_args = saved
            for j in list(self.remote.server.cache.jobs.values()):
                if j.proc:
                    j.proc.kill()
            time.sleep(0.3)

    def test_prepare_gives_source_and_estimate(self):
        c = self.c
        body = json.dumps({"items": [{"album": self.one, "key": "f:4", "q": "cd"}, {"album": self.one, "key": "f:1", "q": "cd"}]})
        c.request("POST", "/r/v1/prepare", body=body, headers={"Content-Type": "application/json"})
        r = c.getresponse()
        items = json.loads(r.read())["items"]
        self.assertEqual(r.status, 200)
        conv, orig = items
        self.assertEqual(conv["source"]["ch"], 6)
        self.assertGreater(conv["estimate"], 100_000)           # 2 s of 16-bit 48 kHz stereo FLAC at ~60 %: well over 100 kB
        self.assertLess(conv["estimate"], 1_000_000)
        self.assertEqual(orig["estimate"], orig["size"])
        self.assertEqual(orig["estimate"], os.path.getsize(os.path.join(self.music, "Alpha", "Album One (2020)", "01 One.flac")))


class SizeTests(DownloadBase):
    def test_sizes_are_real_for_originals_and_estimated_otherwise(self):
        S.DR.ffmpeg = None            # without ffmpeg only what is passed through counts
        d = self.jget("/r/v1/size/%s?q=orig" % self.one)
        keys = [t["key"] for t in d["tracks"]]
        self.assertIn("f:1", keys)
        self.assertIn("f:2", keys)
        self.assertNotIn("f:4", keys)                  # a 6-channel file needs a conversion
        sizes = {t["key"]: t["bytes"] for t in d["tracks"]}
        self.assertEqual(sizes["f:1"], os.path.getsize(os.path.join(self.music, "Alpha", "Album One (2020)", "01 One.flac")))
        self.assertEqual(d["bytes"], sum(sizes.values()))
        self.assertEqual((d["album"], d["level"]), (self.one, "orig"))

    def test_disc_image_tracks_are_listed_with_estimates(self):
        disc = self.ids["Disc Album"]
        S.DR.ffmpeg = None
        self.assertEqual(self.jget("/r/v1/size/%s?q=cd" % disc)["tracks"], [])        # a disc image always needs a conversion
        S.DR.ffmpeg = FFMPEG or "fake-ffmpeg"
        S.RemoteCaps.memo[S.DR.ffmpeg] = FULL_CAPS
        try:
            d = self.jget("/r/v1/size/%s?q=cd" % disc)
        finally:
            if not FFMPEG:
                S.RemoteCaps.memo.pop("fake-ffmpeg", None)
        self.assertEqual([t["key"] for t in d["tracks"]], ["d0:1", "d0:2"])
        self.assertTrue(all(t["bytes"] > 1_000_000 for t in d["tracks"]))
        self.assertGreater(d["tracks"][0]["bytes"], d["tracks"][1]["bytes"])      # 120 s against 90 s

    def test_size_bad_requests(self):
        for path, status in (("/r/v1/size/%s?q=nope" % self.one, 400), ("/r/v1/size/%s" % ("1" * 12), 404)):
            self.assertEqual(self.get(path)[0].status, status)


class SmartTests(DownloadBase):
    def setUp(self):
        super().setUp()
        S.DR.ffmpeg = None
        S.RemoteCaps.memo["fake-ffmpeg"] = FULL_CAPS
        S.DR.ffmpeg = "fake-ffmpeg"
        self.one_bytes = self.size(self.one)
        self.plain, self.disc = self.ids["Plain"], self.ids["Disc Album"]
        for a in S.LIB.albums.values():          # nothing is new, unless a test says so
            a["added"] = 1_000_000
        S.REMOTE_SIZE_MEMO.clear()

    def tearDown(self):
        S.RemoteCaps.memo.pop("fake-ffmpeg", None)
        S.FAVORITES.items = []
        super().tearDown()

    def size(self, album, q="cd"):
        return self.jget("/r/v1/size/%s?q=%s" % (album, q))["bytes"]

    def smart(self, budget, q="cd", extra=""):
        return self.jget("/r/v1/smart?budget=%d&q=%s%s" % (budget, q, extra))

    def test_listen_later_comes_after_recent_and_before_discoveries(self):
        S.FAVORITES.items, S.HISTORY.items = [], [{"album": self.one, "at": int(time.time()) - 50}]
        S.LATER.items = [{"album": self.disc, "at": 2}, {"album": self.plain, "at": 1}]
        try:
            got = [(a["album"], a["reason"]) for a in self.smart(10 ** 10, extra="&sources=favorite,recent,later")["albums"]]
            self.assertEqual(got, [(self.one, "recent"), (self.disc, "later"), (self.plain, "later")])
        finally:
            S.LATER.items = []

    def test_order_favourites_then_recent_and_budget_respected(self):
        S.FAVORITES.items = [self.plain]
        now = int(time.time())
        S.HISTORY.items = [{"album": self.one, "at": now - 100}, {"album": self.disc, "at": now - 50}]
        big = 10 ** 10
        d = self.smart(big)
        self.assertEqual([(a["album"], a["reason"]) for a in d["albums"]],
                         [(self.plain, "favorite"), (self.disc, "recent"), (self.one, "recent")])
        self.assertEqual(d["bytes"], sum(a["bytes"] for a in d["albums"]))
        self.assertTrue(all(sum(t["bytes"] for t in a["tracks"]) == a["bytes"] for a in d["albums"]))
        # a budget that holds the favourite and one more only
        budget = self.size(self.plain) + self.size(self.disc) + 10
        d = self.smart(budget)
        self.assertLessEqual(d["bytes"], budget)
        self.assertEqual([a["album"] for a in d["albums"]], [self.plain, self.disc])
        # an album that does not fit is skipped, a smaller one after it still goes in
        small = self.size(self.plain) + self.size(self.one) + 10
        if self.size(self.disc) > small:
            self.assertEqual([a["album"] for a in self.smart(small)["albums"]], [self.plain, self.one])
        self.assertEqual(self.smart(0)["albums"], [])

    def test_old_plays_are_not_recent(self):
        S.HISTORY.items = [{"album": self.one, "at": int(time.time()) - 31 * 86400}]
        self.assertEqual(self.smart(10 ** 10, extra="&sources=recent")["albums"], [])

    def test_discoveries_new_and_never_played_capped_at_a_fifth(self):
        now = int(time.time())
        S.LIB.albums[self.one]["added"] = now - 86400
        S.LIB.albums[self.plain]["added"] = now - 2 * 86400
        S.LIB.albums[self.disc]["added"] = now - 3 * 86400
        S.HISTORY.items = []
        sizes = {a: self.size(a) for a in (self.one, self.plain, self.disc)}
        total = sum(sizes.values())
        d = self.smart(total * 10)
        self.assertEqual([a["reason"] for a in d["albums"]], ["discovery-new"] * 3)
        self.assertEqual([a["album"] for a in d["albums"]], [self.one, self.plain, self.disc])           # newest first
        # a budget where a fifth holds only the smallest one
        smallest = min(sizes, key=sizes.get)
        budget = int(sizes[smallest] * 5) + 100
        d = self.smart(budget)
        self.assertLessEqual(d["bytes"], budget * 0.2 + 1)
        self.assertEqual([a["album"] for a in d["albums"]][:1], [smallest] if sizes[smallest] <= budget * 0.2 else [])
        # played albums are not discoveries; old ones are not new
        S.HISTORY.items = [{"album": self.one, "at": now - 40 * 86400}]
        self.assertNotIn(self.one, [a["album"] for a in self.smart(total * 10)["albums"]])
        S.LIB.albums[self.plain]["added"] = now - 70 * 86400
        self.assertNotIn(self.plain, [a["album"] for a in self.smart(total * 10)["albums"]])

    def test_similar_artists_of_a_favourite(self):
        S.FAVORITES.items = [self.one]
        S.SimGraph.edges, S.SimGraph.done = {}, set()
        S.SimGraph.learn("Alpha", ["Gamma"], 2.0)
        try:
            d = self.smart(10 ** 10)
            self.assertEqual([(a["album"], a["reason"]) for a in d["albums"]],
                             [(self.one, "favorite"), (self.plain, "discovery-similar")])
        finally:
            S.SimGraph.edges, S.SimGraph.done = {}, set()

    def test_sources_and_skip(self):
        S.FAVORITES.items = [self.plain]
        S.HISTORY.items = [{"album": self.one, "at": int(time.time())}]
        self.assertEqual([a["album"] for a in self.smart(10 ** 10, extra="&sources=recent")["albums"]], [self.one])
        self.assertEqual([a["album"] for a in self.smart(10 ** 10, extra="&sources=favorite,recent&skip=%s" % self.plain)["albums"]], [self.one])

    def test_answers_fast_from_estimates_while_the_library_scans(self):
        S.FAVORITES.items = [self.plain, self.disc, self.one]
        S.LIB.scanning = True
        reads = []
        saved = (S.remote_album_sizes, S.audio_info, S.sacd_toc, S.RemoteProbe.get)
        S.remote_album_sizes = lambda *a, **k: reads.append("sizes") or saved[0](*a, **k)
        S.audio_info = lambda *a, **k: reads.append("tags") or saved[1](*a, **k)
        S.sacd_toc = lambda *a, **k: reads.append("toc") or saved[2](*a, **k)
        S.RemoteProbe.get = classmethod(lambda cls, *a, **k: reads.append("probe") or {})
        try:
            t0 = time.time()
            d = self.smart(10 ** 10)
            took = time.time() - t0
        finally:
            S.LIB.scanning = False
            S.remote_album_sizes, S.audio_info, S.sacd_toc = saved[:3]
            S.RemoteProbe.get = saved[3]
        self.assertLess(took, 3)
        self.assertEqual(reads, [])                          # no stat-heavy sizing, no tag, disc or probe read
        self.assertGreater(d["estimated"], 0)
        self.assertIn(self.plain, [a["album"] for a in d["albums"]])
        self.assertNotIn(self.disc, [a["album"] for a in d["albums"]])       # a disc image has no duration in memory: left out
        est = next(a["bytes"] for a in d["albums"] if a["album"] == self.plain)
        self.assertGreater(est, 0)                           # duration x bytes per second (the fixture's files are tiny stubs)

    def test_time_budget_spent_switches_to_estimates_and_exact_sizes_are_remembered(self):
        S.FAVORITES.items = [self.plain, self.one]
        full = S.remote_smart(10 ** 10, "cd", ffmpeg="fake-ffmpeg", cache=None, seconds=60)
        self.assertEqual(full["estimated"], 0)
        self.assertEqual(len(S.REMOTE_SIZE_MEMO), len(full["albums"]))
        calls = []
        saved = S.remote_album_sizes
        S.remote_album_sizes = lambda *a, **k: calls.append(1) or saved(*a, **k)
        try:
            again = S.remote_smart(10 ** 10, "cd", ffmpeg="fake-ffmpeg", cache=None, seconds=0)
        finally:
            S.remote_album_sizes = saved
        self.assertEqual((calls, again["estimated"]), ([], 0))               # the memo answers
        S.REMOTE_SIZE_MEMO.clear()
        spent = S.remote_smart(10 ** 10, "cd", ffmpeg="fake-ffmpeg", cache=None, seconds=0)
        self.assertEqual(spent["estimated"], 2)

    def test_bad_requests(self):
        for q in ("", "?budget=abc&q=cd", "?budget=-5&q=cd", "?budget=100&q=nope", "?budget=100&sources=x", "?budget=100&skip=zz"):
            r, _ = self.get("/r/v1/smart" + q)
            self.assertEqual(r.status, 400, q)

    def test_level_changes_the_sizes(self):
        S.FAVORITES.items = [self.disc]
        cd = self.smart(10 ** 10, "cd")["albums"][0]["bytes"]
        low = self.smart(10 ** 10, "bandwidth")["albums"][0]["bytes"]
        self.assertGreater(cd, low * 4)
        self.assertAlmostEqual(low, 210 * 96000 / 8, delta=2000)             # the two tracks last 210 s

    def test_floor_stops_sizing_when_the_room_is_gone(self):
        S.FAVORITES.items = [self.plain]
        S.HISTORY.items = [{"album": a, "at": int(time.time())} for a in (self.one, self.disc)]
        budget = self.size(self.plain) + 10                      # the favourite takes it all: nothing else is worth sizing
        calls, real = [], S.remote_album_sizes
        S.remote_album_sizes = lambda album, *a, **k: calls.append(album["id"]) or real(album, *a, **k)
        try:
            d = self.smart(budget)
        finally:
            S.remote_album_sizes = real
        self.assertEqual([a["album"] for a in d["albums"]], [self.plain])
        self.assertEqual(calls, [self.plain])

    def test_discovery_candidates_are_capped(self):
        now = int(time.time())
        for i, a in enumerate((self.one, self.plain, self.disc)):
            S.LIB.albums[a]["added"] = now - 86400 * (i + 1)
        S.HISTORY.items = []
        cap, S.REMOTE_SMART_CANDIDATES = S.REMOTE_SMART_CANDIDATES, 2
        calls, real = [], S.remote_album_sizes
        S.remote_album_sizes = lambda album, *a, **k: calls.append(album["id"]) or real(album, *a, **k)
        try:
            d = self.smart(10 ** 10)
        finally:
            S.remote_album_sizes, S.REMOTE_SMART_CANDIDATES = real, cap
        self.assertEqual(len(calls), 2)
        self.assertEqual([a["album"] for a in d["albums"]], [self.one, self.plain])             # the newest two


class Sha256FlightTests(DownloadBase):
    def setUp(self):
        super().setUp()
        S.REMOTE_SHA_MEMO.clear()
        S.REMOTE_SHA_BUSY.clear()
        self.inline, S.REMOTE_SHA_INLINE = S.REMOTE_SHA_INLINE, 0
        self.compute, self.gate, self.calls = S.remote_sha256_compute, __import__("threading").Event(), []

        def slow(k):
            self.calls.append(k)
            self.gate.wait(10)
            return self.compute(k)
        S.remote_sha256_compute = slow

    def tearDown(self):
        self.gate.set()
        S.remote_sha256_compute, S.REMOTE_SHA_INLINE = self.compute, self.inline
        S.REMOTE_SHA_MEMO.clear()
        super().tearDown()

    def test_one_hash_in_the_background_and_202_meanwhile(self):
        path = "/r/v1/download/%s/f:1?q=orig" % self.one
        for _ in range(3):
            r, body = self.get(path)
            self.assertEqual((r.status, json.loads(body)["state"], r.getheader("Retry-After")), (202, "hashing", "2"))
        self.assertEqual(len(self.calls), 1)                      # single flight
        self.gate.set()
        r, body = self.wait_download(path)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("X-OUM-SHA256"), hashlib.sha256(body).hexdigest())
        self.assertEqual(len(self.calls), 1)


    def test_a_cache_file_touched_at_every_use_is_hashed_once(self):
        # the transcode cache moves a finished file's date at each use (its LRU): the memo must not depend on it
        import os, tempfile, time
        fd, path = tempfile.mkstemp()
        os.write(fd, b"x" * 1000)
        os.close(fd)
        try:
            self.assertIsNone(S.remote_sha256(path, wait=False, written_once=True))
            self.gate.set()
            for _ in range(100):
                time.sleep(0.05)
                os.utime(path, (time.time() + 5, time.time() + 5))
                sha = S.remote_sha256(path, wait=False, written_once=True)
                if sha:
                    break
            self.assertEqual(sha, hashlib.sha256(b"x" * 1000).hexdigest())
            self.assertEqual(len(self.calls), 1)
        finally:
            os.unlink(path)

class DownloadSlotTests(DownloadBase):
    """A download poll costs no prefetch token while its job runs, and a download never makes the player's prefetch busy."""
    def setUp(self):
        super().setUp()
        S.RemoteCaps.memo["fake-ffmpeg"] = FULL_CAPS
        S.DR.ffmpeg = "fake-ffmpeg"
        self.srv = self.remote.server
        self.srv.cache.launch = lambda job, streams, done, caps: None           # no real conversion: the job just stays running

    def tearDown(self):
        S.RemoteCaps.memo.pop("fake-ffmpeg", None)
        for j in list(self.srv.cache.jobs.values()):
            if j.slot:
                self.srv.streams.release(j.slot)
        super().tearDown()

    def post(self, path, obj):
        self.c.request("POST", path, body=json.dumps(obj), headers={"Content-Type": "application/json"})
        r = self.c.getresponse()
        return r.status, json.loads(r.read())

    def test_polls_of_a_running_job_are_free(self):
        path = "/r/v1/download/%s/f:4?q=cd" % self.one
        r, _ = self.get(path)
        self.assertEqual(r.status, 202)
        dev = self.paired["deviceId"]
        while self.srv.prepare_limiter.take(dev):
            pass
        for _ in range(5):
            r, body = self.get(path)
            self.assertEqual((r.status, json.loads(body)["state"]), (202, "running"))
        # a track that is not running needs a token: refused
        r, body = self.get("/r/v1/download/%s/f:3?q=cd" % self.one)
        self.assertEqual(r.status, 429)

    def test_a_download_does_not_block_the_prefetch(self):
        r, _ = self.get("/r/v1/download/%s/f:4?q=cd" % self.one)
        self.assertEqual(r.status, 202)
        st, out = self.post("/r/v1/prepare", {"items": [{"album": self.one, "key": "f:3", "q": "cd"}]})
        self.assertEqual(st, 200)
        self.assertEqual(out["items"][0]["state"], "running", out)
        # one download at a time per device
        r, body = self.get("/r/v1/download/%s/f:3?q=bandwidth" % self.one)
        self.assertEqual((r.status, json.loads(body)["state"]), (202, "busy"))


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(T.TMP, ignore_errors=True)
