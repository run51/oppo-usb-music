"""Remote access, milestone 6: playback levels (Roon ARC's), transcodes and their cache, prepare, SACD disc images.
Run: python3 -I server/tests/test_levels.py     (FFMPEG_FOR_TESTS=/path/to/ffmpeg when there is none on the PATH)
The conversions need ffmpeg (and libopus for the Opus levels); those tests are skipped without them."""
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_remote as R            # noqa: E402  (sets the environment, imports the server)
import sacd_fixture as FX          # noqa: E402

S = R.S
FFMPEG = R.FFMPEG
CAPS = S.RemoteCaps.get(FFMPEG) if FFMPEG else {}
TMP = R.TMP


def plan(fmt="FLAC", rate=44100, bits=16, channels=2, mode=None, lossy=False, ctype=None, **kw):
    native = fmt in ("FLAC", "WAV", "MP3", "M4A", "OGG", "AAC") and channels <= 2
    p = {"path": "/music/x." + fmt.lower(), "format": fmt, "rate": rate, "bits": bits, "channels": channels,
         "mode": mode or ("orig" if native else "convert"), "ctype": ctype or "audio/flac", "lossy": lossy, "duration": 100.0}
    p.update(kw)
    return p


class DeliveryTests(unittest.TestCase):
    """What each level sends, from the plan alone."""
    def d(self, level, **kw):
        return S.remote_delivery(plan(**kw), level)

    def test_names_and_aliases(self):
        self.assertEqual([S.remote_level(x) for x in ("orig", "original", "cd", "balanced", "opus256", "bandwidth", "opus96", "hires96", "x", "")],
                         ["orig", "orig", "cd", "balanced", "balanced", "bandwidth", "bandwidth", "hires96", None, None])

    def test_original_is_the_file_when_the_phone_plays_it(self):
        for kw in (dict(rate=44100, bits=16), dict(rate=96000, bits=24), dict(rate=192000, bits=24), dict(fmt="WAV", rate=48000, bits=24)):
            self.assertEqual(self.d("orig", **kw)["kind"], "orig", kw)
        for kw in (dict(fmt="MP3", lossy=True, bits=None), dict(fmt="M4A", lossy=True, bits=None, rate=44100)):
            self.assertEqual(self.d("orig", **kw)["kind"], "orig")

    def test_original_converts_what_android_cannot_play(self):
        x = self.d("orig", fmt="APE", rate=44100, bits=16)
        self.assertEqual((x["kind"], x["rate"], x["bits"], x["channels"], x["steps"]), ("flac", 44100, 16, 2, ["flac"]))
        x = self.d("orig", fmt="WV", rate=96000, bits=24)
        self.assertEqual((x["kind"], x["rate"], x["bits"]), ("flac", 96000, 24))
        x = self.d("orig", fmt="APE", rate=384000, bits=24)               # above 192 kHz: halved
        self.assertEqual((x["rate"], x["bits"]), (192000, 24))
        x = self.d("orig", fmt="APE", rate=352800, bits=32)
        self.assertEqual((x["rate"], x["bits"]), (176400, 24))
        x = self.d("orig", fmt="FLAC", rate=48000, bits=24, channels=6, mode="convert")
        self.assertEqual((x["kind"], x["rate"], x["bits"], x["channels"], x["downmix"], x["steps"]), ("flac", 48000, 24, 2, True, ["downmix", "flac"]))

    def test_original_dsd_is_24_bit_pcm(self):
        x = self.d("orig", fmt="DSF", rate=2822400, bits=1)
        self.assertEqual((x["kind"], x["rate"], x["bits"], x["steps"]), ("flac", 88200, 24, ["dsd2pcm", "flac"]))
        self.assertEqual(self.d("orig", fmt="DSF", rate=5644800, bits=1)["rate"], 176400)       # DSD128
        self.assertEqual(self.d("orig", fmt="DFF", rate=11289600, bits=1)["rate"], 176400)

    def test_cd_quality(self):
        x = self.d("cd", rate=96000, bits=24)
        self.assertEqual((x["kind"], x["rate"], x["bits"], x["steps"]), ("flac", 48000, 16, ["resample", "dither", "flac"]))
        x = self.d("cd", rate=88200, bits=24)
        self.assertEqual((x["rate"], x["bits"]), (44100, 16))                                   # the 44.1 family stays in it
        x = self.d("cd", rate=192000, bits=24)
        self.assertEqual(x["rate"], 48000)
        x = self.d("cd", rate=44100, bits=24)
        self.assertEqual(x["steps"], ["dither", "flac"])
        self.assertEqual(self.d("cd", rate=44100, bits=16)["kind"], "orig")                     # already CD: as it is
        self.assertEqual(self.d("cd", rate=48000, bits=16)["kind"], "orig")
        x = self.d("cd", fmt="DSF", rate=2822400, bits=1)
        self.assertEqual((x["rate"], x["bits"], x["steps"]), (44100, 16, ["dsd2pcm", "resample", "dither", "flac"]))
        x = self.d("cd", fmt="APE", rate=44100, bits=16)
        self.assertEqual((x["kind"], x["steps"]), ("flac", ["flac"]))                           # no dither: the depth is not reduced
        self.assertEqual(self.d("cd", fmt="MP3", lossy=True, bits=None)["kind"], "orig")        # lossy passes through
        x = self.d("cd", rate=96000, bits=None, fmt="M4A", mode="orig", lossy=False)          # ALAC of unknown depth
        self.assertEqual((x["kind"], x["bits"]), ("flac", 16))

    def test_balanced_and_bandwidth_are_opus_for_lossless_only(self):
        for level, rate in (("balanced", 320000), ("bandwidth", 96000)):
            x = self.d(level, rate=96000, bits=24)
            self.assertEqual((x["kind"], x["rate"], x["channels"], x["bitrate"], x["ctype"]), ("opus", 48000, 2, rate, "audio/ogg"))
            self.assertEqual(x["steps"], ["resample", "opus"])
            self.assertEqual(self.d(level, fmt="MP3", lossy=True, bits=None)["kind"], "orig")   # strict passthrough
            self.assertEqual(self.d(level, fmt="OGG", lossy=True, bits=None)["kind"], "orig")
        x = self.d("balanced", rate=48000, bits=16)
        self.assertEqual(x["steps"], ["opus"])
        x = self.d("bandwidth", fmt="DSF", rate=2822400, bits=1)
        self.assertEqual(x["steps"], ["dsd2pcm", "resample", "opus"])
        x = self.d("balanced", rate=48000, bits=24, channels=6, mode="convert")
        self.assertEqual((x["downmix"], x["steps"]), (True, ["downmix", "opus"]))

    def test_hires96(self):
        self.assertEqual(self.d("hires96", rate=96000, bits=24)["kind"], "orig")
        x = self.d("hires96", rate=192000, bits=24)
        self.assertEqual((x["kind"], x["rate"], x["bits"], x["steps"]), ("flac", 96000, 24, ["resample", "flac"]))
        self.assertEqual(self.d("hires96", rate=176400, bits=24)["rate"], 88200)
        self.assertEqual(self.d("hires96", rate=352800, bits=24, fmt="WV")["rate"], 88200)
        x = self.d("hires96", fmt="DSF", rate=2822400, bits=1)
        self.assertEqual((x["rate"], x["bits"]), (88200, 24))

    def test_sacd(self):
        p = plan(fmt="SACD", rate=2822400, bits=1, channels=2, mode="sacd", dst=True, area="2ch")
        x = S.remote_delivery(p, "orig")
        self.assertEqual((x["kind"], x["rate"], x["bits"], x["steps"]), ("flac", 88200, 24, ["dst", "dsd2pcm", "flac"]))
        x = S.remote_delivery(dict(p, channels=6, area="mch"), "balanced")
        self.assertEqual((x["kind"], x["downmix"], x["steps"]), ("opus", True, ["dst", "dsd2pcm", "downmix", "resample", "opus"]))
        x = S.remote_delivery(dict(p, dst=False), "cd")
        self.assertEqual((x["rate"], x["bits"], x["steps"]), (44100, 16, ["dsd2pcm", "resample", "dither", "flac"]))
        self.assertEqual(S.remote_delivery(p, "orig")["kind"], "flac")           # never passthrough

    def test_available_levels_follow_the_capabilities(self):
        self.assertEqual(S.remote_levels_available({"libopus": True}), ["orig", "cd", "balanced", "bandwidth", "hires96"])
        self.assertEqual(S.remote_levels_available({"libopus": False}), ["orig", "cd", "hires96"])
        self.assertEqual(S.remote_levels_available({"libopus": True}, ffmpeg=False), ["orig"])

    def test_filter_chain(self):
        p = plan(fmt="DSF", rate=2822400, bits=1)
        spec = S.remote_delivery(p, "cd")
        chain = S.remote_filter_chain(p, spec, {"soxr": True})
        self.assertEqual(chain[:2], ["lowpass=f=30000", "lowpass=f=30000"])
        self.assertIn("aresample=44100:resampler=soxr:precision=28", chain)
        self.assertIn("volume=6dB", chain)
        self.assertEqual(chain[-2:], ["aresample=dither_method=triangular", "aformat=sample_fmts=s16"])
        self.assertLess(chain.index("alimiter=limit=0.97:level=0"), chain.index("aresample=dither_method=triangular"))
        self.assertNotIn(":resampler=soxr", ",".join(S.remote_filter_chain(p, spec, {})))        # without soxr the default one
        six = plan(rate=48000, bits=24, channels=6, mode="convert")
        self.assertTrue(S.remote_filter_chain(six, S.remote_delivery(six, "orig"))[0].startswith("pan=stereo|FL=0.5*c0+0.354*c2+0.354*c4"))
        self.assertEqual(S.remote_filter_chain(plan(fmt="APE", rate=44100, bits=16), S.remote_delivery(plan(fmt="APE"), "orig")), [])

    def test_ffmpeg_arguments(self):
        p = plan(rate=96000, bits=24)
        a = S.remote_convert_args(p, 0.0, "ff", S.remote_delivery(p, "balanced"), "/o.part")
        self.assertEqual(a[a.index("-c:a"):a.index("-c:a") + 2], ["-c:a", "libopus"])
        self.assertIn("320k", a)
        self.assertEqual(a[a.index("-page_duration") + 1], "100000")           # small Ogg pages: the first sound leaves at once
        self.assertEqual(a[-3:], ["-f", "ogg", "/o.part"])
        self.assertIn("-y", a)
        self.assertEqual(a[a.index("-threads") + 1], "1")
        a = S.remote_convert_args(p, 12.5, "ff", S.remote_delivery(p, "cd"), "/o.part")
        self.assertEqual(a[a.index("-ss") + 1], "12.500")
        self.assertEqual(a[a.index("-sample_fmt") + 1], "s16")
        self.assertNotIn("-bits_per_raw_sample", a)
        a = S.remote_convert_args(p, 0.0, "ff", S.remote_delivery(p, "hires96"), "/o.part")
        self.assertEqual((a[a.index("-sample_fmt") + 1], a[a.index("-bits_per_raw_sample") + 1]), ("s32", "24"))


class CapsTests(unittest.TestCase):
    def test_missing_ffmpeg_means_nothing(self):
        self.assertEqual(S.RemoteCaps.get(None), {})
        self.assertEqual(S.RemoteCaps.get("/no/such/ffmpeg"), {"libopus": False, "libmp3lame": False, "aac": False, "soxr": False, "dst": False, "dsd": False, "flac": False})

    @unittest.skipUnless(FFMPEG, "no ffmpeg")
    def test_a_real_ffmpeg(self):
        self.assertTrue(CAPS["flac"] and CAPS["dsd"])


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        self.cache = S.RemoteCache(os.path.join(self.dir, "cache"), cap=1000)

    def put(self, name, size, age):
        p = os.path.join(self.cache.dir, name)
        open(p, "wb").write(b"x" * size)
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def test_key_depends_on_everything_that_changes_the_sound(self):
        f = os.path.join(S.MUSIC_ROOT, "k.flac")
        open(f, "wb").write(b"a" * 10)
        p, spec = plan(path=f), S.remote_delivery(plan(path=f, rate=96000, bits=24), "cd")
        k = self.cache.key(p, spec)
        self.assertEqual(k, self.cache.key(dict(p), dict(spec)))
        self.assertEqual(len(k), 40)
        os.utime(f, (1, 1))
        self.assertNotEqual(k, self.cache.key(p, spec))                                            # mtime
        k2 = self.cache.key(p, spec)
        open(f, "wb").write(b"a" * 11)
        os.utime(f, (1, 1))
        self.assertNotEqual(k2, self.cache.key(p, spec))                                           # size
        k3 = self.cache.key(p, spec)
        self.assertNotEqual(k3, self.cache.key(p, S.remote_delivery(plan(path=f, rate=96000, bits=24), "hires96")))   # level
        self.assertNotEqual(k3, self.cache.key(dict(p, area="2ch", track=3), spec))               # area and track
        self.assertNotEqual(k3, self.cache.key(dict(p, track=2), spec))
        old = S.REMOTE_PIPELINE
        S.REMOTE_PIPELINE = old + 1
        try:
            self.assertNotEqual(k3, self.cache.key(p, spec))                                       # pipeline version
        finally:
            S.REMOTE_PIPELINE = old

    def test_least_recently_used_goes_first_and_busy_files_stay(self):
        a = self.put("a.flac", 400, 300)
        b = self.put("b.ogg", 400, 200)
        c = self.put("c.flac", 400, 100)
        part = self.put("live.part", 5000, 900)                      # a file being written: never counted as evictable
        self.cache.pin(a)                                            # a reader holds the oldest one
        self.assertEqual(self.cache.evict(), 1)
        self.assertTrue(os.path.exists(a) and not os.path.exists(b) and os.path.exists(c) and os.path.exists(part))
        self.cache.unpin(a)
        self.cache.cap = 400
        self.assertEqual(self.cache.evict(), 1)
        self.assertTrue(not os.path.exists(a) and os.path.exists(c))

    def test_a_served_file_is_young_again(self):
        a = self.put("a.flac", 400, 300)
        self.put("b.flac", 400, 200)
        spec = {"kind": "flac"}
        key = "a"
        self.assertEqual(self.cache.complete(key, spec), a)           # touches it
        self.put("c.flac", 400, 0)
        self.cache.evict()
        self.assertTrue(os.path.exists(a))
        self.assertFalse(os.path.exists(os.path.join(self.cache.dir, "b.flac")))

    def test_leftover_parts_are_swept_at_start(self):
        p = self.put("old.part", 10, 0)
        S.RemoteCache(self.cache.dir)
        self.assertFalse(os.path.exists(p))


@unittest.skipUnless(FFMPEG, "no ffmpeg")
class StreamBase(R.ApiBase):
    """An album of real, small files at several rates and depths."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media = os.path.join(TMP, "media-m6-%d" % id(cls))
        os.makedirs(cls.media, exist_ok=True)
        folder = os.path.join(cls.music, "Delta", "Levels (2021)")
        os.makedirs(folder)

        def sine(path, rate, fmt, secs=3, channels=2, extra=()):
            af = ["-af", "pan=%dc|%s" % (channels, "|".join("c%d=c0" % i for i in range(channels)))] if channels > 2 else []
            subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=%d:duration=%d" % (rate, secs), *af, *([] if channels > 2 else ["-ac", "2"]), "-sample_fmt", fmt, *extra, path], check=True)
        sine(os.path.join(folder, "01 Hires.flac"), 96000, "s32", extra=["-bits_per_raw_sample", "24"])
        sine(os.path.join(folder, "02 Cd.flac"), 44100, "s16")
        sine(os.path.join(folder, "03 Surround.flac"), 48000, "s32", channels=6, extra=["-bits_per_raw_sample", "24"])
        sine(os.path.join(folder, "04 Wide.flac"), 192000, "s32", extra=["-bits_per_raw_sample", "24"])
        with open(os.path.join(folder, "05 Song.mp3"), "wb") as f:
            f.write(b"ID3" + bytes(range(256)) * 60)
        artists, albums, problems = {}, {}, []
        S.LIB._scan_artist("", "Delta", os.path.join(cls.music, "Delta"), artists, albums, problems)
        for a in albums.values():
            a["dr"], a["composers"] = None, a["tagComposers"]
            S.LIB.albums[a["id"]] = a
            cls.delta = a["id"]
        S.LIB._tracks = None
        cls.folder = folder

    def setUp(self):
        super().setUp()
        S.DR.ffmpeg = FFMPEG

    def stream(self, key, q, t=None, headers=None, album=None):
        return self.get("/r/v1/stream/%s/%s?q=%s%s" % (album or self.delta, key, q, "&t=%s" % t if t is not None else ""), headers)

    def info(self, body, name="out.bin"):
        path = os.path.join(self.tmp, name)
        open(path, "wb").write(body)
        r = subprocess.run([FFMPEG, "-nostdin", "-hide_banner", "-i", path, "-f", "null", "-"], capture_output=True, text=True)
        m = re.search(r"Audio: (\w+)[^,]*, (\d+) Hz, (\w+)(?:, (\w+))?", r.stderr)
        secs = re.findall(r"time=(\d+):(\d+):([\d.]+)", r.stderr)[-1]
        return {"codec": m.group(1), "rate": int(m.group(2)), "layout": m.group(3), "fmt": m.group(4),
                "secs": int(secs[0]) * 3600 + int(secs[1]) * 60 + float(secs[2])}

    def wait_cached(self, n=1, secs=15):
        end = time.time() + secs
        while time.time() < end:
            done = [f for f in os.listdir(self.remote.server.cache.dir) if f.endswith((".flac", ".ogg"))]
            if len(done) >= n and not self.remote.server.cache.jobs:
                return done
            time.sleep(0.05)
        self.fail("the transcode was not filed in the cache")

    def clear_cache(self):
        c = self.remote.server.cache
        for f in os.listdir(c.dir):
            os.remove(os.path.join(c.dir, f))


class LevelStreamTests(StreamBase):
    def test_hello_lists_levels_and_capabilities(self):
        h = self.jget("/r/v1/hello")
        self.assertEqual(h["levels"], ["orig", "cd", "balanced", "bandwidth", "hires96"] if CAPS["libopus"] else ["orig", "cd", "hires96"])
        self.assertEqual(h["capabilities"], {k: bool(CAPS[k]) for k in ("libopus", "libmp3lame", "aac", "soxr", "dst", "dsd", "flac")})
        self.assertTrue(h["features"]["sacd"] and h["features"]["prepare"])

    def test_without_libopus_the_level_is_not_offered_and_refused(self):
        saved = dict(S.RemoteCaps.memo)
        S.RemoteCaps.memo[FFMPEG] = dict(CAPS, libopus=False)
        try:
            self.assertEqual(self.jget("/r/v1/hello")["levels"], ["orig", "cd", "hires96"])
            r, body = self.stream("f:1", "balanced")
            self.assertEqual((r.status, json.loads(body)), (400, {"error": "level_unavailable"}))
            self.assertEqual(self.stream("f:5", "balanced")[0].status, 200)           # a lossy file still passes through
            self.assertEqual(self.stream("f:1", "cd")[0].status, 200)
        finally:
            S.RemoteCaps.memo.clear()
            S.RemoteCaps.memo.update(saved)

    def test_original_passes_a_stereo_flac_with_range(self):
        r, body = self.stream("f:1", "orig")
        data = open(os.path.join(self.folder, "01 Hires.flac"), "rb").read()
        self.assertEqual((r.status, body), (200, data))
        self.assertEqual([r.getheader(h) for h in ("X-Delivered", "X-Delivered-Rate", "X-Delivered-Bits", "X-Delivered-Channels", "X-Downmix", "X-Level")],
                         ["orig", "96000", "24", "2", "none", "orig"])
        self.assertIsNone(r.getheader("X-Steps"))
        r, body = self.stream("f:1", "original", headers={"Range": "bytes=100-199"})        # an alias
        self.assertEqual((r.status, body), (206, data[100:200]))

    def test_cd_converts_and_the_second_request_is_the_cached_file(self):
        self.clear_cache()
        r, body = self.stream("f:1", "cd")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Transfer-Encoding"), "chunked")
        self.assertEqual(r.getheader("X-Cache"), "live")
        self.assertEqual([r.getheader(h) for h in ("X-Delivered", "X-Delivered-Rate", "X-Delivered-Bits", "X-Delivered-Channels", "X-Steps", "X-Level")],
                         ["flac", "48000", "16", "2", "resample,dither,flac", "cd"])
        self.assertEqual([r.getheader(h) for h in ("X-Source-Format", "X-Source-Rate", "X-Source-Bits")], ["FLAC", "96000", "24"])
        self.assertAlmostEqual(float(r.getheader("X-Duration")), 3.0, 1)
        i = self.info(body, "cd.flac")
        self.assertEqual((i["codec"], i["rate"], i["fmt"]), ("flac", 48000, "s16"))
        self.assertAlmostEqual(i["secs"], 3.0, 1)
        done = self.wait_cached()
        self.assertEqual(len(done), 1)
        path = os.path.join(self.remote.server.cache.dir, done[0])
        data = open(path, "rb").read()
        self.assertEqual(data[:4], b"fLaC")
        self.assertEqual(S.flac_info(io.BytesIO(data[4:]))["bits"], 16)
        self.assertEqual(S.flac_info(io.BytesIO(data[4:]))["rate"], 48000)
        self.assertEqual(S.flac_info(io.BytesIO(data[4:]))["duration"], 3.0)                # the finished file has its length
        r, body = self.stream("f:1", "cd")
        self.assertEqual((r.status, body), (200, data))
        self.assertEqual(r.getheader("Content-Length"), str(len(data)))
        self.assertEqual((r.getheader("X-Cache"), r.getheader("Accept-Ranges"), r.getheader("X-Delivered-Bits")), ("hit", "bytes", "16"))
        self.assertAlmostEqual(float(r.getheader("X-Duration")), 3.0, 1)
        r, body = self.stream("f:1", "cd", headers={"Range": "bytes=10-109"})
        self.assertEqual((r.status, body, r.getheader("Content-Range")), (206, data[10:110], "bytes 10-109/%d" % len(data)))
        r, body = self.stream("f:1", "cd", headers={"Range": "bytes=-50"})
        self.assertEqual((r.status, body), (206, data[-50:]))
        r, _ = self.stream("f:1", "cd", headers={"Range": "bytes=%d-" % (len(data) + 5)})
        self.assertEqual(r.status, 416)

    def test_a_start_at_or_after_the_end_is_refused(self):
        for q in ("cd", "orig"):
            for t in ("3", "3.000", "3.5", "99"):
                r, body = self.stream("f:1" if q == "cd" else "f:2", q, t=t)
                self.assertEqual(r.status, 416, (q, t))
                self.assertEqual(json.loads(body), {"error": "start_past_end"})
        self.assertEqual(self.remote.server.cache.jobs, {})                  # no run was started for it
        r, _ = self.stream("f:1", "cd", t="2.9")
        self.assertEqual(r.status, 200)

    def test_seek_restarts_a_run_or_copies_from_the_cached_file(self):
        self.clear_cache()
        r, body = self.stream("f:1", "cd", t="1.0")                    # nothing cached: a fresh run from 1 s
        self.assertEqual((r.status, r.getheader("X-Start")), (200, "1.000"))
        self.assertAlmostEqual(self.info(body, "s1.flac")["secs"], 2.0, 1)
        self.assertEqual(os.listdir(self.remote.server.cache.dir), [])  # a seek leaves nothing behind
        self.stream("f:1", "cd")
        self.wait_cached()
        r, body = self.stream("f:1", "cd", t="1.5")                    # cached: a stream copy of the file from there
        self.assertEqual((r.status, r.getheader("X-Start")), (200, "1.500"))
        i = self.info(body, "s2.flac")
        self.assertEqual((i["codec"], i["rate"]), ("flac", 48000))
        self.assertAlmostEqual(i["secs"], 1.5, 1)
        self.assertEqual([f for f in os.listdir(self.remote.server.cache.dir) if f.endswith(".part")], [])

    @unittest.skipUnless(CAPS.get("libopus"), "no libopus")
    def test_opus_levels_are_valid_ogg_of_the_right_size(self):
        self.clear_cache()
        sizes = {}
        for q, kbit in (("balanced", 320), ("bandwidth", 96)):
            r, body = self.stream("f:1", q)
            self.assertEqual((r.status, r.getheader("Content-Type")), (200, "audio/ogg"), q)
            self.assertEqual([r.getheader(h) for h in ("X-Delivered", "X-Delivered-Rate", "X-Delivered-Channels", "X-Delivered-Bitrate", "X-Steps")],
                             ["opus", "48000", "2", str(kbit * 1000), "resample,opus"])
            self.assertIsNone(r.getheader("X-Delivered-Bits"))
            self.assertEqual(body[:4], b"OggS")
            i = self.info(body, q + ".ogg")
            self.assertEqual((i["codec"], i["rate"], i["layout"]), ("opus", 48000, "stereo"))
            self.assertAlmostEqual(i["secs"], 3.0, 1)
            sizes[q] = len(body)
        self.assertLess(sizes["bandwidth"], sizes["balanced"])
        self.assertLess(sizes["bandwidth"], 3 * 96000 / 8 * 1.5)                # about its bitrate (a sine is easier still)
        done = self.wait_cached(2)
        self.assertEqual(sorted(os.path.splitext(f)[1] for f in done), [".ogg", ".ogg"])
        r, body = self.stream("f:1", "bandwidth", headers={"Range": "bytes=0-3"})
        self.assertEqual((r.status, body, r.getheader("Content-Type")), (206, b"OggS", "audio/ogg"))

    @unittest.skipUnless(CAPS.get("libopus"), "no libopus")
    def test_lossy_passes_through_at_every_level_and_surround_goes_to_stereo(self):
        data = open(os.path.join(self.folder, "05 Song.mp3"), "rb").read()
        for q in ("orig", "cd", "balanced", "bandwidth", "hires96"):
            r, body = self.stream("f:5", q)
            self.assertEqual((r.status, body, r.getheader("X-Delivered")), (200, data, "orig"), q)
        r, body = self.stream("f:3", "bandwidth")                       # 5.1 FLAC -> stereo Opus
        self.assertEqual((r.status, r.getheader("X-Downmix"), r.getheader("X-Steps")), (200, "itu775", "downmix,opus"))
        self.assertEqual(self.info(body, "s.ogg")["layout"], "stereo")

    def test_hires_cap_and_192k_original(self):
        self.clear_cache()
        r, body = self.stream("f:4", "hires96")
        self.assertEqual((r.status, r.getheader("X-Delivered-Rate"), r.getheader("X-Delivered-Bits")), (200, "96000", "24"))
        self.assertEqual(self.info(body, "h.flac")["rate"], 96000)
        r, body = self.stream("f:4", "orig")                              # 192 kHz stereo FLAC: the phone decodes it
        self.assertEqual((r.status, r.getheader("X-Delivered")), (200, "orig"))
        r, body = self.stream("f:2", "hires96")
        self.assertEqual(r.getheader("X-Delivered"), "orig")

    def test_surround_original_is_stereo_flac_at_the_same_rate_and_depth(self):
        r, body = self.stream("f:3", "orig")
        self.assertEqual([r.getheader(h) for h in ("X-Delivered", "X-Delivered-Rate", "X-Delivered-Bits", "X-Downmix")], ["flac", "48000", "24", "itu775"])
        i = self.info(body, "sur.flac")
        self.assertEqual((i["codec"], i["rate"], i["layout"], i["fmt"]), ("flac", 48000, "stereo", "s32"))

    def test_bad_level_is_a_400(self):
        r, body = self.stream("f:1", "ultra")
        self.assertEqual((r.status, json.loads(body)), (400, {"error": "bad_request"}))

    def test_a_skipped_track_stops_its_run_and_leaves_no_file(self):
        self.clear_cache()
        saved = S.remote_convert_args
        S.remote_convert_args = lambda p, start=0.0, ffmpeg=None, out=None, **kw: [
            sys.executable, "-c", "import sys,time\nf=open(sys.argv[1],'wb',buffering=0)\nwhile True:\n f.write(b'x'*4096); time.sleep(0.05)", out]
        try:
            c = self.phone.conn(self.port)
            c.request("GET", "/r/v1/stream/%s/f:1?q=cd" % self.delta)
            r = c.getresponse()
            r.read(4096)
            procs = self.remote.server.streams.live()
            c.close()
            end = time.time() + 8
            while time.time() < end and (procs[0].poll() is None or self.remote.server.cache.jobs):
                time.sleep(0.05)
            self.assertIsNotNone(procs[0].poll())
            self.assertEqual(os.listdir(self.remote.server.cache.dir), [])
        finally:
            S.remote_convert_args = saved


class ProgressiveTests(StreamBase):
    """A .part file read while it grows (a fake ffmpeg writing slowly)."""
    SLOW = [sys.executable, "-c", "import sys,time\nf=open(sys.argv[1],'wb',buffering=0)\nfor i in range(6):\n f.write(bytes([65+i])*1000); time.sleep(0.4)"]

    def setUp(self):
        super().setUp()
        self.saved = S.remote_convert_args
        S.remote_convert_args = lambda p, start=0.0, ffmpeg=None, out=None, **kw: self.SLOW + [out]
        self.clear_cache()

    def tearDown(self):
        S.remote_convert_args = self.saved
        super().tearDown()

    def test_bytes_arrive_while_the_file_grows_then_it_is_cached(self):
        c = self.phone.conn(self.port)
        c.request("GET", "/r/v1/stream/%s/f:1?q=cd" % self.delta)
        t0 = time.time()
        r = c.getresponse()
        self.assertEqual((r.status, r.getheader("Transfer-Encoding")), (200, "chunked"))
        self.assertIsNone(r.getheader("Content-Length"))
        self.assertEqual(r.getheader("Accept-Ranges"), "none")
        first = r.read(1000)
        t1 = time.time() - t0
        self.assertEqual(first, b"A" * 1000)
        self.assertLess(t1, 1.5)                                   # long before the end (2.4 s)
        rest = r.read()
        self.assertEqual(first + rest, b"".join(bytes([65 + i]) * 1000 for i in range(6)))
        self.assertGreater(time.time() - t0, 2.0)
        done = self.wait_cached()
        self.assertEqual(os.path.getsize(os.path.join(self.remote.server.cache.dir, done[0])), 6000)

    def test_a_second_request_joins_the_run_in_progress(self):
        c1, c2 = self.phone.conn(self.port), self.phone.conn(self.port)
        c1.request("GET", "/r/v1/stream/%s/f:1?q=cd" % self.delta)
        r1 = c1.getresponse()
        r1.read(1000)
        c2.request("GET", "/r/v1/stream/%s/f:1?q=cd" % self.delta)
        r2 = c2.getresponse()
        self.assertEqual(r2.status, 200)
        self.assertEqual(r2.read(), b"".join(bytes([65 + i]) * 1000 for i in range(6)))        # from the start, from the same run
        r1.read()
        self.assertEqual(len(self.wait_cached()), 1)

    def test_a_run_that_fails_is_not_cached_and_cuts_the_stream(self):
        S.remote_convert_args = lambda p, start=0.0, ffmpeg=None, out=None, **kw: [
            sys.executable, "-c", "import sys,time\nopen(sys.argv[1],'wb',buffering=0).write(b'x'*500)\ntime.sleep(0.3)\nsys.exit(3)", out]
        c = self.phone.conn(self.port)
        c.request("GET", "/r/v1/stream/%s/f:1?q=cd" % self.delta)
        r = c.getresponse()
        with self.assertRaises(Exception):
            r.read()
        time.sleep(0.3)
        self.assertEqual(os.listdir(self.remote.server.cache.dir), [])

    def test_prepare_starts_the_run_and_reports_progress(self):
        c = self.phone.conn(self.port)

        def prepare(items):
            c.request("POST", "/r/v1/prepare", body=json.dumps({"items": items}), headers={"Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"null")
        status, out = prepare([{"album": self.delta, "key": "f:1", "q": "cd"}, {"album": self.delta, "key": "f:5", "q": "bandwidth"},
                               {"album": self.delta, "key": "f:99", "q": "cd"}])
        self.assertEqual(status, 200)
        a, b, x = out["items"]
        self.assertEqual((a["state"], a["delivered"]["kind"], a["delivered"]["bits"], a["delivered"]["steps"]), ("running", "flac", 16, ["resample", "dither", "flac"]))
        self.assertTrue(0 <= a["progress"] < 1)
        self.assertEqual((b["state"], b["progress"], b["delivered"]["kind"]), ("ready", 1.0, "orig"))
        self.assertEqual(b["size"], os.path.getsize(os.path.join(self.folder, "05 Song.mp3")))
        self.assertEqual(x["state"], "unavailable")
        time.sleep(0.5)
        r = prepare([{"album": self.delta, "key": "f:1", "q": "cd"}])[1]["items"][0]
        self.assertEqual(r["state"], "running")
        self.assertGreater(r["progress"], 0)
        self.wait_cached()                                         # nobody read it: the run went on to the end
        r = prepare([{"album": self.delta, "key": "f:1", "q": "cd"}])[1]["items"][0]
        self.assertEqual((r["state"], r["size"], r["cached"], r["progress"]), ("ready", 6000, True, 1.0))
        got = self.stream("f:1", "cd")
        self.assertEqual((got[0].status, got[0].getheader("X-Cache"), len(got[1])), (200, "hit", 6000))

    def test_prepare_checks_its_input_and_the_slots(self):
        c = self.phone.conn(self.port)

        def post(raw, ctype="application/json"):
            c.request("POST", "/r/v1/prepare", body=raw, headers={"Content-Type": ctype})
            r = c.getresponse()
            return r.status, r.read()
        good = {"album": self.delta, "key": "f:1", "q": "cd"}
        for raw in (b"nope", b"[]", json.dumps({"items": []}), json.dumps({"items": [good] * 5}), json.dumps({"items": ["x"]}),
                    json.dumps({"items": [{"album": "zz", "key": "f:1"}]}), json.dumps({"items": [dict(good, extra=1)]}),
                    json.dumps({"items": [good], "more": 1}), json.dumps({"items": [{"album": self.delta}]})):
            self.assertEqual(post(raw)[0], 400, raw)
        self.assertEqual(post(json.dumps({"items": [good]}), "text/plain")[0], 400)
        self.assertEqual(post(json.dumps({"items": [dict(good, q="ultra")]}))[0], 200)
        # one prefetch at a time for the device: the others are "busy" (the app asks again)
        self.clear_cache()
        out = json.loads(post(json.dumps({"items": [{"album": self.delta, "key": "f:1", "q": "cd"},
                                                    {"album": self.delta, "key": "f:4", "q": "cd"},
                                                    {"album": self.delta, "key": "f:3", "q": "cd"}]}))[1])["items"]
        self.assertEqual([i["state"] for i in out], ["running", "busy", "busy"])           # one prefetch at a time per device
        self.wait_cached(1)


    def test_a_player_takes_the_place_of_a_prefetch_nobody_reads(self):
        self.clear_cache()
        c = self.phone.conn(self.port)
        c.request("POST", "/r/v1/prepare", body=json.dumps({"items": [{"album": self.delta, "key": "f:1", "q": "cd"}]}),
                  headers={"Content-Type": "application/json"})
        r = c.getresponse()
        self.assertEqual(json.loads(r.read())["items"][0]["state"], "running")
        cache = self.remote.server.cache
        self.assertEqual(len([j for j in cache.jobs.values() if j.keep and j.readers == 0]), 1)
        c2, c3 = self.phone.conn(self.port), self.phone.conn(self.port)
        c2.request("GET", "/r/v1/stream/%s/f:3?q=cd" % self.delta)
        r2 = c2.getresponse()
        self.assertEqual(r2.status, 200)
        r2.read(1000)                                               # a reader holds the second slot
        c3.request("GET", "/r/v1/stream/%s/f:4?q=cd" % self.delta)   # slots full: this used to be a 429
        r3 = c3.getresponse()
        self.assertEqual(r3.status, 200)
        self.assertEqual(r3.read(1000), b"A" * 1000)
        self.assertEqual([j for j in cache.jobs.values() if j.keep and j.state == "running"], [])      # the prefetch was stopped
        r2.read()
        r3.read()

    def test_a_third_reader_is_still_refused_when_no_prefetch_is_idle(self):
        self.clear_cache()
        conns = [self.phone.conn(self.port) for _ in range(3)]
        rs = []
        for k, c in zip((1, 3), conns[:2]):
            c.request("GET", "/r/v1/stream/%s/f:%d?q=cd" % (self.delta, k))
            rs.append(c.getresponse())
            rs[-1].read(1000)
        conns[2].request("GET", "/r/v1/stream/%s/f:4?q=cd" % self.delta)
        self.assertEqual(conns[2].getresponse().status, 429)
        for r in rs:
            r.read()


class DstCapAndSegmentTests(unittest.TestCase):
    def test_segment_files_fall_back_to_the_tmp_folder_when_shm_is_full(self):
        d = tempfile.mkdtemp(dir=TMP)
        feed = S.SacdFeed.__new__(S.SacdFeed)
        feed.tmp_dir = d
        real = S.tempfile.mkstemp

        def full_shm(prefix="", suffix="", dir=None):
            if dir == "/dev/shm":
                return os.open("/dev/full", os.O_WRONLY), "/nonexistent/oum-seg.dff"        # every write: ENOSPC
            return real(prefix=prefix, suffix=suffix, dir=dir)
        S.tempfile.mkstemp = full_shm
        try:
            path = feed.write_segment(b"abc" * 100)
        finally:
            S.tempfile.mkstemp = real
        self.assertEqual(os.path.dirname(path), d)
        self.assertEqual(open(path, "rb").read(), b"abc" * 100)
        os.remove(path)

    def test_dst_conversions_are_limited_in_number(self):
        d = tempfile.mkdtemp(dir=TMP)
        cache = S.RemoteCache(os.path.join(d, "cache"))
        streams = S.RemoteStreams()
        cache.key = lambda p, sp: "k" + p["path"]
        launched = []
        cache.launch = lambda job, st, done, caps: launched.append(job.id)
        spec = S.remote_delivery(plan(fmt="SACD", rate=2822400, bits=1, channels=2, mode="sacd", dst=True, area="2ch", track=1), "cd")
        mk = lambda n: plan(fmt="SACD", rate=2822400, bits=1, channels=2, mode="sacd", dst=True, area="2ch", track=n, path="/x/%d.iso" % n)
        self.assertEqual(S.RemoteCache.dst_max(), 2)
        for dev, n in (("a", 1), ("b", 2)):
            what, job = cache.attach_or_start(streams, dev, mk(n), spec, 0.0, False, {}, reader=True)
            self.assertEqual(what, "job")
            job.feed = types.SimpleNamespace(dst=True)
            job.proc = types.SimpleNamespace(poll=lambda: None)
        self.assertEqual(cache.dst_runs(), 2)
        self.assertEqual(cache.attach_or_start(streams, "c", mk(3), spec, 0.0, False, {}, reader=True)[0], "busy")
        os.environ["REMOTE_DST_MAX"] = "3"
        try:
            self.assertEqual(S.RemoteCache.dst_max(), 3)
            self.assertEqual(cache.attach_or_start(streams, "c", mk(3), spec, 0.0, False, {}, reader=True)[0], "job")
        finally:
            del os.environ["REMOTE_DST_MAX"]


class SacdStreamTests(StreamBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        S.sacd_toc = cls._toc                                      # the real table-of-contents reader, not the fake
        cls.tone = FX.sine_bits(0.4)
        base = os.path.join(cls.music, "Epsilon")
        for name, areas, dst in (("Both (2022)", {"2ch": 2, "mch": 6}, False), ("Surround (2022)", {"mch": 6}, False),
                                 ("Dst (2022)", {"2ch": 2, "mch": 6}, True)):
            os.makedirs(os.path.join(base, name))
            FX.make_sacd_iso(os.path.join(base, name, "disc.iso"), areas, 0.4, 2, dst, tone=cls.tone)
        artists, albums, problems = {}, {}, []
        S.LIB._scan_artist("", "Epsilon", base, artists, albums, problems)
        cls.sacd = {}
        for a in albums.values():
            a["dr"], a["composers"] = None, a["tagComposers"]
            S.LIB.albums[a["id"]] = a
            cls.sacd[a["title"]] = a["id"]
        S.LIB._tracks = None

    def test_album_page_shows_the_stereo_area_and_says_it_is_playable(self):
        d = self.jget("/api/album/" + self.sacd["Both"])["discs"][0]
        self.assertEqual(len(d["tracks"]), 2)
        t = d["tracks"][0]
        self.assertEqual((t["key"], t["remotePlayable"], t["remoteMode"]), ("d0:1", True, "convert"))
        self.assertEqual(t["source"], {"format": "SACD", "rate": 2822400, "bits": 1, "channels": 2, "dst": False, "area": "2ch"})
        self.assertAlmostEqual(t["duration"], 0.4, 2)
        s = self.jget("/api/album/" + self.sacd["Surround"])["discs"][0]["tracks"][0]["source"]
        self.assertEqual((s["channels"], s["area"]), (6, "mch"))
        s = self.jget("/api/album/" + self.sacd["Dst"])["discs"][0]["tracks"][0]["source"]
        self.assertEqual((s["dst"], s["area"]), (True, "2ch"))

    def test_the_stereo_area_is_always_used_when_the_disc_has_one(self):
        r, body = self.stream("d0:2", "orig", album=self.sacd["Both"])
        self.assertEqual(r.status, 200)
        self.assertEqual([r.getheader(h) for h in ("X-Area", "X-Source-Format", "X-Source-Channels", "X-Source-Rate", "X-Downmix", "X-Steps")],
                         ["2ch", "SACD", "2", "2822400", "none", "dsd2pcm,flac"])
        self.assertEqual([r.getheader(h) for h in ("X-Delivered", "X-Delivered-Rate", "X-Delivered-Bits", "X-Delivered-Channels")], ["flac", "88200", "24", "2"])
        self.assertAlmostEqual(float(r.getheader("X-Duration")), 0.4, 2)
        i = self.info(body, "sacd.flac")
        self.assertEqual((i["codec"], i["rate"], i["layout"], i["fmt"]), ("flac", 88200, "stereo", "s32"))
        self.assertAlmostEqual(i["secs"], 0.4, 1)

    def test_a_disc_with_only_a_multichannel_area_is_folded_to_stereo(self):
        r, body = self.stream("d0:1", "orig", album=self.sacd["Surround"])
        self.assertEqual((r.status, r.getheader("X-Area"), r.getheader("X-Source-Channels"), r.getheader("X-Downmix")), (200, "mch", "6", "itu775"))
        self.assertEqual(r.getheader("X-Steps"), "dsd2pcm,downmix,flac")
        i = self.info(body, "mch.flac")
        self.assertEqual((i["layout"], i["rate"]), ("stereo", 88200))
        self.assertAlmostEqual(i["secs"], 0.4, 1)

    def test_dsd_levels(self):
        r, body = self.stream("d0:1", "cd", album=self.sacd["Both"])
        self.assertEqual((r.getheader("X-Delivered-Rate"), r.getheader("X-Delivered-Bits"), r.getheader("X-Steps")), ("44100", "16", "dsd2pcm,resample,dither,flac"))
        i = self.info(body, "c.flac")
        self.assertEqual((i["rate"], i["fmt"]), (44100, "s16"))
        if CAPS.get("libopus"):
            r, body = self.stream("d0:1", "bandwidth", album=self.sacd["Both"])
            self.assertEqual((r.status, self.info(body, "o.ogg")["codec"]), (200, "opus"))

    def test_the_sound_is_the_sound_of_the_disc(self):
        """The piped DSF stream decodes to the same PCM as the track's frames in a DSDIFF file."""
        img = S.SacdImage(os.path.join(self.music, "Epsilon", "Both (2022)", "disc.iso"))
        try:
            a = img.area("2ch")
            frames = list(img.frames(*a["tracks"][0]))
        finally:
            img.close()
        ref = os.path.join(self.tmp, "ref.dff")
        open(ref, "wb").write(S.dff(2, False, frames))
        args = [FFMPEG, "-nostdin", "-loglevel", "error", "-map", "0:a:0", "-ar", "88200", "-f", "s32le", "-c:a", "pcm_s32le", "-"]
        want = subprocess.run(args[:4] + ["-f", "iff", "-i", ref] + args[4:], capture_output=True).stdout
        p = subprocess.Popen(args[:4] + ["-f", "dsf", "-i", "pipe:0"] + args[4:], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=lambda: ([p.stdin.write(b) for b in [S.dsf_stream_header(2, len(frames))] + list(S.dsf_stream_blocks(2, iter(frames)))], p.stdin.close())).start()
        got = p.stdout.read()
        p.wait()
        self.assertEqual(len(got), len(want))
        self.assertEqual(hashlib.md5(got).hexdigest(), hashlib.md5(want).hexdigest())

    def test_a_seek_in_a_disc_starts_at_that_frame(self):
        r, body = self.stream("d0:1", "orig", t="0.2", album=self.sacd["Both"])
        self.assertEqual((r.status, r.getheader("X-Start")), (200, "0.200"))
        self.assertAlmostEqual(self.info(body, "seek.flac")["secs"], 0.2, 1)
        self.assertEqual(os.listdir(self.remote.server.cache.dir), [])
        self.assertEqual(self.remote.server.streams.slots, [])

    def test_dst_track_goes_through_the_growing_file(self):
        self.clear_cache()
        c = self.phone.conn(self.port)
        c.connect()
        c.sock.settimeout(40)                              # a track this short only ends when the follow wait runs out
        c.request("GET", "/r/v1/stream/%s/d0:1?q=orig" % self.sacd["Dst"])
        r = c.getresponse()
        body = r.read()
        self.assertEqual((r.status, r.getheader("X-Steps"), r.getheader("X-Source-Dst")), (200, "dst,dsd2pcm,flac", "1"))
        self.assertIsNotNone(r.getheader("X-Realtime"))
        i = self.info(body, "dst.flac")
        self.assertEqual((i["rate"], i["layout"]), (88200, "stereo"))
        self.assertAlmostEqual(i["secs"], 0.4, 1)
        self.wait_cached()
        self.assertEqual([f for f in os.listdir(os.path.join(self.remote.registry.dir, "tmp"))], [])        # the growing file is gone
        self.assertEqual([f for f in os.listdir("/dev/shm") if f.startswith("oum-dst-%d-" % os.getpid())], [])

    def test_prepare_a_sacd_track(self):
        self.clear_cache()
        c = self.phone.conn(self.port)
        c.request("POST", "/r/v1/prepare", body=json.dumps({"items": [{"album": self.sacd["Both"], "key": "d0:2", "q": "cd"}]}),
                  headers={"Content-Type": "application/json"})
        out = json.loads(c.getresponse().read())["items"][0]
        self.assertIn(out["state"], ("running", "ready"))
        self.assertEqual(out["delivered"]["steps"], ["dsd2pcm", "resample", "dither", "flac"])
        self.wait_cached()

    def test_unreadable_image_is_a_clean_500(self):
        path = os.path.join(self.music, "Epsilon", "Both (2022)", "disc.iso")
        data = open(path, "rb").read()
        try:
            open(path, "wb").write(b"\0" * 8192)
            S.TOC_CACHE.clear()
            r, body = self.stream("d0:1", "orig", album=self.sacd["Both"])
            self.assertIn(r.status, (404, 500))
        finally:
            open(path, "wb").write(data)
            S.TOC_CACHE.clear()


class SacdImageTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)

    def test_frame_index_and_seek_on_big_frames(self):
        iso = os.path.join(self.dir, "a.iso")
        content = FX.make_sacd_iso(iso, {"2ch": 2}, 0.4, 2, dst=True)
        img = S.SacdImage(iso)
        try:
            a = img.area("2ch")
            self.assertEqual((a["channels"], a["dst"], len(a["tracks"])), (2, True, 2))
            start, length = a["tracks"][1]
            frames = list(img.frames(start, length))
            self.assertEqual(frames, content["2ch"][1])
            idx = img.frame_index(start, length)
            self.assertEqual(len(idx), 30)                                  # duration = 30 / 75 s
            self.assertEqual(idx, sorted(idx))
            self.assertEqual(idx[0], start)
            for n in (0, 1, 7, 29):
                self.assertEqual(list(img.frames_from(start, length, idx, n)), frames[n:], n)
        finally:
            img.close()

    def test_small_frames_sharing_a_sector_are_skipped_exactly(self):
        iso = os.path.join(self.dir, "t.iso")
        frames = [bytes([i]) * (50 + i) for i in range(40)]               # many frames per sector (DST can do that)
        FX.write_iso(iso, {"2ch": (2, True, [frames])})
        img = S.SacdImage(iso)
        try:
            start, length = img.area("2ch")["tracks"][0]
            self.assertEqual(list(img.frames(start, length)), frames)
            idx = img.frame_index(start, length)
            self.assertEqual(len(idx), 40)
            self.assertGreater(len(idx) - len(set(idx)), 20)               # sectors really are shared
            for n in range(40):
                self.assertEqual(list(img.frames_from(start, length, idx, n)), frames[n:], n)
        finally:
            img.close()

    def test_raw_2064_byte_sectors(self):
        iso = os.path.join(self.dir, "r.iso")
        content = FX.make_sacd_iso(iso, {"2ch": 2}, 0.2, 1, raw_sectors=True)
        img = S.SacdImage(iso)
        try:
            start, length = img.area("2ch")["tracks"][0]
            self.assertEqual(list(img.frames(start, length)), content["2ch"][0])
        finally:
            img.close()

    def test_toc_keeps_the_tracks_of_each_area(self):
        iso = os.path.join(self.dir, "b.iso")
        FX.make_sacd_iso(iso, {"2ch": 2, "mch": 6}, 0.2, 3)
        toc = S.sacd_toc(iso)
        self.assertEqual(sorted(toc["areaTracks"]), ["2ch", "mch"])
        self.assertEqual([len(v) for v in toc["areaTracks"].values()], [3, 3])
        self.assertEqual(S.remote_sacd_area(toc), "2ch")
        self.assertEqual(S.remote_sacd_area({"names": ["mch"], "area": "mch"}), "mch")

    def test_dsf_synthesis(self):
        h = S.dsf_stream_header(2, 30)
        self.assertEqual((h[:4], h[28:32], h[-12:-8]), (b"DSD ", b"fmt ", b"data"))
        data = struct.unpack("<Q", h[-8:])[0]
        self.assertEqual(data, 12 + 2 * 35 * 4096)                       # 30 frames of 4704 bytes = 35 blocks per channel
        self.assertEqual(struct.unpack("<Q", h[12:20])[0], 28 + 52 + data)         # the file size it claims
        self.assertEqual(struct.unpack("<Q", h[64:72])[0], 30 * 4704 * 8)           # the sample count: exact
        frames = [bytes((f * 7 + i) & 255 for i in range(4704 * 2)) for f in range(30)]
        blocks = list(S.dsf_stream_blocks(2, iter(frames)))
        self.assertEqual(len(blocks), 35)
        self.assertTrue(all(len(b) == 8192 for b in blocks))
        raw = b"".join(frames)
        left, right = raw[0::2], raw[1::2]
        got_l = b"".join(b[:4096] for b in blocks).translate(S.REV_BITS)
        got_r = b"".join(b[4096:] for b in blocks).translate(S.REV_BITS)
        self.assertEqual(got_l[:len(left)], left)
        self.assertEqual(got_r[:len(right)], right)
        self.assertEqual(set(got_l[len(left):]), {0x69})                     # the pad is the DSD silence pattern
        self.assertEqual(len(list(S.dsf_stream_blocks(2, iter([])))), 0)

    def test_dff_has_exact_sizes(self):
        plain = S.dff(2, False, [b"x" * 4704])
        self.assertEqual(struct.unpack(">Q", plain[4:12])[0], len(plain) - 12)


class FastStartTests(unittest.TestCase):
    """Time to first sound: no probing, DST decoded in parallel segments, a lower gate, prefetch deferral."""
    def test_levels_320_and_pipeline_bumped(self):
        self.assertEqual(S.REMOTE_OPUS_BITRATE["balanced"], 320000)
        self.assertEqual(S.remote_level("opus320"), "balanced")
        self.assertGreaterEqual(S.REMOTE_PIPELINE, 2)                       # 256 kbit/s files of pipeline 1 are never reused

    def test_input_arguments_do_not_probe(self):
        tmp = tempfile.mkdtemp(dir=TMP)
        iso = os.path.join(tmp, "p.iso")
        FX.make_sacd_iso(iso, {"2ch": 2}, 0.2, 1)
        dsd = S.SacdFeed(iso, "2ch", 1, 0, tmp).prepare(15)
        self.assertEqual(dsd[:4], ["-probesize", "32", "-analyzeduration", "0"])
        self.assertEqual(dsd[-4:], ["-f", "dsf", "-i", "pipe:0"])
        self.assertNotIn("+nobuffer", " ".join(dsd))                           # it drops the first samples
        iso2 = os.path.join(tmp, "d.iso")
        FX.make_sacd_iso(iso2, {"2ch": 2}, 0.2, 1, dst=True)
        dst = S.SacdFeed(iso2, "2ch", 1, 0, tmp).prepare(15)
        self.assertEqual(dst[:4], ["-probesize", "32", "-analyzeduration", "0"])
        self.assertNotIn("-follow", dst)                                       # no growing file, no wait for it to grow
        self.assertEqual(dst[-8:], ["-f", "f32le", "-ar", "352800", "-ac", "2", "-i", "pipe:0"])

    def make_feed(self, seconds, ffmpeg=None):
        tmp = tempfile.mkdtemp(dir=TMP)
        iso = os.path.join(tmp, "d.iso")
        content = FX.make_sacd_iso(iso, {"2ch": 2}, seconds, 1, dst=True)
        return S.SacdFeed(iso, "2ch", 1, 0, tmp, ffmpeg), content, tmp, iso

    def test_segments_small_first_with_one_frame_of_preroll(self):
        feed = self.make_feed(1)[0]
        frames = [bytes([i % 251]) for i in range(1000)]
        segs = list(feed.segments(iter(frames)))
        self.assertEqual([len(f) - p for f, p in segs][:5], [19, 38, 75, 150, 150])
        self.assertEqual(segs[0][1], 0)
        self.assertTrue(all(p == 1 for _f, p in segs[1:]))
        self.assertEqual([x for f, p in segs for x in f[p:]], frames)          # every frame once, in order
        for (f, _p), (g, _q) in zip(segs, segs[1:]):
            self.assertEqual(g[0], f[-1])                                      # the preroll is the previous frame

    @staticmethod
    def stub_ffmpeg(tmp):
        """A fake ffmpeg: reads the small DSDIFF file and prints, for each frame, bytes made of that frame's first byte."""
        path = os.path.join(tmp, "fakeffmpeg")
        open(path, "w").write("#!/usr/bin/env python3\nimport sys, struct\nd = open(sys.argv[sys.argv.index('-i') + 1], 'rb').read()\n"
                              "p = d.index(b'DSTF')\nout = sys.stdout.buffer\n"
                              "while p < len(d) and d[p:p+4] == b'DSTF':\n"
                              "    n = struct.unpack('>Q', d[p+4:p+12])[0]\n"
                              "    out.write(bytes([d[p+12]]) * (4704 * 2 * 4))\n"
                              "    p += 12 + n + (n % 2)\n")
        os.chmod(path, 0o755)
        return path

    def test_parallel_decode_is_in_order_and_exact(self):
        tmp = tempfile.mkdtemp(dir=TMP)
        feed, content, _t, iso = self.make_feed(4, self.stub_ffmpeg(tmp))
        out = io.BytesIO()
        img = S.SacdImage(iso)
        try:
            self.assertTrue(feed.run_dst(img, out))
        finally:
            img.close()
        want = b"".join(bytes([f[0]]) * (4704 * 2 * 4) for f in content["2ch"][0])
        self.assertEqual(len(out.getvalue()), len(want))
        self.assertEqual(out.getvalue(), want)
        self.assertEqual(feed.frames_fed, 300)
        self.assertEqual([f for f in os.listdir("/dev/shm") if f.startswith("oum-seg-")], [])

    def test_a_failing_segment_decoder_ends_the_feed_with_an_error(self):
        tmp = tempfile.mkdtemp(dir=TMP)
        bad = os.path.join(tmp, "bad")
        open(bad, "w").write("#!/bin/sh\necho short\n")
        os.chmod(bad, 0o755)
        feed = self.make_feed(2, bad)[0]
        out = io.BytesIO()
        out.close = lambda: None                                               # run() closes its stdin
        feed.run(out)
        self.assertFalse(feed.done)
        self.assertIn("DST decoder", feed.error or "")

    def test_gate(self):
        ready = S.remote_prebuffer_ready
        self.assertFalse(ready(None, 50, 300))
        self.assertFalse(ready(1.5, 2.0, 300))                                  # fast enough, but not 3 s made yet
        self.assertTrue(ready(1.5, 3.0, 300))
        self.assertTrue(ready(1.1, 3.0, 300))                                   # the gate is 1.1x, not 1.3x
        self.assertTrue(ready(1.2, 3.0, 2.0))                                   # a short track: all of it
        self.assertFalse(ready(1.0, 10.0, 300))                                 # slower: waits for a head start
        self.assertTrue(ready(1.0, 18.5, 300))
        self.assertTrue(ready(0.5, 300, 300))

    def test_prefetch_waits_for_a_slow_dst_conversion(self):
        cache = S.RemoteCache(os.path.join(TMP, "gate-cache-%d" % os.getpid()))
        now = time.time()

        def job(device, made, began_ago, dst):
            j = S.RemoteJob("a", "/x", None, {"duration": 600}, {}, device, False, 0)
            j.state, j.began, j.out_seconds = "running", now - began_ago, made
            j.feed = types.SimpleNamespace(dst=dst)
            return j
        cache.jobs["a"] = job("dev", 30.0, 30.0, True)                          # DST at 1x
        self.assertTrue(cache.dst_starving("dev", "b", now))
        self.assertFalse(cache.dst_starving("other", "b", now))                 # another device
        self.assertFalse(cache.dst_starving("dev", "a", now))                   # the job itself
        cache.jobs["a"] = job("dev", 100.0, 40.0, True)                         # 2.5x
        self.assertFalse(cache.dst_starving("dev", "b", now))
        cache.jobs["a"] = job("dev", 200.0, 160.0, True)                        # 1.25x, 40 s ahead of playback
        self.assertTrue(cache.dst_starving("dev", "b", now))
        cache.jobs["a"] = job("dev", 300.0, 200.0, True)                        # 1.5x, 100 s ahead
        self.assertFalse(cache.dst_starving("dev", "b", now))
        cache.jobs["a"] = job("dev", 30.0, 30.0, False)                         # plain DSD
        self.assertFalse(cache.dst_starving("dev", "b", now))


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
