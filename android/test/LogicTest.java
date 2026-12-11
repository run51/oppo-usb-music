package fr.cinema.oppo.usbmusic;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Random;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicBoolean;

/** Plain-JVM checks of the Android-free logic: paths and keys, seek arithmetic, the sequential window, the block reader. */
public class LogicTest {
    static int ok, ko;

    static void check(boolean cond, String what) {
        if (cond) ok++; else { ko++; System.out.println("FAIL: " + what); }
    }

    static byte[] data(int n) {
        byte[] b = new byte[n];
        new Random(42).nextBytes(b);
        return b;
    }

    public static void main(String[] a) throws Exception {
        paths();
        icy();
        seek();
        seq();
        blocks();
        endpoints();
        evict();
        closing();
        pairing();
        radioRelay();
        diagLog();
        autoCar();
        levels();
        downloads();
        offlinePolicy();
        queueOps();
        bridge();
        radio();
        drain();
        upgrade();
        startupStalls();
        refusals();
        loopback();
        GaplessTests.run();
        System.out.println(ok + " checks passed, " + ko + " failed");
        System.exit(ko == 0 ? 0 : 1);
    }


    static void radio() {
        String A = "0123456789ab", B = "0123456789cd";
        check(RadioQueue.validSeed(A) && RadioQueue.validSeed(A + ":f:3") && RadioQueue.validSeed(A + ":d1:12") && RadioQueue.validSeed("artist:" + A), "valid seeds");
        check(!RadioQueue.validSeed("") && !RadioQueue.validSeed(null) && !RadioQueue.validSeed(A + ":x:3") && !RadioQueue.validSeed("artist:zz") && !RadioQueue.validSeed(A + "&n=1")
                && !RadioQueue.validSeed("tidal:123"), "bad seeds refused (no Tidal seed, no injection)");
        check(RadioQueue.validStationUrl("https://stream.example/a.mp3") && RadioQueue.validStationUrl("http://192.0.2.1:8000/live.aac")
                && !RadioQueue.validStationUrl("file:///etc/passwd") && !RadioQueue.validStationUrl("content://x/y") && !RadioQueue.validStationUrl("intent:#Intent;end")
                && !RadioQueue.validStationUrl("https://a b") && !RadioQueue.validStationUrl(""), "station addresses: http(s) only");
        check(RadioQueue.stationLogo("/r/v1/radio/logo/abc-123") && !RadioQueue.stationLogo("/r/v1/radio/logo/../x") && RemotePaths.artPath("/r/v1/radio/logo/abc")
                && RemotePaths.artPath("/api/cover/" + A + "?s=600") && !RemotePaths.artPath("/api/cover/" + A), "logo paths for the notification");
        check(RemotePaths.allowedGet("/r/v1/radio/stations") && RemotePaths.allowedGet("/r/v1/radio/logo/c0ffee") && !RemotePaths.allowedGet("/r/v1/radio/next")
                && !RemotePaths.allowedGet("/api/radio/play") && !RemotePaths.allowedGet("/r/v1/radio/play") && !RemotePaths.allowedGet("/r/v1/radio/logo/a/b"), "the page may list stations, never control them");
        check(RemotePaths.longLived("/r/v1/radio/logo/c0ffee") && !RemotePaths.longLived("/r/v1/radio/stations"), "logos are cached, lists are not");
        // refill: asked when fewer than LOW remain after the current one
        check(!RadioQueue.needsMore(0, 10) && !RadioQueue.needsMore(6, 10) && RadioQueue.needsMore(7, 10) && RadioQueue.needsMore(9, 10) && RadioQueue.needsMore(0, 3)
                && RadioQueue.needsMore(0, 1), "queue refill threshold");
        check(!RadioQueue.needsMore(0, 0) && !RadioQueue.needsMore(RadioQueue.MAX_QUEUE - 1, RadioQueue.MAX_QUEUE), "no refill for an empty queue or past the limit");
        check(RadioQueue.nextPath(A + ":f:1", 10, Arrays.asList(A + ":f:1", B + ":f:2")).equals("/r/v1/radio/next?seed=" + A + ":f:1&n=10&exclude=" + A + ":f:1," + B + ":f:2"), "next path");
        check(RadioQueue.nextPath("artist:" + A, 99, Collections.<String>emptyList()).equals("/r/v1/radio/next?seed=artist:" + A + "&n=20"), "n capped, no exclude when none");
        java.util.ArrayList<String> many = new java.util.ArrayList<>();
        for (int i = 0; i < 150; i++) many.add(A + ":f:" + (i % 100));
        many.add(1, "../bad");
        String p = RadioQueue.nextPath(A, 10, many);
        check(p.split(",").length == RadioQueue.EXCLUDE && !p.contains("..") && p.length() < 2000, "only the last ids go in the request, short enough for the server's line limit");
        try { RadioQueue.nextPath("x&y", 10, many); check(false, "bad seed refused"); } catch (IllegalArgumentException e) { check(true, ""); }
        check(RadioQueue.nextSeed(A, Arrays.asList(A + ":f:1", "", B + ":f:2", "")).equals(B + ":f:2") && RadioQueue.nextSeed("artist:" + A, Collections.<String>emptyList()).equals("artist:" + A), "the radio drifts from the last track");
        check(RadioQueue.retryDelayMs(0) == 5000 && RadioQueue.retryDelayMs(2) == 20000 && RadioQueue.retryDelayMs(50) == 60000 && RadioQueue.retryDelayMs(-1) == 5000, "wait grows to a minute");
    }

    static void levels() {
        check(RemotePaths.stream("0123456789ab", "f:3", 0, "cd").equals("/r/v1/stream/0123456789ab/f:3?q=cd"), "stream path at a level");
        check(RemotePaths.stream("0123456789ab", "d1:12", 12500, "balanced").equals("/r/v1/stream/0123456789ab/d1:12?q=balanced&t=12.500"), "level and t");
        try { RemotePaths.stream("0123456789ab", "f:3", 0, "ultra&x=1"); check(false, "level refused"); } catch (IllegalArgumentException e) { check(true, ""); }
        check(RemotePaths.prepareBody(new String[] { "0123456789ab", "bad", "0123456789cd" }, new String[] { "f:1", "f:2", "d0:3" }, "cd")
                .equals("{\"items\":[{\"album\":\"0123456789ab\",\"key\":\"f:1\",\"q\":\"cd\"},{\"album\":\"0123456789cd\",\"key\":\"d0:3\",\"q\":\"cd\"}]}"), "prepare body skips bad items");
        check(RemotePaths.prepareBody(new String[5], new String[5], "cd").equals("{\"items\":[]}"), "prepare body, nothing valid");
        String A = "0123456789ab", B = "0123456789cd";
        check(Endpoints.isHostname("home.duckdns.org:8099") && Endpoints.isHostname("box.synology.me:1") && !Endpoints.isHostname("8.8.4.4:8099")
                && !Endpoints.isHostname("[2001:db8::1]:8099") && !Endpoints.isHostname(null), "hostname or address literal");
        check(Endpoints.clean("home.duckdns.org:8099") != null && Endpoints.clean("home duckdns:8099") == null, "a DDNS name is a valid endpoint");
        ExecutorService rp = Executors.newCachedThreadPool(r -> { Thread t = new Thread(r); t.setDaemon(true); return t; });
        final AtomicInteger lookups = new AtomicInteger();
        Endpoints.Resolver ok = h -> lookups.incrementAndGet();
        check(Endpoints.resolvable("home.duckdns.org:8099", 500, rp, ok) && Endpoints.resolvable("home.duckdns.org:8099", 500, rp, ok) && lookups.get() == 2,
                "a name is looked up at every attempt, nothing cached here");
        check(Endpoints.resolvable("8.8.4.4:8099", 500, rp, h -> { throw new Exception("no"); }) && lookups.get() == 2, "an address literal is never looked up");
        check(!Endpoints.resolvable("gone.duckdns.org:8099", 500, rp, h -> { throw new java.net.UnknownHostException(h); }), "an unknown name fails");
        long tdns = System.nanoTime();
        check(!Endpoints.resolvable("slow.duckdns.org:8099", 300, rp, h -> Thread.sleep(5000)) && (System.nanoTime() - tdns) < 2_000_000_000L, "a resolver that hangs is given up");
        check(RemotePaths.favoriteBody(A, true).equals("{\"album\":\"" + A + "\",\"on\":true}"), "favorite body");
        check(RemotePaths.queueBody("list", A, false).equals("{\"list\":\"" + A + "\",\"on\":false}"), "smart home body names a list");
        try { RemotePaths.queueBody("rules", A, true); check(false, "queue body refuses another key"); } catch (IllegalArgumentException e) { check(true, "queue body refuses another key"); }
        // the smart lists kept downloaded on the phone, and the smart download request
        check(RemotePaths.keptListsSet("", A, true, 3).equals(A) && RemotePaths.keptListsSet(A, A, true, 3).equals(A) && RemotePaths.keptListsSet(A + "," + B, A, false, 3).equals(B), "kept lists: add, no duplicate, remove");
        check(RemotePaths.keptListsSet(A, "bad", true, 3).equals(A) && RemotePaths.keptLists("x,," + A + "," + A + ",zz," + B).size() == 2, "kept lists: only valid ids");
        check(RemotePaths.keptListsSet(RemotePaths.keptListsSet(RemotePaths.keptListsSet("", A, true, 2), B, true, 2), "0123456789cc", true, 2).equals(B + ",0123456789cc"), "kept lists: capped, the newest stay");
        check(RemotePaths.smartPath(500, "cd", "favorite,recent", "", "").equals("/r/v1/smart?budget=500&q=cd&sources=favorite,recent"), "smart path: no list, as before");
        check(RemotePaths.smartPath(500, "cd", "favorite", A + "," + B, A).equals("/r/v1/smart?budget=500&q=cd&sources=favorite,lists&lists=" + A + "," + B + "&skip=" + A), "smart path: kept lists are a source");
        check(RemotePaths.smartPath(500, "cd", "", A, "").equals("/r/v1/smart?budget=500&q=cd&sources=lists&lists=" + A), "smart path: kept lists alone");
        check(RemotePaths.smartPath(500, "cd", "favorite,lists", A, "").equals("/r/v1/smart?budget=500&q=cd&sources=favorite,lists&lists=" + A), "smart path: lists named once");
        try { RemotePaths.favoriteBody("../x", true); check(false, "favorite body rejects a bad id"); } catch (IllegalArgumentException e) { check(true, "favorite body rejects a bad id"); }
        String q = RemotePaths.favoriteQueueAdd("", A, true, 3);
        q = RemotePaths.favoriteQueueAdd(q, B, true, 3);
        check(q.equals(A + ":1," + B + ":1"), "favorite queue keeps order: " + q);
        q = RemotePaths.favoriteQueueAdd(q, A, false, 3);
        check(q.equals(B + ":1," + A + ":0"), "a new choice for an album replaces the waiting one: " + q);
        check(RemotePaths.favoriteQueueAdd(q, "bad", true, 3).equals(q), "a bad id is not queued");
        check(RemotePaths.favoriteQueueAdd(RemotePaths.favoriteQueueAdd(q, "0123456789ef", true, 2), "0123456789aa", true, 2).split(",").length == 2, "the queue is capped");
        check(RemotePaths.favoriteQueueDrop(q).equals(A + ":0") && RemotePaths.favoriteQueueDrop(A + ":0").isEmpty(), "drop the first entry");
        check(RemotePaths.favoritePendingJson(q).equals("{\"" + B + "\":true,\"" + A + "\":false}") && RemotePaths.favoritePendingJson("").equals("{}"), "pending as JSON for the page");
        check(RemotePaths.favoriteQueue("junk,,x:1," + A + ":1").size() == 1, "junk entries are ignored");

        List<String> all = Arrays.asList("orig", "cd", "balanced", "bandwidth", "hires96"), noOpus = Arrays.asList("orig", "cd", "hires96");
        check(PlaybackLevels.valid("hires96") && !PlaybackLevels.valid("opus96") && !PlaybackLevels.valid(null) && !PlaybackLevels.valid(""), "valid levels");
        check(PlaybackLevels.available(all).equals(Arrays.asList("orig", "hires96", "cd", "balanced", "bandwidth")), "ladder order whatever the hello's order");
        check(PlaybackLevels.available(Collections.<String>emptyList()).size() == 5 && PlaybackLevels.available(null).size() == 5, "no hello yet: all levels");
        check(PlaybackLevels.clamp("balanced", noOpus).equals("cd"), "no Opus on the server: Balanced becomes CD, the lowest it has");
        check(PlaybackLevels.clamp("bandwidth", noOpus).equals("cd"), "no Opus on the server: Bandwidth saver becomes CD too");
        check(PlaybackLevels.clamp("orig", all).equals("orig") && PlaybackLevels.clamp("junk", all).equals("orig"), "clamp keeps or defaults");
        check(PlaybackLevels.lower("orig", all).equals("hires96") && PlaybackLevels.lower("hires96", all).equals("cd") && PlaybackLevels.lower("bandwidth", all).equals("bandwidth"), "lower");
        check(PlaybackLevels.lower("cd", noOpus).equals("cd") && PlaybackLevels.lower("orig", noOpus).equals("hires96"), "lower skips the missing");
        check(PlaybackLevels.higher("bandwidth", all).equals("balanced") && PlaybackLevels.higher("orig", all).equals("orig") && PlaybackLevels.higher("cd", noOpus).equals("hires96"), "higher");
        check(PlaybackLevels.ceiling(false, "orig", "balanced").equals("orig") && PlaybackLevels.ceiling(true, "orig", "balanced").equals("balanced"), "Wi-Fi and metered settings");
        check(PlaybackLevels.ceiling(true, "orig", "nope").equals("balanced") && PlaybackLevels.ceiling(false, null, "cd").equals("orig"), "an unknown setting falls back to its default");
        check(PlaybackLevels.bitrate("balanced", 0, 0, 0) == 320000 && PlaybackLevels.bitrate("bandwidth", 0, 0, 0) == 96000, "Opus bitrates");
        check(PlaybackLevels.bitrate("orig", 96000, 24, 2) > PlaybackLevels.bitrate("cd", 0, 0, 0) && PlaybackLevels.bitrate("orig", 2822400, 1, 2) == 2500000, "bitrate of Original: its own format, DSD as PCM");

        PlaybackLevels.Gauge g = new PlaybackLevels.Gauge(10000);
        check(g.bps(0) == 0, "empty gauge");
        g.record(1000, 125000, 1000);                         // 125 kB in 1 s of waiting = 1 Mbit/s
        g.record(2000, 250000, 1000);
        check(Math.abs(g.bps(3000) - 1500000) < 1, "gauge: bits a second over the time waited");
        check(g.bps(20000) == 0, "gauge: old samples drop out");
        g.record(21000, 0, 5); g.record(21000, 5, 0);
        check(g.bps(21500) == 0, "gauge ignores empty samples");

        // Automatic: starts at the ceiling, steps down after 10 s of low throughput (next track), back up after 3 good tracks
        PlaybackLevels.Auto a = new PlaybackLevels.Auto();
        check(a.pick("orig", true, all).equals("orig") && a.pick("orig", false, all).equals("orig"), "auto starts at the ceiling");
        double orig = PlaybackLevels.bitrate("orig", 96000, 24, 2);            // about 2.76 Mbit/s
        a.sample(0, orig * 1.2, orig);                                         // under 1.3 x: starts the clock
        a.sample(9000, orig * 1.2, orig);
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.pick("orig", true, all).equals("orig"), "auto: 9 s is not enough");
        a.sample(10000, orig * 1.2, orig);
        a.sample(20000, orig * 1.2, orig);                                     // 10 s since the first low reading
        check(a.pick("orig", true, all).equals("orig"), "auto: never changes a track in progress");
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.pick("orig", true, all).equals("hires96") && a.steps() == 1, "auto: one level down for the next track");
        check(a.pick("orig", false, all).equals("orig"), "auto off: the chosen level, always");
        a.sample(30000, orig * 5, orig);                                       // a good reading resets the clock
        a.sample(35000, orig * 0.5, orig);
        a.sample(40000, orig * 5, orig);
        a.sample(48000, orig * 0.5, orig);
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.steps() == 1, "auto: a recovery in between cancels the clock");
        a.underrun(300000);
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.steps() == 2 && a.pick("orig", true, all).equals("cd") && a.reason().startsWith("underrun"), "auto: a dry buffer steps down at once (for the next track)");
        // back up: three tracks with ample margin
        double cdUp = PlaybackLevels.bitrate("hires96", 96000, 24, 2);
        a.sample(60000, cdUp * 2.5, 1);
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.steps() == 2, "auto: two good tracks are not enough");
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.steps() == 1 && a.pick("orig", true, all).equals("hires96"), "auto: three good tracks, one level up");
        a.trackEnded("orig", true, all, false, 96000, 24, 2);                  // a skipped track says nothing
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.steps() == 1, "auto: a skipped track does not count, nor reset");
        a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.steps() == 0 && a.pick("orig", true, all).equals("orig"), "auto: back at the ceiling, never above");
        for (int i = 0; i < 5; i++) a.trackEnded("orig", true, all, true, 96000, 24, 2);
        check(a.steps() == 0 && a.pick("orig", true, all).equals("orig"), "auto: never above the chosen level");
        // the bottom of the ladder, and a server without Opus
        PlaybackLevels.Auto b = new PlaybackLevels.Auto();
        for (int i = 0; i < 6; i++) { b.underrun(0); b.trackEnded("cd", true, noOpus, true, 44100, 16, 2); }
        check(b.pick("cd", true, noOpus).equals("cd"), "auto: stops at the lowest level the server offers");
        b.reset();
        check(b.steps() == 0, "reset");
        // a live conversion of DST/DSD is paced by the server's decoder: no verdict on the network from it
        check(!PlaybackLevels.measurable("live", true, 2822400) && !PlaybackLevels.measurable("live", false, 2822400) && !PlaybackLevels.measurable("live", true, 0),
                "live DST/DSD readings are ignored");
        check(PlaybackLevels.measurable("live", false, 96000) && PlaybackLevels.measurable("hit", true, 2822400) && PlaybackLevels.measurable("", false, 44100),
                "other readings count");
        // the network type changes: the ladder starts afresh
        PlaybackLevels.Auto n = new PlaybackLevels.Auto();
        n.network(false);
        n.underrun(0); n.trackEnded("orig", true, all, true, 96000, 24, 2);
        n.network(false);
        check(n.steps() == 1, "same network type: steps kept");
        n.network(true);
        check(n.steps() == 0 && n.reason().isEmpty(), "Wi-Fi to mobile: steps reset");
        // lossy originals: their own (at most 320 kbit/s) bitrate, not rate x bits
        check(PlaybackLevels.bitrate("orig", 44100, 16, 2, "MP3") == 320000 && PlaybackLevels.bitrate("orig", 48000, 0, 2, "m4a") == 320000
                && PlaybackLevels.bitrate("orig", 44100, 16, 2, "FLAC") == 44100 * 16 * 2 * 0.6 && PlaybackLevels.bitrate("orig", 96000, 24, 2, "M4A") > 320000
                && PlaybackLevels.bitrate("cd", 44100, 16, 2, "MP3") == 44100.0 * 16 * 2 * 0.6, "bitrate of a lossy Original");
        PlaybackLevels.Auto c = new PlaybackLevels.Auto();
        c.underrun(0);
        c.trackEnded("balanced", false, all, true, 0, 0, 0);
        check(c.steps() == 0, "auto off: nothing steps");
    }

    static void paths() {
        check(RemotePaths.stream("0123456789ab", "f:3", 0).equals("/r/v1/stream/0123456789ab/f:3?q=orig"), "stream path");
        check(RemotePaths.stream("0123456789ab", "d1:12", 12500).equals("/r/v1/stream/0123456789ab/d1:12?q=orig&t=12.500"), "stream path with t");
        check(RemotePaths.startParam(1999999999L).equals("999999.000"), "t clamped to the server's 6 digits");
        check(RemotePaths.startParam(-5).equals("0.000"), "negative t");
        for (String bad : new String[] { "../x", "f:", "f:1/../..", "x:1", "f:1234", "d123:1", "f:1?q=x", "" }) {
            try { RemotePaths.stream("0123456789ab", bad, 0); check(false, "key refused: " + bad); } catch (IllegalArgumentException e) { check(true, ""); }
        }
        try { RemotePaths.stream("0123456789AB", "f:1", 0); check(false, "id refused"); } catch (IllegalArgumentException e) { check(true, ""); }
        check(RemotePaths.startParam(12500).matches("^\\d{1,6}(\\.\\d{1,3})?$"), "t matches the server's regex");
        String[] yes = { "/", "/index.html", "/api/library", "/api/album/0123456789ab", "/api/album/0123456789ab/info", "/api/artist/0123456789ab/image",
            "/api/cover/0123456789ab", "/fonts/inter.woff2", "/api/lyrics", "/manifest.webmanifest", "/api/folders", "/api/playlists", "/api/later", "/api/smart", "/r/v1/size/0123456789ab" };
        String[] no = { "/api/status", "/api/settings", "/api/jobs", "/api/key", "/r/v1/hello", "/api/album/xyz", "/api/album/0123456789ab/cover", "/fonts/../x.woff2", "/api/remote",
            "/api/updates", "/api/events", "/api/folders/x", "/api/playlists/1", "/api/later/x", "/r/v1/later", "/api/smart/preview", "/api/smart/save", "/api/smart/0123456789ab", "/r/v1/lists", "/r/v1/size/xyz", "/r/v1/size/0123456789ab/x", "/r/v1/size" };
        for (String p : yes) check(RemotePaths.allowedGet(p), "allowed " + p);
        for (String p : no) check(!RemotePaths.allowedGet(p), "refused " + p);
        check(RemotePaths.artPath("/api/cover/0123456789ab?s=600") && !RemotePaths.artPath("/api/cover/0123456789ab?s=6&x=1"), "art path");
    }

    static void seek() {
        check(RemotePaths.restartOnSeek("convert") && !RemotePaths.restartOnSeek("orig"), "only conversions restart on a seek");
        check(RemotePaths.position(30000, 1500, 200000) == 31500, "position = request offset + player position");
        check(RemotePaths.position(0, 1500, 200000) == 1500, "original: no offset");
        check(RemotePaths.position(199900, 5000, 200000) == 200000, "position stays in the track");
        check(RemotePaths.position(0, 5000, 0) == 5000, "unknown duration");
        check(RemotePaths.clampSeek(250000, 200000) == 199500, "seek past the end");
        check(RemotePaths.clampSeek(-3, 200000) == 0, "seek before the start");
        // a seek then a second seek: offsets do not add up, the target is absolute
        long off = 60000;
        long pos = RemotePaths.position(off, 4000, 300000);
        off = RemotePaths.clampSeek(pos + 30000, 300000);
        check(off == 94000, "relative seek computed from the reported position");
    }

    static void seq() throws Exception {
        final byte[] src = data(3_000_000);
        // sequential reads of odd sizes, with small re-reads of the recent past, as an extractor does
        SeqBuffer sb = new SeqBuffer(new ByteArrayInputStream(src), 256 * 1024, 128 * 1024);
        byte[] out = new byte[40000];
        long pos = 0;
        boolean same = true;
        Random r = new Random(1);
        while (true) {
            int want = 1 + r.nextInt(40000);
            int n = sb.readAt(pos, out, 0, want);
            if (n < 0) break;
            for (int i = 0; i < n; i++) if (out[i] != src[(int) pos + i]) same = false;
            pos += n;
            if (pos > 70000 && r.nextInt(5) == 0) {                // a small step back, inside the kept window
                int back = 1 + r.nextInt(60000);
                int m = sb.readAt(pos - back, out, 0, Math.min(back, 30000));
                for (int i = 0; i < m; i++) if (out[i] != src[(int) (pos - back) + i]) same = false;
            }
        }
        check(same && pos == src.length, "sequential window returns the same bytes (" + pos + ")");
        try { sb.readAt(0, out, 0, 10); check(false, "a read before the window fails"); } catch (IOException e) { check("seq_rewind".equals(e.getMessage()), "rewind refused"); }
        sb.close();

        // read-ahead limit: a stalled consumer does not pull the whole stream
        final AtomicInteger pulled = new AtomicInteger();
        InputStream counting = new InputStream() {
            public int read() { pulled.incrementAndGet(); return 1; }
            public int read(byte[] b, int o, int l) { int n = Math.min(l, 65536); pulled.addAndGet(n); return n; }
        };
        SeqBuffer lim = new SeqBuffer(counting, 512 * 1024, 64 * 1024);
        lim.readAt(0, out, 0, 100);
        Thread.sleep(300);
        check(pulled.get() <= 512 * 1024 + 2 * 65536, "reader stops near the read-ahead limit (" + pulled.get() + ")");
        lim.readAt(100, new byte[30000], 0, 30000);
        lim.close();

        // a failure of the stream reaches the reader once the data before it is served; close unblocks a waiting read
        InputStream broken = new InputStream() {
            int sent;
            public int read() throws IOException { throw new IOException("x"); }
            public int read(byte[] b, int o, int l) throws IOException { if (sent > 0) throw new IOException("reset"); sent = 1000; return 1000; }
        };
        SeqBuffer bb = new SeqBuffer(broken, 1 << 20, 1 << 16);
        check(bb.readAt(0, out, 0, 1000) == 1000, "data before the failure is served");
        try { bb.readAt(1000, out, 0, 10); check(false, "failure reported"); } catch (IOException e) { check("reset".equals(e.getMessage()), "failure reported"); }
        final SeqBuffer hang = new SeqBuffer(new InputStream() {
            public int read() throws IOException { try { Thread.sleep(60000); } catch (InterruptedException e) { /* closing */ } return -1; }
            public int read(byte[] b, int o, int l) throws IOException { return read(); }
        }, 1 << 20, 1 << 16);
        final boolean[] unblocked = { false };
        Thread t = new Thread(() -> { try { hang.readAt(0, new byte[10], 0, 10); } catch (IOException e) { unblocked[0] = "closed".equals(e.getMessage()); } });
        t.start();
        Thread.sleep(200);
        hang.close();
        t.join(2000);
        check(unblocked[0], "close unblocks a waiting read");
        SeqBuffer slow = new SeqBuffer(new InputStream() {
            public int read() throws IOException { try { Thread.sleep(60000); } catch (InterruptedException e) { /* done */ } return -1; }
            public int read(byte[] b, int o, int l) throws IOException { return read(); }
        }, 1 << 20, 1 << 16);
        slow.setTimeout(300);
        try { slow.readAt(0, new byte[10], 0, 10); check(false, "stall times out"); } catch (IOException e) { check("stalled".equals(e.getMessage()), "stall times out"); }
        slow.close();
        // first start: there is no initial threshold - the player's first read is answered by the first bytes that arrive
        // (a converted stream that has sent 700 bytes and then pauses), so what MediaPlayer needs to prepare is its own parser's
        SeqBuffer trickle = new SeqBuffer(new InputStream() {
            int sent;
            public int read() throws IOException { return -1; }
            public int read(byte[] b, int o, int l) throws IOException {
                if (sent++ == 0) return Math.min(l, 700);
                try { Thread.sleep(60000); } catch (InterruptedException e) { /* done */ }
                return -1;
            }
        }, 6 << 20, 1 << 20);
        long t0 = System.nanoTime();
        int got = trickle.readAt(0, new byte[4096], 0, 4096);
        check(got == 700 && (System.nanoTime() - t0) < 500_000_000L, "a first read returns with the first 700 bytes, no initial buffer to fill (" + got + ")");
        trickle.close();
    }

    static void blocks() throws Exception {
        final byte[] file = data(5_000_003);
        final AtomicInteger fetches = new AtomicInteger();
        final AtomicInteger fail = new AtomicInteger(0);
        BlockReader.Fetcher f = (start, len) -> {
            fetches.incrementAndGet();
            if (fail.get() > 0 && fail.getAndDecrement() > 0) throw new IOException("net");
            byte[] d = new byte[len];
            System.arraycopy(file, (int) start, d, 0, len);
            return d;
        };
        ExecutorService pool = Executors.newFixedThreadPool(3);
        BlockReader br = new BlockReader(f, file.length, 1 << 20, 6, 2, pool, 5000);
        byte[] out = new byte[300000];
        long pos = 0;
        boolean same = true;
        while (true) {
            int n = br.readAt(pos, out, 0, out.length);
            if (n < 0) break;
            for (int i = 0; i < n; i++) if (out[i] != file[(int) pos + i]) same = false;
            pos += n;
        }
        check(same && pos == file.length, "block reader returns the whole file (" + pos + ")");
        check(fetches.get() == 5, "5 blocks fetched once each (" + fetches.get() + ")");
        // random reads (a seek), and the last short block
        same = true;
        Random r = new Random(7);
        for (int k = 0; k < 40; k++) {
            long p = (long) (r.nextDouble() * file.length);
            int n = br.readAt(p, out, 0, 1 + r.nextInt(out.length));
            for (int i = 0; i < n; i++) if (out[i] != file[(int) p + i]) same = false;
        }
        check(same, "random reads");
        check(br.readAt(file.length, out, 0, 10) == -1 && br.readAt(file.length + 5, out, 0, 10) == -1, "end of file");
        // a failed block is fetched again by the next read (the player retries)
        BlockReader br2 = new BlockReader(f, file.length, 1 << 20, 6, 0, pool, 5000);
        fail.set(1);
        try { br2.readAt(0, out, 0, 100); check(false, "failure surfaces"); } catch (IOException e) { check(true, ""); }
        check(br2.readAt(0, out, 0, 100) == 100 && out[5] == file[5], "retry after a failure");
        br2.close();
        // preload: the first block is not fetched twice
        int before = fetches.get();
        BlockReader br3 = new BlockReader(f, file.length, 1 << 20, 6, 0, pool, 5000);
        byte[] first = new byte[1 << 20];
        System.arraycopy(file, 0, first, 0, first.length);
        br3.preload(0, first);
        br3.readAt(10, out, 0, 100);
        check(fetches.get() == before, "preloaded block used");
        br3.close();
        pool.shutdownNow();
    }

    // ---- the endpoints: parsing, order, the race, the remembered winner

    static void endpoints() throws Exception {
        check("10.0.0.208:8101".equals(Endpoints.clean(" 10.0.0.208:8101 ")), "endpoint cleaned");
        check("[2001:db8::5]:8101".equals(Endpoints.clean("[2001:db8::5]:8101")), "ipv6 endpoint");
        check("home.example.org:8101".equals(Endpoints.clean("home.example.org:8101")), "name endpoint");
        for (String bad : new String[] { null, "", "host", "host:0", "host:70000", "host:80/x", "a b:80", "http://h:80", "h:80:80", "[x]:1" })
            check(Endpoints.clean(bad) == null, "endpoint refused: " + bad);
        Endpoints e = new Endpoints("10.0.0.208:8101", "8.8.4.4:8101", "[2001:db8::5]:8101");
        check(e.order(null).equals(Arrays.asList("10.0.0.208:8101", "[2001:db8::5]:8101", "8.8.4.4:8101")), "lan, IPv6, public");
        check(e.order("8.8.4.4:8101").get(0).equals("8.8.4.4:8101") && e.order("8.8.4.4:8101").size() == 3, "last winner first");
        check(e.order("elsewhere:1").size() == 3, "unknown winner ignored");
        check("wan".equals(e.kind("8.8.4.4:8101")) && "lan".equals(e.kind("10.0.0.208:8101")) && "wan6".equals(e.kind("[2001:db8::5]:8101")) && "".equals(e.kind("x:1")), "kind");
        check(new Endpoints("10.0.0.208:8101", null, null).all().size() == 1, "lan only (wan null keeps the old behaviour)");
        check(new Endpoints(null, "", "junk").isEmpty(), "nothing usable");

        ExecutorService pool = Executors.newCachedThreadPool();
        // the home address answers first: the others never start
        final AtomicInteger probes = new AtomicInteger();
        String w = Endpoints.race(e.order(null), 300, 3000, pool, ep -> { probes.incrementAndGet(); Thread.sleep(50); return ep.startsWith("10."); });
        check("10.0.0.208:8101".equals(w) && probes.get() == 1, "home wins and nothing else was started (" + w + ", " + probes.get() + ")");
        // the home address hangs (away from home): the public one wins after the head start, and the loser is cancelled
        final AtomicBoolean interrupted = new AtomicBoolean();
        long t0 = System.nanoTime();
        w = Endpoints.race(Arrays.asList("10.0.0.208:8101", "8.8.4.4:8101"), 200, 5000, pool, ep -> {
            if (ep.startsWith("10.")) { try { Thread.sleep(4000); } catch (InterruptedException x) { interrupted.set(true); throw x; } return true; }
            Thread.sleep(30);
            return true;
        });
        long ms = (System.nanoTime() - t0) / 1000000;
        check("8.8.4.4:8101".equals(w) && ms >= 190 && ms < 1500, "public wins after the head start (" + w + ", " + ms + " ms)");
        Thread.sleep(100);
        check(interrupted.get(), "the slow probe is cancelled");
        // the home address fails at once: the next starts at once, not after the head start
        t0 = System.nanoTime();
        w = Endpoints.race(e.order(null), 2000, 5000, pool, ep -> ep.startsWith("8."));
        ms = (System.nanoTime() - t0) / 1000000;
        check("8.8.4.4:8101".equals(w) && ms < 1000, "a failure starts the next at once (" + ms + " ms)");
        // a probe that throws is a failure, not a crash
        w = Endpoints.race(e.order(null), 20, 3000, pool, ep -> { if (!ep.startsWith("8.")) throw new java.io.IOException("x"); return true; });
        check("8.8.4.4:8101".equals(w), "exceptions are failures");
        // nothing answers: null, within the time limit
        t0 = System.nanoTime();
        w = Endpoints.race(e.order(null), 20, 400, pool, ep -> { Thread.sleep(2000); return true; });
        ms = (System.nanoTime() - t0) / 1000000;
        check(w == null && ms < 1200, "no winner within the limit (" + ms + " ms)");
        check(Endpoints.race(Arrays.<String>asList(), 20, 400, pool, ep -> true) == null, "no candidate");

        // the chooser: the winner is remembered, forgotten on failure or a network change, and dropped when no longer listed
        Endpoints.Chooser c = new Endpoints.Chooser();
        c.set(e);
        final AtomicInteger races = new AtomicInteger();
        Endpoints.Prober home = ep -> { races.incrementAndGet(); return ep.startsWith("10."); };
        check("10.0.0.208:8101".equals(c.choose(pool, home, 3000)) && races.get() == 1, "first choice races");
        check("10.0.0.208:8101".equals(c.choose(pool, home, 3000)) && races.get() == 1, "the winner is reused, no new race");
        c.failed();
        check(c.current() == null, "failure forgets the winner");
        Endpoints.Prober away = ep -> ep.startsWith("8.");
        check("8.8.4.4:8101".equals(c.choose(pool, away, 3000)), "after a failure it races again");
        c.networkChanged();
        check(c.current() == null && "10.0.0.208:8101".equals(c.choose(pool, home, 3000)), "a network change races again");
        c.set(new Endpoints("10.0.0.208:8101", null, null));
        check("10.0.0.208:8101".equals(c.current()), "a winner still listed stays");
        c.set(new Endpoints("10.0.0.99:8101", null, null));
        check(c.current() == null, "a winner no longer listed goes");
        c.set(new Endpoints(null, "8.8.4.4:8101", null));
        check("8.8.4.4:8101".equals(c.choose(pool, away, 3000)), "only a public address: it is the one");
        c.failed();
        check(c.choose(pool, ep -> false, 300) == null, "nothing answers: null");
        pool.shutdownNow();
    }

    // ---- blocks evicted from the window are cancelled, so a hung fetch does not hold a connection

    static void evict() throws Exception {
        ExecutorService pool = Executors.newCachedThreadPool();
        final AtomicInteger interrupted = new AtomicInteger();
        BlockReader.Fetcher f = (start, len) -> {
            if (start == 2L << 20) {
                try { Thread.sleep(10000); } catch (InterruptedException e) { interrupted.incrementAndGet(); throw new IOException("cancelled"); }
            }
            return new byte[len];
        };
        BlockReader br = new BlockReader(f, 100L << 20, 1 << 20, 3, 1, pool, 5000);
        byte[] out = new byte[10];
        br.readAt(1L << 20, out, 0, 10);               // block 1, and block 2 ahead (it hangs)
        br.readAt(5L << 20, out, 0, 10);
        br.readAt(9L << 20, out, 0, 10);               // the window is full: the oldest go, block 2 with them
        Thread.sleep(200);
        check(interrupted.get() == 1, "an evicted block's fetch is cancelled (" + interrupted.get() + ")");
        br.close();
        pool.shutdownNow();
    }

    // ---- closing a source: never blocks the caller, and wakes a read that is waiting (the main thread releases the player)

    static void closing() throws Exception {
        final java.util.concurrent.CountDownLatch release = new java.util.concurrent.CountDownLatch(1);
        InputStream stuck = new InputStream() {          // a progressive body: read waits for data, close takes network time
            @Override public int read() throws IOException { return read(new byte[1]); }
            @Override public int read(byte[] b, int o, int l) throws IOException {
                try { release.await(); } catch (InterruptedException e) { throw new IOException("x"); }
                return -1;
            }
            @Override public void close() { try { Thread.sleep(3000); } catch (InterruptedException ignored) { /* done */ } }
        };
        final SeqBuffer seq = new SeqBuffer(stuck, 1 << 20, 1 << 16);
        seq.setTimeout(20000);
        final String[] outcome = { "" };
        Thread reader = new Thread(() -> {
            try { seq.readAt(0, new byte[10], 0, 10); outcome[0] = "data"; } catch (IOException e) { outcome[0] = e.getMessage(); }
        });
        reader.start();
        Thread.sleep(200);
        long t = System.nanoTime();
        seq.close();
        long closeMs = (System.nanoTime() - t) / 1000000;
        reader.join(2000);
        check(closeMs < 500, "SeqBuffer.close() does not wait for the stream (" + closeMs + " ms)");
        check("closed".equals(outcome[0]), "a pending read fails with closed (" + outcome[0] + ")");
        seq.close();                                       // twice: harmless
        release.countDown();

        ExecutorService pool = Executors.newCachedThreadPool();
        final java.util.concurrent.CountDownLatch never = new java.util.concurrent.CountDownLatch(1);
        final BlockReader br = new BlockReader((start, len) -> { try { never.await(); } catch (InterruptedException e) { throw new IOException("cancelled"); } return new byte[len]; },
                10L << 20, 1 << 20, 3, 1, pool, 20000);
        final String[] out2 = { "" };
        Thread r2 = new Thread(() -> {
            try { br.readAt(0, new byte[10], 0, 10); out2[0] = "data"; } catch (IOException e) { out2[0] = e.getMessage(); }
        });
        r2.start();
        Thread.sleep(200);
        t = System.nanoTime();
        br.close();
        r2.join(2000);
        check((System.nanoTime() - t) / 1000000 < 1500 && "closed".equals(out2[0]), "BlockReader.close() wakes a pending read (" + out2[0] + ")");
        try { br.readAt(0, new byte[1], 0, 1); check(false, "read after close fails"); } catch (IOException e) { check(true, "read after close fails"); }
        pool.shutdownNow();
    }

    // ---- one definition of paired, and the upgrade from a pairing that lacks the home address

    static void pairing() {
        check(PairingState.evaluate(null, null, null, false) == PairingState.NONE, "nothing stored: none");
        check(PairingState.evaluate("c", "p", "10.0.0.208:8101", true) == PairingState.PAIRED, "complete: paired");
        check(PairingState.evaluate("c", "p", null, true) == PairingState.INCOMPLETE, "no home address: incomplete, not paired");
        check(PairingState.evaluate("c", "p", "garbage", true) == PairingState.INCOMPLETE, "bad home address: incomplete");
        check(PairingState.evaluate("c", "p", "h:8101", false) == PairingState.INCOMPLETE, "key gone: incomplete");
        check(PairingState.evaluate("c", null, "h:8101", true) == PairingState.INCOMPLETE, "pin missing: incomplete");
        check(PairingState.evaluate(null, null, "h:8101", true) == PairingState.INCOMPLETE, "only an address: incomplete (kept, not cleared)");
        check(PairingState.missing("c", "p", null, true).equals("lan"), "missing names the part");
        check(PairingState.missing("c", "p", "h:1", false).equals("key"), "missing key");
        check("10.0.0.5:8101".equals(PairingState.migrateLan("10.0.0.5:8101", "http://1.2.3.4:8098", null, null)), "a valid address is kept as is");
        check("10.0.0.208:8101".equals(PairingState.migrateLan(null, "http://10.0.0.208:8098", "x.example.org:8101", null)), "lan from the configured host and the wan port");
        check("10.0.0.208:9000".equals(PairingState.migrateLan(null, "http://10.0.0.208:8098/", null, "[2001:db8::1]:9000")), "port from wan6");
        check(PairingState.migrateLan(null, "http://10.0.0.208:8098", null, null) == null, "no port known: nothing invented");
        check(PairingState.migrateLan(null, "not a url", "h:8101", null) == null, "bad server url: nothing");
        check(PairingState.migrateLan(null, null, "h:8101", null) == null, "no server url: nothing");

        // revoked: the server refuses the certificate (TLS alert) or answers 403; a timeout or a pin mismatch is not a revocation
        check(PairingState.looksRevoked("javax.net.ssl.SSLHandshakeException", "Received fatal alert: certificate_unknown", 0), "TLS certificate_unknown: revoked");
        check(PairingState.looksRevoked("javax.net.ssl.SSLException", "SSL handshake aborted: ssl=0x1: SSL_ERROR... TLSV1_ALERT_UNKNOWN_CA", 0), "TLS unknown ca: revoked");
        check(PairingState.looksRevoked("javax.net.ssl.SSLException", "Read error: ssl=0x7: Failure in SSL library, usually a protocol error\nSSLV3_ALERT_BAD_CERTIFICATE", 0), "bad certificate: revoked");
        check(PairingState.looksRevoked("javax.net.ssl.SSLHandshakeException", "Received fatal alert: certificate_required", 0), "certificate_required: revoked");
        check(PairingState.looksRevoked("java.io.IOException", "http_403", 403) && PairingState.looksRevoked(null, null, 403), "HTTP 403: revoked");
        check(!PairingState.looksRevoked("java.net.SocketTimeoutException", "failed to connect after 1500ms", 0), "timeout: not revoked");
        check(!PairingState.looksRevoked("java.net.ConnectException", "Connection refused", 0), "refused: not revoked");
        check(!PairingState.looksRevoked("java.io.IOException", "unreachable", 0) && !PairingState.looksRevoked("java.io.IOException", "dns", 0), "no address answered: not revoked");
        check(!PairingState.looksRevoked("javax.net.ssl.SSLHandshakeException", "Chain validation failed", 0), "a server key that does not match the pin: not revoked");
        check(!PairingState.looksRevoked(null, null, 503) && !PairingState.looksRevoked("java.io.IOException", "certificate_unknown", 0), "other statuses, a non-TLS exception: not revoked");
        // what to show
        check(PairingState.screen(PairingState.PAIRED, true, true) == PairingState.SCREEN_REVOKED_HOME, "revoked at home: message + pair again (home page)");
        check(PairingState.screen(PairingState.PAIRED, true, false) == PairingState.SCREEN_REVOKED_AWAY, "revoked away: message");
        check(PairingState.screen(PairingState.NONE, false, false) == PairingState.SCREEN_NOT_PAIRED, "never paired, no home server: not paired yet (not 'unreachable')");
        check(PairingState.screen(PairingState.NONE, false, true) == PairingState.SCREEN_PAGE, "never paired, home server there: the page");
        check(PairingState.screen(PairingState.PAIRED, false, false) == PairingState.SCREEN_PAGE, "paired, merely unreachable: as before");
        check(PairingState.screen(PairingState.INCOMPLETE, false, false) == PairingState.SCREEN_ASK_ADDRESS, "incomplete pairing: the address dialog as before");
    }

    // ---- radio stations: direct or through the server's relay

    static void radioRelay() {
        String id = "11111111-2222-3333-4444-555555555555";
        check(RadioQueue.useRelay(id, "flac", true, 0), "FLAC: the relay from the start");
        check(RadioQueue.useRelay(id, "FLAC", false, 0), "codec case does not matter");
        check(RadioQueue.useRelay(id, "", true, 0), "unknown codec with the server's relay hint: the relay");
        check(!RadioQueue.useRelay(id, "mp3", false, 0) && !RadioQueue.useRelay(id, "aac", false, 1) && !RadioQueue.useRelay(id, "hls", false, 0) && !RadioQueue.useRelay(id, "ogg", false, 1),
                "MP3, AAC, HLS, Ogg Vorbis: direct (the platform plays them live)");
        check(!RadioQueue.useRelay(id, "mp3", true, 1), "one failed direct attempt is not enough");
        check(RadioQueue.useRelay(id, "mp3", false, 2) && RadioQueue.useRelay(id, "", false, 5), "after two failed direct attempts: the relay, whatever the codec");
        check(RadioQueue.useRelay(id, "ogg", true, 0) == false, "a plain Ogg station stays direct even with a stale hint (the codec says Vorbis)");
        check(!RadioQueue.useRelay("", "flac", true, 9) && !RadioQueue.useRelay(null, "flac", true, 9) && !RadioQueue.useRelay("../x", "flac", true, 9), "no valid station id: nothing to relay, direct");
        check(RadioQueue.DIRECT_TRIES == 2, "two direct tries");
        check("/r/v1/radio/stream/c0ffee?q=balanced".equals(RadioQueue.relayPath("c0ffee", "balanced")), "relay path with the level");
        check("/r/v1/radio/stream/c0ffee?q=cd".equals(RadioQueue.relayPath("c0ffee", "cd")) && "/r/v1/radio/stream/c0ffee?q=balanced".equals(RadioQueue.relayPath("c0ffee", "nope")), "relay path: a bad level falls back to Balanced");
        try { RadioQueue.relayPath("a/b", "cd"); check(false, "relay path refuses a bad id"); } catch (IllegalArgumentException e) { check(true, "relay path refuses a bad id"); }
        check(RadioQueue.validStationId("a_b-9") && !RadioQueue.validStationId("a b") && !RadioQueue.validStationId("") && !RadioQueue.validStationId("x".repeat(65)), "station ids");
        check("format".equals(RadioQueue.errorKind(1, -1010)) && "format".equals(RadioQueue.errorKind(1, -1007)), "unsupported / malformed: the format");
        check("network".equals(RadioQueue.errorKind(1, -1004)) && "network".equals(RadioQueue.errorKind(100, 0)) && "network".equals(RadioQueue.errorKind(1, -110)), "I/O, timeout, server died: the network");
        check("station_format".equals(RadioQueue.relayError(415)) && "station_unknown".equals(RadioQueue.relayError(404)) && RadioQueue.relayError(502).isEmpty() && RadioQueue.relayError(429).isEmpty(), "relay refusals worded");
    }

    // ---- the diagnostic: a ring, a report within the server's 16 KB

    static void diagLog() {
        DiagLog log = new DiagLog(3);
        for (int i = 0; i < 5; i++) log.add("event " + i);
        check(log.lines().equals(Arrays.asList("event 2", "event 3", "event 4")), "ring keeps the newest");
        log.add("a\u0007b\nc");
        check(!log.dump().contains("\u0007") && log.lines().size() == 3, "control characters cannot forge a line");
        DiagLog back = new DiagLog(10);
        back.load(log.dump());
        check(back.lines().equals(log.lines()), "saved and loaded again");
        java.util.ArrayList<String> many = new java.util.ArrayList<>();
        for (int i = 0; i < 200; i++) many.add("é" + i + " " + "x".repeat(250));
        StringBuilder trace = new StringBuilder();
        for (int i = 0; i < 400; i++) trace.append("\tat some.very.long.package.Class.method").append(i).append("(Class.java:").append(i).append(")\n");
        String r = DiagLog.compose("crash report\napp 1.0\n", trace.toString(), many, DiagLog.MAX_BYTES);
        check(DiagLog.bytes(r) <= DiagLog.MAX_BYTES, "report within 16 KB (" + DiagLog.bytes(r) + ")");
        check(r.startsWith("crash report") && r.contains("some.very.long.package.Class.method0(") && r.contains("-- recent events --") && r.contains("é199 "), "header, top of the trace, newest events");
        check(!r.contains("é0 "), "oldest events dropped first");
        String small = DiagLog.compose("h\n", "t\n", Arrays.asList("e1"), DiagLog.MAX_BYTES);
        check(small.equals("h\nt\n-- recent events --\ne1\n"), "a short report whole");
        String cut = DiagLog.clipHead("ééééé", 5);
        check(cut.equals("éé"), "clip never cuts a character (" + cut + ")");
        String emoji = DiagLog.clipHead("a\uD83D\uDE00b", 3);
        check(emoji.equals("a"), "clip never cuts a surrogate pair");
    }

    // ---- downloads: resume, SHA-256, atomic rename

    /** A server of one file: Range and If-Range like the real one; `cut`: the first answer's body ends after that many bytes (a dropped connection). */
    static final class FakeServer implements DownloadCore.Transport {
        final byte[] file;
        String sha;
        int cut = -1, pending202 = 0, calls;
        final java.util.List<String> log = new java.util.ArrayList<>();
        FakeServer(byte[] f) { file = f; sha = DownloadCore.hex(sha(f)); }
        static byte[] sha(byte[] b) { try { return java.security.MessageDigest.getInstance("SHA-256").digest(b); } catch (Exception e) { throw new RuntimeException(e); } }
        public DownloadCore.Reply get(String path, long from, String ifRange) throws IOException {
            calls++;
            log.add(from + "|" + ifRange);
            DownloadCore.Reply r = new DownloadCore.Reply();
            if (pending202 > 0) { pending202--; r.status = 202; r.retryAfterSec = 1; r.body = new ByteArrayInputStream(new byte[0]); return r; }
            String etag = "\"" + sha + "\"";
            r.sha = sha; r.etag = etag;
            if (from > 0 && (ifRange == null || ifRange.equals(etag))) {
                if (from >= file.length) { r.status = 416; r.body = new ByteArrayInputStream(new byte[0]); return r; }
                r.status = 206; r.rangeStart = from; r.rangeTotal = file.length;
                r.body = new ByteArrayInputStream(file, (int) from, file.length - (int) from);
            } else {
                r.status = 200; r.contentLength = file.length;
                r.body = new ByteArrayInputStream(file);
            }
            if (cut >= 0) {
                final InputStream whole = r.body; final int limit = cut; cut = -1;
                r.body = new InputStream() {
                    int n;
                    public int read() throws IOException { byte[] b = new byte[1]; int k = read(b, 0, 1); return k < 0 ? -1 : b[0] & 255; }
                    public int read(byte[] b, int o, int l) throws IOException {
                        if (n >= limit) throw new IOException("connection reset");
                        int k = whole.read(b, o, Math.min(l, limit - n));
                        if (k > 0) n += k;
                        return k;
                    }
                };
            }
            return r;
        }
    }

    static DownloadCore.Control control(final AtomicBoolean cancel) {
        return new DownloadCore.Control() {
            public boolean cancelled() { return cancel.get(); }
            public void sleep(long ms) {}
            public void progress(long d, long t) {}
        };
    }

    static void downloads() throws Exception {
        java.io.File dir = java.nio.file.Files.createTempDirectory("oum-dl").toFile();
        byte[] file = data(700_000);
        AtomicBoolean no = new AtomicBoolean();
        // a whole file: checked, renamed, no leftover
        FakeServer s = new FakeServer(file);
        DownloadCore.Result r = DownloadCore.fetch(s, "/p", dir, "a.flac", control(no), 60000);
        check(r.file.getName().equals("a.flac") && r.bytes == file.length && Arrays.equals(java.nio.file.Files.readAllBytes(r.file.toPath()), file), "a download lands whole");
        check(r.sha.equals(s.sha) && !new java.io.File(dir, "a.flac.part").exists() && !new java.io.File(dir, "a.flac.part.v").exists(), "no partial file after the rename");
        // waits through 202
        s = new FakeServer(file); s.pending202 = 3;
        r = DownloadCore.fetch(s, "/p", dir, "b.flac", control(no), 60000);
        check(s.calls == 4 && r.bytes == file.length, "202 is waited through");
        try { s = new FakeServer(file); s.pending202 = 100; DownloadCore.fetch(s, "/p", dir, "c.flac", control(no), 5000); check(false, "a conversion that never ends is given up"); }
        catch (IOException e) { check(e.getMessage().equals("timeout"), "gives up after the wait limit"); }
        // killed mid-file: the partial file stays, the next call resumes with Range and If-Range, the result is whole
        s = new FakeServer(file); s.cut = 300_000;
        try { DownloadCore.fetch(s, "/p", dir, "d.flac", control(no), 60000); check(false, "the cut is an error"); } catch (IOException e) { check(!(e instanceof DownloadCore.ShaMismatch), "cut: a network error"); }
        java.io.File part = new java.io.File(dir, "d.flac.part");
        check(part.isFile() && part.length() == 300_000 && !new java.io.File(dir, "d.flac").exists(), "the partial file survives and nothing is placed");
        s.log.clear();
        r = DownloadCore.fetch(s, "/p", dir, "d.flac", control(no), 60000);       // a new process would do exactly this
        check(s.log.size() == 1 && s.log.get(0).startsWith("300000|\"" + s.sha), "resumes at byte 300000 with If-Range (" + s.log + ")");
        check(Arrays.equals(java.nio.file.Files.readAllBytes(r.file.toPath()), file), "the resumed file is identical");
        // the file changed on the server between the two: the whole file again, no splice
        s = new FakeServer(file); s.cut = 100_000;
        try { DownloadCore.fetch(s, "/p", dir, "e.flac", control(no), 60000); } catch (IOException ignored) { /* cut */ }
        byte[] other = data(700_000); other[5] ^= 1;
        FakeServer s2 = new FakeServer(other);
        r = DownloadCore.fetch(s2, "/p", dir, "e.flac", control(no), 60000);
        check(Arrays.equals(java.nio.file.Files.readAllBytes(r.file.toPath()), other) && s2.log.get(0).startsWith("100000|"), "a changed file is fetched again whole");
        // a wrong hash: rejected, nothing placed, no leftover
        s = new FakeServer(file); s.sha = DownloadCore.hex(FakeServer.sha(new byte[] { 1 }));
        try { DownloadCore.fetch(s, "/p", dir, "f.flac", control(no), 60000); check(false, "a wrong hash is refused"); }
        catch (DownloadCore.ShaMismatch e) { check(true, ""); }
        check(!new java.io.File(dir, "f.flac").exists() && !new java.io.File(dir, "f.flac.part").exists() && !new java.io.File(dir, "f.flac.part.v").exists(), "a rejected file leaves nothing");
        // no hash at all: refused too
        s = new FakeServer(file); s.sha = null;
        try { DownloadCore.fetch(new DownloadCore.Transport() { public DownloadCore.Reply get(String p, long f, String i) throws IOException { DownloadCore.Reply x = new FakeServer(file).get(p, f, i); x.sha = null; x.etag = null; return x; } }, "/p", dir, "g.flac", control(no), 60000); check(false, "no hash is refused"); }
        catch (DownloadCore.ShaMismatch e) { check(!new java.io.File(dir, "g.flac").exists(), "no placement without a hash"); }
        // a partial file that was damaged: the hash catches it on the resume
        s = new FakeServer(file); s.cut = 200_000;
        try { DownloadCore.fetch(s, "/p", dir, "h.flac", control(no), 60000); } catch (IOException ignored) { /* cut */ }
        try (java.io.RandomAccessFile f = new java.io.RandomAccessFile(new java.io.File(dir, "h.flac.part"), "rw")) { f.seek(10); f.write(0x55); f.write(0xAA); }
        try { DownloadCore.fetch(s, "/p", dir, "h.flac", control(no), 60000); check(false, "a damaged partial is caught"); }
        catch (DownloadCore.ShaMismatch e) { check(!new java.io.File(dir, "h.flac").exists(), "damaged partial never placed"); }
        // refusals and cancel
        try { DownloadCore.fetch((p, f, i) -> { DownloadCore.Reply x = new DownloadCore.Reply(); x.status = 404; x.body = new ByteArrayInputStream(new byte[0]); return x; }, "/p", dir, "i.flac", control(no), 1000); check(false, "404"); }
        catch (DownloadCore.Refused e) { check(e.status == 404, "a 404 is a refusal"); }
        AtomicBoolean stop = new AtomicBoolean(true);
        try { DownloadCore.fetch(new FakeServer(file), "/p", dir, "j.flac", control(stop), 1000); check(false, "cancel"); }
        catch (DownloadCore.Cancelled e) { check(!new java.io.File(dir, "j.flac").exists(), "cancelled: nothing placed"); }
        // the number of 202 rounds is bounded by the wait, not by a count: 250 of them (over the former 200) still end well
        s = new FakeServer(file); s.pending202 = 250;
        r = DownloadCore.fetch(s, "/p", dir, "k.flac", control(no), 15 * 60_000L);
        check(s.calls == 251 && r.bytes == file.length, "a long conversion is waited for (" + s.calls + " calls)");
        // 503 no_ffmpeg / sacd_unsupported will not change: refused at once, with the reason; another 503 is waited through
        for (final String why : new String[] { "no_ffmpeg", "sacd_unsupported" }) {
            final int[] n = { 0 };
            try {
                DownloadCore.fetch((p, f, i) -> { n[0]++; DownloadCore.Reply x = new DownloadCore.Reply(); x.status = 503; x.error = "{\"error\": \"" + why + "\"}"; x.body = new ByteArrayInputStream(new byte[0]); return x; }, "/p", dir, "l.flac", control(no), 15 * 60_000L);
                check(false, "503 " + why);
            } catch (DownloadCore.Refused e) { check(e.status == 503 && e.reason.equals(why) && n[0] == 1, "503 " + why + " is permanent, no retry (" + n[0] + " calls)"); }
        }
        final FakeServer busy = new FakeServer(file);
        r = DownloadCore.fetch((p, f, i) -> { if (busy.calls++ < 2) { DownloadCore.Reply x = new DownloadCore.Reply(); x.status = 503; x.error = "{\"error\":\"busy\"}"; x.body = new ByteArrayInputStream(new byte[0]); return x; } busy.calls--; return busy.get(p, f, i); }, "/p", dir, "m.flac", control(no), 60000);
        check(r.bytes == file.length, "a plain 503 is waited through");
        // starting over after 416 is bounded
        final int[] k416 = { 0 };
        try {
            DownloadCore.fetch((p, f, i) -> { k416[0]++; DownloadCore.Reply x = new DownloadCore.Reply(); x.status = 416; x.body = new ByteArrayInputStream(new byte[0]); return x; }, "/p", dir, "n.flac", control(no), 1000);
        } catch (DownloadCore.Refused e) { check(k416[0] == 1, "416 with nothing held is a refusal"); }
        for (java.io.File f : dir.listFiles()) f.delete();
        dir.delete();
    }

    // ---- the worker's loop

    static final class FakeHost implements DrainCore.Host {
        final java.util.ArrayList<String> queue = new java.util.ArrayList<>(), ran = new java.util.ArrayList<>();
        boolean cancel; int cleared, waited, finishedN;
        java.util.function.Consumer<FakeHost> onStep, onFinished;
        java.util.function.Predicate<String> waits = x -> false;
        public boolean empty() { return queue.isEmpty(); }
        public boolean cancelled() { return cancel; }
        public void clearCancel() { cancel = false; cleared++; }
        public boolean step() {
            String j = queue.get(0);
            ran.add(j);
            if (onStep != null) onStep.accept(this);
            if (waits.test(j)) return false;
            queue.remove(j);
            return true;
        }
        public void finished() { finishedN++; if (onFinished != null) { java.util.function.Consumer<FakeHost> c = onFinished; onFinished = null; c.accept(this); } }
        public void waiting() { waited++; }
    }

    static void drain() {
        // the lost wake-up: a job queued after the loop saw the queue empty but before the flag was let go is still run
        AtomicBoolean running = new AtomicBoolean();
        FakeHost h = new FakeHost();
        h.queue.add("A");
        h.onFinished = x -> x.queue.add("B");                      // arrives while the worker is leaving (start() saw "running" and did nothing)
        DrainCore.drain(running, null, h);
        check(h.ran.equals(Arrays.asList("A", "B")) && h.queue.isEmpty() && !running.get(), "a job queued while the worker leaves is not lost (" + h.ran + ")");
        // the current album removed (cancel) with others still queued: the rest goes on, the cancel is cleared
        h = new FakeHost();
        h.queue.addAll(Arrays.asList("A", "B", "C"));
        h.onStep = x -> { if (x.ran.size() == 1) x.cancel = true; };
        DrainCore.drain(running, null, h);
        check(h.ran.equals(Arrays.asList("A", "B", "C")) && h.cleared == 2 && !h.cancel && h.queue.isEmpty(), "a cancelled job does not strand the queue (" + h.ran + ", cleared " + h.cleared + ")");
        // cancel with an emptied queue (cancel all): nothing restarts
        h = new FakeHost();
        h.queue.addAll(Arrays.asList("A", "B"));
        h.onStep = x -> { x.queue.clear(); x.cancel = true; };
        DrainCore.drain(running, null, h);
        check(h.ran.equals(Arrays.asList("A")) && h.cleared == 1, "cancel all stops the worker");
        // a job that waits (Wi-Fi): the worker stops, says so once, does not spin
        h = new FakeHost();
        h.queue.addAll(Arrays.asList("A", "B"));
        h.waits = j -> j.equals("A");
        DrainCore.drain(running, null, h);
        check(h.ran.equals(Arrays.asList("A")) && h.waited == 1 && h.queue.size() == 2 && !running.get(), "a waiting job ends the worker once and stays queued (" + h.ran + ")");
        // stopped by the system's job: it stays queued, no restart
        h = new FakeHost();
        h.queue.addAll(Arrays.asList("A", "B"));
        final AtomicBoolean stopFlag = new AtomicBoolean();
        h.onStep = x -> stopFlag.set(true);
        DrainCore.drain(running, () -> stopFlag.get(), h);
        check(h.ran.equals(Arrays.asList("A")) && h.waited == 0 && h.queue.size() == 1, "a stopped worker leaves the rest queued");
        // one worker at a time
        running.set(true);
        h = new FakeHost();
        h.queue.add("A");
        DrainCore.drain(running, null, h);
        check(h.ran.isEmpty() && h.finishedN == 0 && running.get(), "a second worker does nothing");
        running.set(false);
    }

    // ---- the offline store's rules: the limit, smart budget and eviction

    static OfflinePolicy.Track tr(String album, String key, String origin, long bytes, long at) { return new OfflinePolicy.Track(album, key, "cd", origin, bytes, at); }

    static void offlinePolicy() {
        long MB = 1 << 20, DAY = 86400_000L, now = 100 * DAY;
        check(OfflinePolicy.fits(100 * MB, 60 * MB, 40 * MB) && !OfflinePolicy.fits(100 * MB, 60 * MB, 40 * MB + 1) && !OfflinePolicy.fits(0, 0, 1), "the storage limit is respected to the byte");
        check(OfflinePolicy.defaultLimit(100L << 30) == 8L << 30 && OfflinePolicy.defaultLimit(8L << 30) == 2L << 30 && OfflinePolicy.defaultLimit(0) == 256 * MB, "default limit: 8 GB or a quarter of the free space");
        check(OfflinePolicy.smartBudget(1000, 300, 0) == 700 && OfflinePolicy.smartBudget(1000, 300, 500) == 500 && OfflinePolicy.smartBudget(1000, 1200, 0) == 0, "smart budget = limit - manual, or a lower smart limit");
        java.util.List<OfflinePolicy.Track> held = new java.util.ArrayList<>(Arrays.asList(
                tr("m1", "f:1", "manual", 100 * MB, 1 * DAY), tr("m1", "f:2", "manual", 100 * MB, 1 * DAY),          // manual, oldest of all
                tr("s1", "f:1", "smart", 50 * MB, 10 * DAY), tr("s2", "f:1", "smart", 50 * MB, 20 * DAY),
                tr("s3", "f:1", "smart", 50 * MB, 30 * DAY), tr("s3", "f:2", "smart", 50 * MB, 30 * DAY)));
        java.util.Map<String, Long> played = new java.util.HashMap<>();
        // a manual download that does not fit evicts the oldest unprotected smart albums first
        {
            java.util.Map<String, Long> pl = new java.util.HashMap<>();
            java.util.List<OfflinePolicy.Track> t0 = new java.util.ArrayList<>(held);                   // 200 manual + 200 smart = 400 MB
            check(OfflinePolicy.evictFor(t0, pl, now, 500 * MB, 100 * MB, "x").isEmpty(), "fits already: nothing evicted");
            check(OfflinePolicy.evictFor(t0, pl, now, 500 * MB, 150 * MB, "x").equals(Arrays.asList("s1")), "one smart album is enough: the oldest");
            check(OfflinePolicy.evictFor(t0, pl, now, 500 * MB, 200 * MB, "x").equals(Arrays.asList("s1", "s2")), "two when needed, oldest first");
            pl.put("s1", now - 1 * DAY);
            check(OfflinePolicy.evictFor(t0, pl, now, 500 * MB, 150 * MB, "x").equals(Arrays.asList("s2")), "an album played this week is skipped");
            check(OfflinePolicy.evictFor(t0, pl, now, 500 * MB, 150 * MB, "s2").equals(Arrays.asList("s3")), "never the album being downloaded");
            check(OfflinePolicy.evictFor(t0, pl, now, 300 * MB, 150 * MB, "x").isEmpty(), "would not fit even then (manual holds 200 of 300): nothing is evicted for nothing");
            check(OfflinePolicy.evictFor(t0, pl, now, 0, 1, "x").isEmpty(), "limit 0: nothing");
        }
        // nothing wanted any more: every smart album goes, oldest first, the manual ones stay
        OfflinePolicy.Plan p = OfflinePolicy.plan(new java.util.ArrayList<>(), held, played, now, 1000 * MB, 100L << 30, 0);
        check(p.evict.equals(Arrays.asList("s1", "s2", "s3")), "smart albums that left the list go, oldest first (" + p.evict + ")");
        check(!p.evict.contains("m1"), "a manual album is never evicted");
        check(OfflinePolicy.evicted(held, p.evict).size() == 4, "only smart tracks are removed");
        // a manual track in an album with smart ones: only the smart one goes
        held.add(tr("s1", "f:2", "manual", 10 * MB, 10 * DAY));
        check(OfflinePolicy.evicted(held, Arrays.asList("s1")).size() == 1 && !OfflinePolicy.evicted(held, Arrays.asList("s1")).get(0).key.equals("f:2"), "a manual track of a smart album stays");
        held.remove(held.size() - 1);
        // a recently played album is protected
        played.put("s1", now - 2 * DAY);
        p = OfflinePolicy.plan(new java.util.ArrayList<>(), held, played, now, 1000 * MB, 100L << 30, 0);
        check(p.evict.equals(Arrays.asList("s2", "s3")), "an album played this week is kept (" + p.evict + ")");
        played.put("s1", now - 8 * DAY);
        // still wanted: kept; over budget: the oldest unprotected goes even so
        java.util.List<OfflinePolicy.Wanted> want = Arrays.asList(new OfflinePolicy.Wanted("s1", 50 * MB), new OfflinePolicy.Wanted("s2", 50 * MB), new OfflinePolicy.Wanted("s3", 100 * MB));
        p = OfflinePolicy.plan(want, held, played, now, 1000 * MB, 100L << 30, 0);
        check(p.evict.isEmpty() && p.download.isEmpty(), "everything wanted and held: nothing to do");
        p = OfflinePolicy.plan(want, held, played, now, 100 * MB, 100L << 30, 0);
        check(p.evict.equals(Arrays.asList("s1", "s2")) && p.keptSmartBytes == 100 * MB, "a budget that shrank evicts the oldest smart albums (" + p.evict + " kept " + p.keptSmartBytes / MB + ")");
        // downloads: in list order, only what fits in the budget and in the free space
        java.util.List<OfflinePolicy.Wanted> list = Arrays.asList(new OfflinePolicy.Wanted("n1", 400 * MB), new OfflinePolicy.Wanted("n2", 700 * MB),
                new OfflinePolicy.Wanted("m1", 200 * MB), new OfflinePolicy.Wanted("n3", 300 * MB), new OfflinePolicy.Wanted("n4", 100 * MB));
        p = OfflinePolicy.plan(list, new java.util.ArrayList<>(Arrays.asList(tr("m1", "f:1", "manual", 200 * MB, DAY))), played, now, 900 * MB, 100L << 30, 0);
        check(p.download.equals(Arrays.asList("n1", "n3", "n4")) && p.downloadBytes == 800 * MB && p.downloadBytes <= 900 * MB, "downloads fit the budget; an album that does not fit is skipped, a later one may go (" + p.download + ")");
        p = OfflinePolicy.plan(list, new java.util.ArrayList<>(), played, now, 5000 * MB, 600 * MB, 100 * MB);
        check(p.downloadBytes <= 500 * MB && p.download.equals(Arrays.asList("n1", "n4")), "the free space (less a reserve) limits too (" + p.download + ")");
        // keep: smart becomes manual and is no longer evicted
        check(OfflinePolicy.keep(held, "s3") == 2 && OfflinePolicy.find(held, "s3", "f:2") != null && !OfflinePolicy.find(held, "s3", "f:2").smart(), "keep turns smart tracks into manual ones");
        p = OfflinePolicy.plan(new java.util.ArrayList<>(), held, played, now, 1000 * MB, 100L << 30, 0);
        check(!p.evict.contains("s3"), "a kept album is not evicted");
        // the whole accounting: what manual + smart use never goes over the limit when downloads follow the plan
        long limit = 1000 * MB, manual = OfflinePolicy.totalOf(held, false), smartNow = OfflinePolicy.totalOf(held, true);
        p = OfflinePolicy.plan(list, held, played, now, OfflinePolicy.smartBudget(limit, manual, 0), 100L << 30, 0);
        long after = OfflinePolicy.total(held) - OfflinePolicy.total(OfflinePolicy.evicted(held, p.evict)) + p.downloadBytes;
        check(after <= limit, "manual + smart after a run stay under the limit (" + after / MB + " MB)");
    }

    // ---- the phone queue's edits and the repeat modes

    static void queueOps() {
        java.util.List<String> q = new java.util.ArrayList<>(Arrays.asList("a", "b", "c", "d"));
        int idx = 1;                                                       // playing "b"
        idx = QueueOps.insertNext(q, idx, Arrays.asList("x", "y"));
        check(q.equals(Arrays.asList("a", "b", "x", "y", "c", "d")) && idx == 1, "play next goes right after the playing item, in order");
        idx = QueueOps.append(q, idx, Arrays.asList("z"));
        check(q.get(q.size() - 1).equals("z") && idx == 1, "add to the queue goes last");
        java.util.List<String> empty = new java.util.ArrayList<>();
        check(QueueOps.insertNext(empty, 0, Arrays.asList("p")) == 0 && empty.equals(Arrays.asList("p")), "play next on an empty queue");
        check(QueueOps.remove(q, idx, 0) == 0 && q.get(0).equals("b"), "removing before the playing one shifts its index");
        check(QueueOps.remove(q, 0, 3) == 0 && !q.contains("c") , "removing after leaves it");
        check(QueueOps.remove(q, 0, 0) == -1, "removing the playing item says so");
        q = new java.util.ArrayList<>(Arrays.asList("a", "b", "c", "d", "e"));
        check(QueueOps.move(q, 2, 4, 0) == 3 && q.equals(Arrays.asList("e", "a", "b", "c", "d")), "moving one in front of the playing one shifts it");
        q = new java.util.ArrayList<>(Arrays.asList("a", "b", "c", "d", "e"));
        check(QueueOps.move(q, 2, 2, 4) == 4 && q.get(4).equals("c"), "moving the playing item follows it");
        q = new java.util.ArrayList<>(Arrays.asList("a", "b", "c", "d", "e"));
        check(QueueOps.move(q, 2, 0, 4) == 1, "moving one from before to after the playing one shifts it back");
        check(QueueOps.move(q, 2, 9, 0) == 2 && QueueOps.remove(q, 2, 99) == 2, "out-of-range edits change nothing");
        q = new java.util.ArrayList<>();
        for (int i = 0; i < 30; i++) q.add("t" + i);
        java.util.List<String> before = new java.util.ArrayList<>(q);
        QueueOps.shuffleRest(q, 4, new Random(7));
        check(q.subList(0, 5).equals(before.subList(0, 5)) && !q.subList(5, 30).equals(before.subList(5, 30)) && new java.util.HashSet<>(q).equals(new java.util.HashSet<>(before)), "shuffle keeps what played and the playing item, mixes the rest");
        check(QueueOps.next(3, 0, QueueOps.OFF, true) == 1 && QueueOps.next(3, 2, QueueOps.OFF, true) == -1, "no repeat: on, then the end");
        check(QueueOps.next(3, 2, QueueOps.ALL, true) == 0 && QueueOps.next(3, 2, QueueOps.ALL, false) == 0, "repeat all wraps");
        check(QueueOps.next(3, 1, QueueOps.ONE, true) == 1 && QueueOps.next(3, 1, QueueOps.ONE, false) == 2 && QueueOps.next(3, 2, QueueOps.ONE, false) == 0, "repeat one: again when it ends, next still moves on");
        check(QueueOps.next(0, 0, QueueOps.ALL, true) == -1 && QueueOps.repeatFrom("all") == QueueOps.ALL && QueueOps.repeatFrom("x") == QueueOps.OFF && QueueOps.repeatName(QueueOps.ONE).equals("one"), "repeat names");
    }

    // ---- an update over version 1.0.4 (code 8): the state it wrote, read by this code

    static java.util.Map<String, Object> code8Prefs() {
        java.util.Map<String, Object> m = new java.util.HashMap<>();             // what RemoteClient.pair of code 8 stored: no "revoked" flag at all
        m.put("cert", "MIIB"); m.put("pin", "ab12"); m.put("lan", "192.168.1.20:8101"); m.put("wan", "home.example.net:8101"); m.put("wan6", "[2001:db8::1]:8101");
        m.put("deviceId", "dev1"); m.put("name", "Phone"); m.put("keyAlias", "oppo-music-remote-device-1");
        return m;
    }

    static void upgrade() {
        Startup.Pairing p = Startup.pairing(code8Prefs(), "http://192.168.1.20:8098", true);
        check(p.state == PairingState.PAIRED && !p.revoked && "192.168.1.20:8101".equals(p.lan) && !p.completed, "update: a pairing of code 8 is paired, not revoked, address kept");
        // the same away from home (no hello answers): the page is loaded through the paired connection, never nothing
        Startup.Plan away = Startup.plan(true, true, false, p.revoked, false);
        check("remote".equals(away.target) && away.loads && !away.revokedPage, "update: 4G with a code 8 pairing loads the remote page");
        Startup.Plan home = Startup.plan(true, true, true, p.revoked, true);
        check("home".equals(home.target) && home.loads, "update: home Wi-Fi loads the home page");
        // a record of an older build without a home address: completed from the configured server and the port of the Internet address
        java.util.Map<String, Object> old = code8Prefs();
        old.remove("lan");
        Startup.Pairing q = Startup.pairing(old, "http://192.168.1.20:8098", true);
        check(q.state == PairingState.PAIRED && q.completed && "192.168.1.20:8101".equals(q.lan), "update: a record without a home address is completed, not lost");
        // the key gone: incomplete, never paired, never cleared
        check(Startup.pairing(code8Prefs(), "http://x:8098", false).state == PairingState.INCOMPLETE, "update: a missing key is an incomplete pairing");
        // junk of another type in a value does not throw
        java.util.Map<String, Object> junk = code8Prefs();
        junk.put("revoked", "yes"); junk.put("lan", 5);
        Startup.Pairing j = Startup.pairing(junk, "http://192.168.1.20:8098", true);
        check(!j.revoked && j.state == PairingState.PAIRED, "update: a value of the wrong type counts as absent");
        java.util.Map<String, Object> rv = code8Prefs();
        rv.put("revoked", Boolean.TRUE);
        Startup.Pairing r = Startup.pairing(rv, null, true);
        Startup.Plan rp = Startup.plan(true, true, false, r.revoked, false);
        check(r.revoked && rp.revokedPage && rp.loads && "remote".equals(rp.target), "revoked away: the native page");
        // every combination loads something
        boolean all = true;
        for (int bits = 0; bits < 32; bits++)
            all &= Startup.plan((bits & 1) != 0, (bits & 2) != 0, (bits & 4) != 0, (bits & 8) != 0, (bits & 16) != 0).loads;
        check(all, "no mode decision loads nothing");
        // the watchdog
        check(!Startup.overdue(0, 0, 100000, 20000), "watchdog: nothing asked, nothing overdue");
        check(Startup.overdue(1000, 0, 21000, 20000) && !Startup.overdue(1000, 0, 20999, 20000), "watchdog: nothing shown 20 s after the ask");
        check(!Startup.overdue(1000, 5000, 90000, 20000) && Startup.overdue(1000, 500, 21000, 20000), "watchdog: a page shown after the ask stands it down");
        // the diagnostic is clipped and tidy
        String big = DiagLog.compose("hdr\n", "trace", java.util.Collections.nCopies(500, "event line that is fairly long to fill"), DiagLog.MAX_BYTES);
        check(DiagLog.bytes(big) <= DiagLog.MAX_BYTES && big.startsWith("hdr"), "diagnostic report stays under the server's limit");
    }

    // ---- the app never sits on a blank screen: dead addresses, slow servers, network changes

    static void startupStalls() throws Exception {
        // lanPossible: mobile data alone cannot reach the home address; unknown transports are tried
        check(!Startup.lanPossible(true, false, false, false) && Startup.lanPossible(true, true, false, false) && Startup.lanPossible(true, false, true, false)
                && Startup.lanPossible(true, false, false, true) && Startup.lanPossible(false, false, false, false), "lan is tried on Wi-Fi, Ethernet, VPN and when unknown, not on mobile data");
        // the home decision on Wi-Fi: 4 s, one retry while there is time, back-off 30/60/120 s, only in front on remote with Wi-Fi
        check(Startup.lanHelloBudget(0, 0) == 4000 && Startup.lanHelloBudget(1, 4100) == 4000 && Startup.lanHelloBudget(1, 6000) == 0 && Startup.lanHelloBudget(2, 0) == 0,
                "lan hello: 4 s, always a second try when the first ended early, never a third");
        check(Startup.lanRecheckDelayMs(0) == 30000 && Startup.lanRecheckDelayMs(1) == 60000 && Startup.lanRecheckDelayMs(2) == 120000 && Startup.lanRecheckDelayMs(9) == 120000,
                "lan re-check: 30 s then 60 s then 120 s");
        check(Startup.lanRecheckDue(true, "remote", true, false) && !Startup.lanRecheckDue(false, "remote", true, false) && !Startup.lanRecheckDue(true, "home", true, false)
                && !Startup.lanRecheckDue(true, "remote", false, false) && !Startup.lanRecheckDue(true, "remote", true, true), "lan re-check only in front, remote, on Wi-Fi, no check running");
        // the stall decision
        String R = "remote", H = "home";
        check(Startup.stall(0, 0, 99999, R, true, true, false) == Startup.STALL_NONE, "stall: nothing asked");
        check(Startup.stall(1000, 2000, 99999, R, true, true, false) == Startup.STALL_NONE, "stall: a page on the screen");
        check(Startup.stall(1000, 0, 5999, R, true, true, false) == Startup.STALL_NONE && Startup.stall(1000, 0, 6000, R, true, true, false) == Startup.STALL_OFFLINE,
                "stall: both dead with a copy: the copy after 5 s, never the problem page");
        check(Startup.stall(1000, 0, 7000, R, true, true, true) == Startup.STALL_NONE && Startup.stall(1000, 0, 21000, R, true, true, true) == Startup.STALL_PROBLEM,
                "stall: the copy was asked for and still nothing at 20 s: the problem page");
        check(Startup.stall(1000, 0, 7000, R, true, false, false) == Startup.STALL_NONE && Startup.stall(1000, 0, 21000, R, true, false, false) == Startup.STALL_PROBLEM,
                "stall: both dead without a copy: the problem page at 20 s, not before");
        check(Startup.stall(1000, 0, 21000, R, false, false, false) == Startup.STALL_PROBLEM && Startup.stall(1000, 0, 7000, R, false, true, false) == Startup.STALL_NONE,
                "stall: not paired: a copy means nothing");
        check(Startup.stall(1000, 0, 7000, H, true, true, false) == Startup.STALL_TO_REMOTE && Startup.stall(1000, 0, 6999, H, true, true, false) == Startup.STALL_NONE
                && Startup.stall(1000, 0, 7000, H, false, true, false) == Startup.STALL_NONE, "stall: home page not coming at the edge of the Wi-Fi: remote mode after 6 s (paired only)");
        check(Startup.pageCopyDue(true, "home", 0, 5, 120000) && !Startup.pageCopyDue(true, "home", 1000, 50000, 120000) && Startup.pageCopyDue(true, "home", 1000, 130000, 120000)
                && !Startup.pageCopyDue(false, "home", 0, 5, 120000) && !Startup.pageCopyDue(true, "remote", 0, 5, 120000), "at home the page copy is renewed in the background, spaced, only when paired");
        check(Startup.keepPageOffline(false, "home", "remote", false, true, false, false) && !Startup.keepPageOffline(false, "home", "remote", false, true, false, true)
                && !Startup.keepPageOffline(false, "home", "remote", true, true, false, false) && !Startup.keepPageOffline(true, "home", "remote", false, true, false, false)
                && !Startup.keepPageOffline(false, "remote", "remote", false, true, false, false) && !Startup.keepPageOffline(false, "home", "remote", false, false, false, false)
                && !Startup.keepPageOffline(false, "home", "remote", false, true, true, false), "airplane mode, home page shown, no copy: the page stays; with a copy the offline view replaces it");
        check(!Startup.reloadDue(10000, 11000, 3000) && Startup.reloadDue(10000, 13000, 3000) && Startup.reloadDue(0, 1, 3000), "recovery reloads are spaced");

        ExecutorService pool = Executors.newCachedThreadPool();
        Endpoints e = new Endpoints("192.0.2.10:8101", "203.0.113.5:8101", null);

        // dead LAN (a timeout, as from mobile data) + live WAN: WAN wins after the head start, nothing waits for the LAN timeout
        final java.util.Map<String, String> seen = new java.util.concurrent.ConcurrentHashMap<>();
        long t0 = System.nanoTime();
        String w = Endpoints.race(e.order(null), 300, 5000, pool, ep -> {
            if (ep.startsWith("192.")) { Thread.sleep(3000); throw new java.net.SocketTimeoutException("failed to connect"); }
            Thread.sleep(80); return true;
        }, (ep, ok, ms, err) -> seen.put(ep, (ok ? "ok " : "fail ") + ms + " " + err));
        long ms = (System.nanoTime() - t0) / 1000000;
        check("203.0.113.5:8101".equals(w) && ms >= 290 && ms < 1500, "dead LAN, live WAN: WAN wins in " + ms + " ms");
        check(seen.get("203.0.113.5:8101") != null && seen.get("203.0.113.5:8101").startsWith("ok "), "the winner is reported with its time (" + seen.get("203.0.113.5:8101") + ")");
        check(seen.get("192.0.2.10:8101") != null && seen.get("192.0.2.10:8101").contains("cancelled"), "the LAN probe cut short is reported (" + seen.get("192.0.2.10:8101") + ")");

        // both dead: every address gets an error with a time; no winner within the limit
        seen.clear();
        t0 = System.nanoTime();
        w = Endpoints.race(e.order(null), 100, 800, pool, ep -> { if (ep.startsWith("192.")) throw new java.net.SocketTimeoutException("connect timed out"); Thread.sleep(5000); return true; },
                (ep, ok, m, err) -> seen.put(ep, (ok ? "ok " : "fail ") + m + " " + err));
        ms = (System.nanoTime() - t0) / 1000000;
        check(w == null && ms < 1500, "both dead: no winner in " + ms + " ms");
        check(seen.size() == 2 && seen.get("192.0.2.10:8101").contains("SocketTimeoutException") && seen.get("203.0.113.5:8101").contains("cancelled"),
                "both dead: an error per address (" + seen + ")");

        // network change mid-race: the old network's winner is forgotten, the next choice races again and finds the other address
        Endpoints.Chooser ch = new Endpoints.Chooser();
        ch.set(e);
        final AtomicBoolean wifi = new AtomicBoolean(true);
        Endpoints.Prober p = ep -> { Thread.sleep(20); return wifi.get() ? ep.startsWith("192.") : ep.startsWith("203."); };
        check("192.0.2.10:8101".equals(ch.choose(pool, p, 3000)) && "192.0.2.10:8101".equals(ch.current()), "on Wi-Fi the LAN wins");
        wifi.set(false);
        ch.networkChanged();
        check(ch.current() == null && "203.0.113.5:8101".equals(ch.choose(pool, p, 3000)), "after the network change the WAN is found at once");

        // Budget: the server answers in time -> its answer; slow -> timed out at the budget, the late answer triggers onLate (switch to connected)
        final AtomicInteger timeouts = new AtomicInteger(), lates = new AtomicInteger();
        Budget.Outcome<String> o = Budget.call(pool, () -> { Thread.sleep(50); return "live"; }, 1000, v -> true, timeouts::incrementAndGet, lates::incrementAndGet);
        check(!o.timedOut && "live".equals(o.value) && timeouts.get() == 0, "budget: an answer in time is used");
        final java.util.concurrent.CountDownLatch late = new java.util.concurrent.CountDownLatch(1);
        t0 = System.nanoTime();
        o = Budget.call(pool, () -> { Thread.sleep(700); return "live"; }, 150, v -> true, timeouts::incrementAndGet, () -> { lates.incrementAndGet(); late.countDown(); });
        ms = (System.nanoTime() - t0) / 1000000;
        check(o.timedOut && o.value == null && ms < 500 && timeouts.get() == 1 && lates.get() == 0, "budget: slow server: the copy is shown after the budget (" + ms + " ms)");
        check(late.await(3, java.util.concurrent.TimeUnit.SECONDS) && lates.get() == 1, "budget: the server answers after the offline page: switch to connected, once");
        // a late failure or a stale answer does not switch
        lates.set(0);
        o = Budget.call(pool, () -> { Thread.sleep(300); return null; }, 50, v -> true, null, lates::incrementAndGet);
        Thread.sleep(600);
        check(o.timedOut && lates.get() == 0, "budget: a late failure does not switch");
        o = Budget.call(pool, () -> { throw new IOException("down"); }, 500, v -> true, timeouts::incrementAndGet, lates::incrementAndGet);
        check(!o.timedOut && o.value == null, "budget: a failure within the budget is not a timeout");
        pool.shutdownNow();
    }

    static void refusals() {
        check("station_refused".equals(RadioQueue.errorOf("{\"error\": \"station_refused\", \"status\": 403}")) && RadioQueue.errorOf("<html>").isEmpty() && RadioQueue.errorOf(null).isEmpty(), "relay error id from a body");
        check("AAC 320".equals(RadioQueue.altOf("{\"error\":\"station_refused\",\"alt\":\"AAC 320\"}")) && RadioQueue.altOf("{}").isEmpty(), "lossy twin hint");
        check(RadioQueue.refusedWait(1) == 15000 && RadioQueue.refusedWait(2) == 30000 && RadioQueue.refusedWait(3) == -1 && RadioQueue.refusedWait(0) == -1, "refusals: 15 s, 30 s, then stop (3 tries)");
        check(RadioQueue.bufferingTimedOut(true, 0, 20000) && !RadioQueue.bufferingTimedOut(true, 0, 19999) && !RadioQueue.bufferingTimedOut(false, 0, 99999), "buffering ends as an error after 20 s");
        check(RadioQueue.liveFallbackDue(true, true, false, 0, 8000) && !RadioQueue.liveFallbackDue(true, true, false, 0, 7999) && !RadioQueue.liveFallbackDue(true, false, false, 0, 99999)
                && !RadioQueue.liveFallbackDue(true, true, true, 0, 99999) && !RadioQueue.liveFallbackDue(false, true, false, 0, 99999), "no sound for 8 s: the next live format, only when there is one");
        check("/r/v1/radio/stream/abc?q=cd&live=wav".equals(RadioQueue.relayPath("abc", "cd", "wav")) && "/r/v1/radio/stream/abc?q=cd&live=lossy".equals(RadioQueue.relayPath("abc", "cd", "lossy"))
                && "/r/v1/radio/stream/abc?q=cd".equals(RadioQueue.relayPath("abc", "cd")) && "/r/v1/radio/stream/abc?q=cd".equals(RadioQueue.relayPath("abc", "cd", "junk")), "relay path with live=wav / live=lossy");
        check(RadioQueue.lossyLevel("balanced") && RadioQueue.lossyLevel("bandwidth") && !RadioQueue.lossyLevel("cd"), "levels that are MP3 already");
        // the chain at a lossless level: FLAC, WAV, MP3 320; the phone's memory moves the start; a lossy level has one format only
        for (String lv : new String[] { "cd", "hires96", "orig" }) {
            check(RadioQueue.liveStart(lv, true, true).equals("") && RadioQueue.liveStart(lv, false, true).equals("wav") && RadioQueue.liveStart(lv, false, false).equals("lossy")
                    && RadioQueue.liveStart(lv, true, false).equals(""), "live start at " + lv + " is the first format not known to fail");
            check("wav".equals(RadioQueue.liveNext(lv, "")) && "lossy".equals(RadioQueue.liveNext(lv, "wav")) && RadioQueue.liveNext(lv, "lossy") == null, "live chain FLAC > WAV > MP3 at " + lv);
        }
        for (String lv : new String[] { "balanced", "bandwidth" }) {
            check(RadioQueue.liveStart(lv, false, false).equals("") && RadioQueue.liveNext(lv, "") == null && RadioQueue.liveFormat(lv, "wav").equals("mp3") && RadioQueue.liveFailed(lv, "lossy").isEmpty(), "a lossy level is MP3 and has nothing to fall back to: " + lv);
        }
        check(RadioQueue.liveFormat("cd", "").equals("flac") && RadioQueue.liveFormat("cd", "wav").equals("wav") && RadioQueue.liveFormat("orig", "lossy").equals("mp3"), "the format a live path delivers");
        check(RadioQueue.liveFailed("cd", "").isEmpty() && RadioQueue.liveFailed("cd", "wav").equals("flac") && RadioQueue.liveFailed("cd", "lossy").equals("flac,wav"), "the signal path names what was given up on");
    }

    static byte[] get(String url, int[] status, String[] ctype, int max) throws Exception {
        java.net.HttpURLConnection h = (java.net.HttpURLConnection) new java.net.URL(url).openConnection();
        h.setReadTimeout(10000);
        status[0] = h.getResponseCode();
        if (ctype != null) ctype[0] = h.getContentType();
        if (status[0] != 200) return new byte[0];
        java.io.ByteArrayOutputStream o = new java.io.ByteArrayOutputStream();
        InputStream in = h.getInputStream();
        byte[] b = new byte[8192];
        int n;
        while (o.size() < max && (n = in.read(b)) > 0) o.write(b, 0, n);
        return o.toByteArray();
    }

    /** A real Ogg Opus stream (made by ffmpeg) served as the player will get it: through the loopback address, as a live HTTP answer. */
    static void loopback() throws Exception {
        String ff = System.getenv("FFMPEG_FOR_TESTS");
        byte[] ogg = null;
        if (ff != null && new java.io.File(ff).canExecute()) {
            Process pr = new ProcessBuilder(ff, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3", "-ac", "2",
                    "-c:a", "libopus", "-b:a", "320k", "-page_duration", "100000", "-f", "ogg", "pipe:1").redirectErrorStream(false).start();
            ogg = readAll(pr.getInputStream());
            pr.waitFor();
        }
        if (ogg == null || ogg.length < 1000) { System.out.println("skipped: loopback with a real Ogg Opus (no FFMPEG_FOR_TESTS)"); return; }
        check(ogg[0] == 'O' && ogg[1] == 'g' && ogg[2] == 'g' && ogg[3] == 'S', "test stream is Ogg");
        // a live source: the bytes arrive in pieces with pauses, the end comes only at close
        final byte[] src = ogg;
        final java.util.concurrent.atomic.AtomicBoolean upClosed = new java.util.concurrent.atomic.AtomicBoolean();
        InputStream live = new InputStream() {
            int pos;
            @Override public int read() { throw new UnsupportedOperationException(); }
            @Override public int read(byte[] b, int off, int len) throws IOException {
                if (upClosed.get()) return -1;
                if (pos >= src.length) { try { Thread.sleep(50); } catch (InterruptedException e) { return -1; } return upClosed.get() ? -1 : 0; }
                int n = Math.min(Math.min(len, 1500), src.length - pos);
                System.arraycopy(src, pos, b, off, n);
                pos += n;
                if (pos % 4500 < 1500) try { Thread.sleep(2); } catch (InterruptedException e) { return -1; }
                return n;
            }
            @Override public void close() { upClosed.set(true); }
        };
        LiveLoopback lb = new LiveLoopback("audio/ogg", live);
        String url = lb.url();
        check(url.startsWith("http://127.0.0.1:") && url.matches(".*/[0-9a-f]{32}$"), "loopback address: 127.0.0.1, random port, unguessable path");
        int[] st = new int[1];
        get("http://127.0.0.1:" + lb.port() + "/guess", st, null, 10);
        check(st[0] == 404, "another path is refused");
        String[] ct = new String[1];
        byte[] got = get(url, st, ct, src.length);
        check(st[0] == 200 && "audio/ogg".equals(ct[0]), "the relay's Content-Type is passed through");
        check(got.length >= src.length && java.util.Arrays.equals(java.util.Arrays.copyOf(got, src.length), src), "every byte of the Ogg Opus stream arrives, in order");
        // the OpusHead is in the first page, as the player's sniffing needs it
        check(new String(got, 28, 8, "ISO-8859-1").equals("OpusHead"), "OpusHead follows the first Ogg page header");
        get(url, st, null, 10);
        check(st[0] == 503, "the one-time path serves one player only");
        lb.close();
        long t = System.currentTimeMillis();
        while (!upClosed.get() && System.currentTimeMillis() - t < 3000) Thread.sleep(20);
        check(upClosed.get(), "closing the loopback closes the upstream");
        boolean refused = false;
        try { new java.net.Socket("127.0.0.1", lb.port()).close(); } catch (IOException e) { refused = true; }
        check(refused, "closed: nothing listens any more");
    }

    static byte[] readAll(InputStream in) throws IOException {
        java.io.ByteArrayOutputStream o = new java.io.ByteArrayOutputStream();
        byte[] b = new byte[8192];
        int n;
        while ((n = in.read(b)) > 0) o.write(b, 0, n);
        return o.toByteArray();
    }

    // ---- the page's calls against the app's bridge: every OppoMusic.<name> the page uses is a @JavascriptInterface of MainActivity

    // ---- the on-air title of a station the phone plays itself (ICY metadata)
    static byte[] icyBlock(String text) {
        byte[] raw = text.getBytes(java.nio.charset.StandardCharsets.UTF_8);
        byte[] out = new byte[1 + (raw.length + 15) / 16 * 16];
        out[0] = (byte) ((raw.length + 15) / 16);
        System.arraycopy(raw, 0, out, 1, raw.length);
        return out;
    }

    static void icy() throws Exception {
        check(IcyTitle.parse("StreamTitle='Miles Davis - So What';StreamUrl='';\0\0".getBytes("UTF-8")).equals("Miles Davis - So What"), "icy title");
        check(IcyTitle.parse("StreamTitle='Don't Stop - Queen';StreamUrl='x';".getBytes("UTF-8")).equals("Don't Stop - Queen"), "icy title with an apostrophe");
        check(IcyTitle.parse("StreamTitle='';".getBytes("UTF-8")).isEmpty() && IcyTitle.parse("StreamUrl='x';".getBytes("UTF-8")).isEmpty() && IcyTitle.parse(null).isEmpty(), "no title");
        check(IcyTitle.parse("StreamTitle='Caf\u00e9';".getBytes("ISO-8859-1")).equals("Caf\u00e9"), "icy title in Latin-1");
        check(IcyTitle.parse("StreamTitle='Caf\u00e9 \u00e0 Paris';".getBytes("UTF-8")).equals("Caf\u00e9 \u00e0 Paris"), "icy title in UTF-8");
        check(IcyTitle.parse(("StreamTitle='" + "x".repeat(500) + "';").getBytes("UTF-8")).length() == 200, "title capped");
        check(IcyTitle.parse("StreamTitle='cut".getBytes("UTF-8")).equals("cut"), "a cut block");
        java.io.ByteArrayOutputStream body = new java.io.ByteArrayOutputStream();
        body.write(new byte[512]); body.write(0);                                  // an empty block first: the next one is looked at
        body.write(new byte[512]); body.write(icyBlock("StreamTitle='Bill Evans - Waltz for Debby';"));
        check(IcyTitle.fromBody(new ByteArrayInputStream(body.toByteArray()), 512).equals("Bill Evans - Waltz for Debby"), "title from the body");
        check(IcyTitle.fromBody(new ByteArrayInputStream(new byte[300]), 512).isEmpty(), "a short body");
        check(IcyTitle.fromBody(new ByteArrayInputStream(new byte[10]), 0).isEmpty() && IcyTitle.fromBody(new ByteArrayInputStream(new byte[10]), 1 << 20).isEmpty(), "no interval, or too long");
        // by hand over a socket: an old SHOUTcast "ICY 200 OK" answer, a redirect, a station with no metadata, an error
        final java.net.ServerSocket srv = new java.net.ServerSocket(0, 5, java.net.InetAddress.getLoopbackAddress());
        final int port = srv.getLocalPort();
        final AtomicInteger asked = new AtomicInteger();
        final java.util.List<String> heard = new java.util.concurrent.CopyOnWriteArrayList<>();
        Thread t = new Thread(() -> {
            try {
                while (true) {
                    java.net.Socket c = srv.accept();
                    java.io.BufferedReader in = new java.io.BufferedReader(new java.io.InputStreamReader(c.getInputStream(), "ISO-8859-1"));
                    String req = in.readLine(), h;
                    StringBuilder all = new StringBuilder();
                    while ((h = in.readLine()) != null && !h.isEmpty()) all.append(h).append('\n');
                    asked.incrementAndGet();
                    heard.add(all.toString());
                    java.io.OutputStream out = c.getOutputStream();
                    String path = req.split(" ")[1];
                    if (path.equals("/icy")) {
                        out.write("ICY 200 OK\r\nicy-name: X\r\nicy-metaint: 256\r\n\r\n".getBytes("ISO-8859-1"));
                        out.write(new byte[256]); out.write(icyBlock("StreamTitle='On Air';"));
                        out.write(new byte[256]);
                    } else if (path.equals("/moved")) out.write(("HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:" + port + "/icy\r\n\r\n").getBytes("ISO-8859-1"));
                    else if (path.equals("/plain")) { out.write("HTTP/1.0 200 OK\r\nContent-Type: audio/mpeg\r\n\r\n".getBytes("ISO-8859-1")); out.write(new byte[2000]); }
                    else out.write("HTTP/1.0 403 Forbidden\r\n\r\n".getBytes("ISO-8859-1"));
                    out.flush();
                    c.close();
                }
            } catch (IOException e) { /* closed */ }
        });
        t.setDaemon(true);
        t.start();
        String base = "http://127.0.0.1:" + port;
        check(IcyTitle.fetch(base + "/icy", 3000).equals("On Air"), "title fetched from an ICY 200 answer");
        check(heard.get(0).toLowerCase().contains("icy-metadata: 1"), "the request asks for metadata");
        check(IcyTitle.fetch(base + "/moved", 3000).equals("On Air"), "a redirect is followed");
        check(IcyTitle.fetch(base + "/plain", 3000).isEmpty(), "a station with no metadata has no title");
        check(IcyTitle.fetch(base + "/nope", 3000).isEmpty(), "an error answer has no title");
        check(IcyTitle.fetch("file:///etc/passwd", 1000).isEmpty() && IcyTitle.fetch("http://", 1000).isEmpty() && IcyTitle.fetch("ftp://x/y", 1000).isEmpty(), "only http(s)");
        srv.close();
        check(IcyTitle.fetch(base + "/icy", 1000).isEmpty(), "a station that does not answer has no title");
    }

    static void bridge() throws Exception {
        String page = new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("../../server/index.html")), java.nio.charset.StandardCharsets.UTF_8);
        String app = new String(java.nio.file.Files.readAllBytes(java.nio.file.Paths.get("../src/fr/cinema/oppo/usbmusic/MainActivity.java")), java.nio.charset.StandardCharsets.UTF_8);
        java.util.Set<String> declared = new java.util.TreeSet<>();
        java.util.regex.Matcher d = java.util.regex.Pattern.compile("@JavascriptInterface\\s+public\\s+[\\w.<>\\[\\]]+\\s+(\\w+)\\(").matcher(app);
        while (d.find()) declared.add(d.group(1));
        java.util.Set<String> used = new java.util.TreeSet<>();
        java.util.regex.Matcher u = java.util.regex.Pattern.compile("OppoMusic\\.(\\w+)\\(").matcher(page);
        while (u.find()) used.add(u.group(1));
        java.util.List<String> missing = new java.util.ArrayList<>(used);
        missing.removeAll(declared);
        check(missing.isEmpty(), "the page calls bridge methods the app does not have: " + missing);
        for (String m : new String[] { "queueAdd", "queueEdit", "localQueue", "download", "downloadRemove", "downloadKeep", "downloadState", "openDownloads", "appInfo", "playLocal", "localControl", "favorite" })
            check(declared.contains(m) && used.contains(m), "bridge " + m + " is declared by the app and used by the page");
        // the queue edits the page sends are the ones the app knows
        for (String op : new String[] { "remove", "move", "jump", "shuffle", "repeat" })
            check(app.contains("\"" + op + "\".equals(op)") && (page.contains("queueEdit('" + op + "'") || page.contains("edit('" + op + "'")), "queueEdit op " + op + " on both sides");
        check(app.contains("\"next\".equals(where)") && page.contains("rQueue('next'") && page.contains("rQueue('end'"), "queueAdd next / end on both sides");
    }

    static AutoTree.Album alb(String id, String artist, String title) { return new AutoTree.Album(id, title, artist); }

    static void autoCar() {
        // ids
        check(AutoTree.parse("root").kind == AutoTree.Kind.LIST && AutoTree.parse("radio/featured").kind == AutoTree.Kind.LIST && AutoTree.parse("library/artists").kind == AutoTree.Kind.LIST && AutoTree.parse("recent").kind == AutoTree.Kind.LIST, "auto: list ids");
        AutoTree.Node a = AutoTree.parse(AutoTree.album("0123456789ab"));
        check(a.kind == AutoTree.Kind.ALBUM && "0123456789ab".equals(a.album), "auto: album id");
        AutoTree.Node t = AutoTree.parse(AutoTree.track("0123456789ab", "d0:12"));
        check(t.kind == AutoTree.Kind.TRACK && "d0:12".equals(t.key) && "0123456789ab".equals(t.album), "auto: track id");
        check(AutoTree.parse("s/abc_DEF-1").kind == AutoTree.Kind.STATION && AutoTree.parse("s/abc_DEF-1").station.equals("abc_DEF-1"), "auto: station id");
        check(AutoTree.parse(AutoTree.section("radioFrance")).section.equals("radioFrance"), "auto: section id");
        check(AutoTree.parse("shuffle").kind == AutoTree.Kind.SHUFFLE && AutoTree.parse("notice").kind == AutoTree.Kind.NOTICE && AutoTree.parse("endless").kind == AutoTree.Kind.ENDLESS, "auto: shuffle, endless and notice");
        check(AutoTree.parse(AutoTree.albumShuffle("0123456789ab")).kind == AutoTree.Kind.ALBUM_SHUFFLE && AutoTree.parse(AutoTree.albumRadio("0123456789ab")).album.equals("0123456789ab")
                && AutoTree.parse(AutoTree.albumRadio("0123456789ab")).kind == AutoTree.Kind.ALBUM_RADIO, "auto: album shuffle and radio ids");
        check(AutoTree.parse(AutoTree.artist("0123456789ab")).artist.equals("0123456789ab") && AutoTree.parse(AutoTree.genre("jazz-blues")).genre.equals("jazz-blues") && AutoTree.parse("g/\u30b8\u30e3\u30ba").kind == AutoTree.Kind.GENRE, "auto: artist and genre ids");
        for (String bad : new String[] { null, "", "a/zz", "a/0123456789abc", "t/0123456789ab", "t/0123456789ab/x:1", "t/0123456789ab/f:1/x", "s/", "s/a b", "radio/featured/", "radio/featured/a/b", "../etc", "A/0123456789ab", "ar/zz", "g/", "g/Jazz", "g/a--b", "ash/zz", "arad/", "g/a/b" })
            check(AutoTree.parse(bad).kind == AutoTree.Kind.BAD, "auto: bad id " + bad);
        // the table: at most 4 tabs under the root, every folder parses, every parent exists, titles named
        check(AutoTree.children(AutoTree.ROOT).size() == 4, "auto: four root tabs");
        for (AutoTree.Def d : AutoTree.TABLE) {
            check(AutoTree.parse(d.id).kind == AutoTree.Kind.LIST, "auto: folder parses " + d.id);
            check(d.parent.equals(AutoTree.ROOT) || AutoTree.def(d.parent) != null, "auto: parent exists " + d.id);
            check(d.titleKey.startsWith("auto_") && (d.style == AutoTree.LIST || d.style == AutoTree.GRID), "auto: def fields " + d.id);
        }
        check(AutoTree.groups(AutoTree.HOME).size() == 3 && AutoTree.groups(AutoTree.HOME).get(0).id.equals("recent") && AutoTree.groups(AutoTree.HOME).get(2).id.equals("fav")
                && AutoTree.children(AutoTree.HOME).isEmpty(), "auto: home groups in order, no folder under Home");
        check(AutoTree.children(AutoTree.LIBRARY).size() == 4 && AutoTree.children(AutoTree.LIBRARY).get(0).id.equals("library/albums") && AutoTree.children(AutoTree.LIBRARY).get(3).id.equals("library/smart") && AutoTree.children(AutoTree.RADIO).get(0).id.equals("radio/featured"), "auto: library folders, Smart lists last, no playlists yet");
        check(AutoTree.def(AutoTree.LIB_SMART).titleKey.equals("auto_smart") && AutoTree.def(AutoTree.LIB_SMART).style == AutoTree.LIST, "auto: the Smart lists folder is a list titled auto_smart");
        // smart lists: ids, rows, and the members for the car
        check(AutoTree.parse(AutoTree.smartList("0123456789ab")).kind == AutoTree.Kind.SMART && AutoTree.parse("sl/0123456789ab").list.equals("0123456789ab") && AutoTree.parse("sl/xyz").kind == AutoTree.Kind.BAD && AutoTree.parse("sl/").kind == AutoTree.Kind.BAD, "auto: smart list ids");
        AutoTree.SmartList sl = new AutoTree.SmartList("0123456789ab", "Hi-Res", Arrays.asList("000000000001", "000000000002", "000000000003"), false, false, new java.util.ArrayList<Boolean>());
        AutoTree.Row slr = AutoTree.smartRow(sl, "3 albums", "000000000001");
        check(slr.mediaId.equals("sl/0123456789ab") && slr.title.equals("Hi-Res") && slr.subtitle.equals("3 albums") && slr.icon.equals("cover/000000000001") && slr.browsable && !slr.playable, "auto: a smart list is a folder row with its first cover");
        check(AutoTree.smartRow(new AutoTree.SmartList("0123456789ab", "", new java.util.ArrayList<String>(), false, false, new java.util.ArrayList<Boolean>()), "0 albums", "").icon.isEmpty(), "auto: an empty list has no cover");
        java.util.Set<String> heldIds = new java.util.HashSet<>(Arrays.asList("000000000002"));
        check(AutoTree.smartMembers(sl, heldIds, true).size() == 3, "auto: a list shows all its albums with the server");
        List<String> offlineIds = AutoTree.smartMembers(sl, heldIds, false);
        check(offlineIds.size() == 1 && offlineIds.get(0).equals("000000000002"), "auto: without the server only what the phone holds");
        AutoTree.SmartList dlYes = new AutoTree.SmartList("0123456789ab", "On phone", sl.albums, true, false, Arrays.asList(true));
        AutoTree.SmartList dlNo = new AutoTree.SmartList("0123456789ab", "Not on phone", sl.albums, true, false, Arrays.asList(false));
        AutoTree.SmartList dlAny = new AutoTree.SmartList("0123456789ab", "Either", sl.albums, true, true, Arrays.asList(true));
        check(AutoTree.smartMembers(dlYes, heldIds, true).equals(Arrays.asList("000000000002")) && AutoTree.smartMembers(dlNo, heldIds, true).equals(Arrays.asList("000000000001", "000000000003")) && AutoTree.smartMembers(dlAny, heldIds, true).size() == 3, "auto: a rule on what the phone holds is applied here (all), left alone for any");
        check(AutoTree.page(sl.albums, -1, 0).size() == 3 && AutoTree.window(250, -1, 0)[1] == 100, "auto: a list is capped like the others");
        check(AutoTree.GROUP_CAP == 20 && AutoTree.LIST_CAP == 100 && AutoTree.PAGE_CAP == 100, "auto: caps 20 per group, 100 per list");
        // rows
        AutoTree.Row r = AutoTree.albumRow(alb("0123456789ab", "Miles Davis", "Kind of Blue"));
        check(r.browsable && !r.playable && r.mediaId.equals("a/0123456789ab") && r.icon.equals("cover/0123456789ab") && r.subtitle.equals("Miles Davis"), "auto: album row");
        AutoTree.Row sr = AutoTree.stationRow(new AutoTree.Station("fip", "FIP", "FLAC", ""));
        check(!sr.browsable && sr.playable && sr.icon.isEmpty(), "auto: station row without logo");
        check(AutoTree.stationRow(new AutoTree.Station("fip", "FIP", "", "/r/v1/radio/logo/fip")).icon.equals("logo/fip"), "auto: station logo icon");
        check(AutoTree.trackRow("0123456789ab", "f:1", "", "x", 7).title.equals("7"), "auto: untitled track gets its number");
        // paging and caps
        check(java.util.Arrays.equals(AutoTree.window(250, -1, 0), new int[] { 0, 100 }), "auto: no paging = first 100");
        check(java.util.Arrays.equals(AutoTree.window(30, -1, 0), new int[] { 0, 30 }), "auto: short list whole");
        check(java.util.Arrays.equals(AutoTree.window(250, 1, 40), new int[] { 40, 80 }), "auto: page 1 of 40");
        check(java.util.Arrays.equals(AutoTree.window(250, 2, 40), new int[] { 80, 100 }), "auto: last page cut at the 100 cap");
        check(java.util.Arrays.equals(AutoTree.window(250, 0, 1000), new int[] { 0, 100 }), "auto: page size capped at 100");
        check(java.util.Arrays.equals(AutoTree.window(1000, 0, 100), new int[] { 0, 100 }), "auto: first page of 100");
        check(java.util.Arrays.equals(AutoTree.window(1000, 1, 100), new int[] { 100, 100 }), "auto: past the 100 cap is empty");
        check(java.util.Arrays.equals(AutoTree.window(0, 0, 10), new int[] { 0, 0 }), "auto: empty list");
        List<Integer> nums = new java.util.ArrayList<>();
        for (int i = 0; i < 700; i++) nums.add(i);
        check(AutoTree.page(nums, -1, 0).size() == 100 && AutoTree.page(nums, 0, 30).get(29) == 29 && AutoTree.page(nums, 6, 100).isEmpty(), "auto: page of a list");
        // lists
        List<AutoTree.Album> lib = Arrays.asList(alb("000000000001", "Zappa", "Hot Rats"), alb("000000000002", "abba", "Voyage"), alb("000000000003", "Abba", "Arrival"), alb("000000000004", "\u00c9dith Piaf", "La vie en rose"));
        List<AutoTree.Album> s = AutoTree.sorted(lib);
        check(s.get(0).title.equals("Arrival") && s.get(1).title.equals("Voyage") && s.get(2).artist.startsWith("\u00c9") && s.get(3).artist.equals("Zappa"), "auto: sorted by artist then title, accents folded");
        check(AutoTree.held(lib, new java.util.HashSet<>(Arrays.asList("000000000002", "000000000009"))).size() == 1, "auto: held filter");
        java.util.Map<String, AutoTree.Album> known = new java.util.HashMap<>();
        for (AutoTree.Album x : lib) known.put(x.id, x);
        List<AutoTree.Album> res = AutoTree.resolve(Arrays.asList("000000000003", "ffffffffffff", "000000000001", "000000000003"), known);
        check(res.size() == 2 && res.get(0).id.equals("000000000003") && res.get(1).id.equals("000000000001"), "auto: resolve keeps order, drops unknown and repeats");
        check(AutoTree.sectionKey("favorites").isEmpty() && AutoTree.sectionKey("genres").isEmpty() && AutoTree.sectionKey("hires").equals("hires") && AutoTree.sectionKey("a b").isEmpty(), "auto: radio section keys");
        // artists, genres
        List<AutoTree.Album> lg = Arrays.asList(new AutoTree.Album("000000000001", "Kind of Blue", "Miles Davis", "aaaaaaaaaaa1", "Jazz"), new AutoTree.Album("000000000002", "Sketches", "Miles Davis", "aaaaaaaaaaa1", "jazz"),
                new AutoTree.Album("000000000003", "Legend", "Bob Marley", "aaaaaaaaaaa2", "Reggae"), new AutoTree.Album("000000000004", "Misc", "Nobody", "", ""), new AutoTree.Album("000000000005", "Blues & Soul", "Ray", "aaaaaaaaaaa3", "Blues & Soul"));
        List<AutoTree.Artist> ars = AutoTree.artists(lg);
        check(ars.size() == 3 && ars.get(0).name.equals("Bob Marley") && ars.get(1).albums == 2 && ars.get(1).coverAlbum.equals("000000000001"), "auto: artists A-Z with counts, none without an id");
        List<AutoTree.Genre> gs = AutoTree.genres(lg);
        check(gs.size() == 3 && gs.get(0).slug.equals("blues-soul") && gs.get(1).slug.equals("jazz") && gs.get(1).albums == 2, "auto: genres folded and counted");
        check(AutoTree.slug("Jazz & Blues").equals("jazz-blues") && AutoTree.slug("").isEmpty() && AutoTree.slug("\u00c9lectro").equals("electro"), "auto: genre slug");
        check(AutoTree.ofArtist(lg, "aaaaaaaaaaa1").size() == 2 && AutoTree.ofArtist(lg, "aaaaaaaaaaa1").get(0).title.equals("Kind of Blue") && AutoTree.ofGenre(lg, "jazz").size() == 2 && AutoTree.ofGenre(lg, "nope").isEmpty(), "auto: albums of an artist and of a genre");
        check(AutoTree.artistRow(ars.get(0)).browsable && !AutoTree.artistRow(ars.get(0)).playable && AutoTree.genreRow(gs.get(0)).mediaId.equals("g/blues-soul"), "auto: artist and genre rows are folders");
        // problems
        check(AutoTree.problem(false, 0, true) == AutoTree.Problem.NOT_PAIRED, "auto: not paired, nothing held");
        check(AutoTree.problem(false, 3, true) == AutoTree.Problem.NONE, "auto: not paired but downloads");
        check(AutoTree.problem(true, 0, false) == AutoTree.Problem.UNREACHABLE, "auto: unreachable, nothing held");
        check(AutoTree.problem(true, 0, true) == AutoTree.Problem.NONE && AutoTree.problem(true, 2, false) == AutoTree.Problem.NONE, "auto: no problem when reachable or held");
        // callers
        String own = "fr.cinema.oppo.usbmusic";
        check(AutoCallers.allowed("com.google.android.projection.gearhead", 10150, new String[] { "com.google.android.projection.gearhead" }, own, 10200, 1000), "auto: Android Auto allowed");
        check(AutoCallers.allowed("com.android.systemui", 10020, new String[] { "com.android.systemui" }, own, 10200, 1000), "auto: system UI allowed");
        check(AutoCallers.allowed(own, 10200, new String[] { own }, own, 10200, 1000), "auto: the app itself allowed");
        check(AutoCallers.allowed("anything", 1000, new String[] { "anything" }, own, 10200, 1000), "auto: the system uid allowed");
        check(!AutoCallers.allowed("com.evil.app", 10300, new String[] { "com.evil.app" }, own, 10200, 1000), "auto: another app refused");
        check(!AutoCallers.allowed("com.google.android.projection.gearhead", 10300, new String[] { "com.evil.app" }, own, 10200, 1000), "auto: a claimed name that is not the uid's refused");
        check(!AutoCallers.allowed(own, 10300, new String[] { "com.evil.app" }, own, 10200, 1000), "auto: our name claimed by another uid refused");
        check(!AutoCallers.allowed(null, 10300, null, own, 10200, 1000), "auto: no name refused");
        check(AutoCallers.allowed("com.google.android.projection.gearhead", 10150, null, own, 10200, 1000), "auto: hidden uid packages left to the platform's check");
        // search
        List<AutoTree.Album> big = Arrays.asList(alb("000000000001", "Miles Davis", "Kind of Blue"), alb("000000000002", "Miles Davis", "Sketches of Spain"),
                alb("000000000003", "John Coltrane", "Blue Train"), alb("000000000004", "Various", "Blue"), alb("000000000005", "B\u00e9atrice", "Caf\u00e9 Blue Miles"));
        List<AutoTree.Album> h = AutoSearch.albums("kind of blue", big, null);
        check(h.size() == 1 && h.get(0).id.equals("000000000001"), "auto search: all words needed");
        h = AutoSearch.albums("blue", big, null);
        check(h.size() == 4 && h.get(0).id.equals("000000000004"), "auto search: exact title first");
        h = AutoSearch.albums("MILES  davis!", big, null);
        check(h.size() == 2 && h.get(0).id.equals("000000000001"), "auto search: case, spaces and punctuation ignored");
        check(AutoSearch.albums("beatrice cafe", big, null).size() == 1, "auto search: accents folded");
        check(AutoSearch.albums("  ", big, null).isEmpty() && AutoSearch.albums("zzz", big, null).isEmpty(), "auto search: empty and no match");
        h = AutoSearch.albums("blue", Arrays.asList(alb("000000000003", "John Coltrane", "Blue Train"), alb("000000000006", "Other", "Blue Train")), new java.util.HashSet<>(Arrays.asList("000000000006")));
        check(h.get(0).id.equals("000000000006"), "auto search: downloaded ahead on a tie");
        check(AutoSearch.artistGroup("miles davis", AutoSearch.albums("miles davis", big, null), 3).size() == 2, "auto search: artist group");
        check(AutoSearch.artistGroup("kind of blue", AutoSearch.albums("kind of blue", big, null), 3).size() == 1, "auto search: one album when no artist named");
        check(AutoSearch.artistGroup("miles", AutoSearch.albums("miles", big, null), 1).size() == 1, "auto search: group capped");
        check(AutoSearch.text("", "Miles Davis", null, "So What").equals("Miles Davis So What") && AutoSearch.text(" jazz ", "x", "y", "z").equals("jazz") && AutoSearch.text(null, null, null, null).isEmpty(), "auto search: text from query or focus");
        List<AutoTree.Station> sts = Arrays.asList(new AutoTree.Station("a", "FIP Jazz", "", ""), new AutoTree.Station("b", "FIP", "", ""), new AutoTree.Station("c", "France Inter", "", ""));
        List<AutoTree.Station> sh = AutoSearch.stations("fip", sts);
        check(sh.size() == 2 && sh.get(0).id.equals("b"), "auto search: station exact name first");
        List<AutoTree.Album> many = new java.util.ArrayList<>();
        for (int i = 0; i < 40; i++) many.add(alb(String.format("%012x", i), "Same", "Album " + i));
        check(AutoSearch.albums("same", many, null).size() == AutoSearch.MAX_HITS, "auto search: hits capped");
        // queue
        List<AutoQueue.Track> tr = Arrays.asList(new AutoQueue.Track("d0:1", "SACD", "", 0, false), new AutoQueue.Track("f:1", "One", "", 60, true), new AutoQueue.Track("f:2", "Two", "", 61, true), new AutoQueue.Track("bad", "Bad", "", 1, true));
        List<AutoQueue.Track> pl = AutoQueue.playable(tr);
        check(pl.size() == 2 && pl.get(0).key.equals("f:1"), "auto queue: only playable tracks with a valid key");
        check(AutoQueue.startIndex(pl, "f:2") == 1 && AutoQueue.startIndex(pl, "d0:1") == 0 && AutoQueue.startIndex(pl, null) == 0, "auto queue: start index");
        check(AutoQueue.useOwnFilesOnly(10, 10) && !AutoQueue.useOwnFilesOnly(4, 10) && !AutoQueue.useOwnFilesOnly(0, 0), "auto queue: own files only when the whole album is held");
        check(AutoQueue.emptyVoice(true, true, 5, true) == AutoQueue.Plan.RESUME_QUEUE, "auto voice: resume the queue");
        check(AutoQueue.emptyVoice(false, true, 5, true) == AutoQueue.Plan.LAST_PLAYED_ALBUM, "auto voice: last played album");
        check(AutoQueue.emptyVoice(false, false, 5, false) == AutoQueue.Plan.SHUFFLE_DOWNLOADED, "auto voice: downloaded shuffle");
        check(AutoQueue.emptyVoice(false, false, 0, true) == AutoQueue.Plan.SERVER_HISTORY && AutoQueue.emptyVoice(false, false, 0, false) == AutoQueue.Plan.NOTHING, "auto voice: server history, then nothing");
        check(java.util.Arrays.equals(AutoQueue.shown(0, 0), new int[] { 0, 0 }) && java.util.Arrays.equals(AutoQueue.shown(30, 0), new int[] { 0, 30 }), "auto queue: window of a short queue");
        check(java.util.Arrays.equals(AutoQueue.shown(500, 100), new int[] { 95, 145 }) && java.util.Arrays.equals(AutoQueue.shown(500, 499), new int[] { 494, 500 }), "auto queue: window around the current track");
        // the car's now-playing lines
        check(AutoLines.subtitle("Sting", "57th & 9th").equals("Sting \u2014 57th & 9th") && AutoLines.subtitle("Sting", "").equals("Sting") && AutoLines.subtitle("", "AM").equals("AM") && AutoLines.subtitle(null, null).isEmpty(), "auto lines: artist and album");
        check(AutoLines.subtitle("Same", "same").equals("Same"), "auto lines: not twice when artist and album are the same");
        check(AutoLines.quality("flac", 24, 96000).equals("FLAC 24/96") && AutoLines.quality("flac", 16, 44100).equals("FLAC 16/44.1") && AutoLines.quality("mp3", 0, 0).equals("MP3") && AutoLines.quality("", 24, 96000).isEmpty(), "auto lines: file quality");
        check(AutoLines.detail("FLAC 24/96", "Remote \u00b7 Wi-Fi").equals("FLAC 24/96 \u00b7 Remote \u00b7 Wi-Fi") && AutoLines.detail("", "Downloaded").equals("Downloaded") && AutoLines.detail("MP3", "").equals("MP3"), "auto lines: quality then source");
        check(AutoLines.withQuality("Sting \u2014 57th", "FLAC 24/96").equals("Sting \u2014 57th \u00b7 FLAC 24/96") && AutoLines.withQuality("Sting", "").equals("Sting") && AutoLines.withQuality("", "MP3").equals("MP3"), "auto lines: quality at the end of the subtitle");
    }
}
