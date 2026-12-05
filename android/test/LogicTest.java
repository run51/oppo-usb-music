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
        seek();
        seq();
        blocks();
        endpoints();
        evict();
        closing();
        pairing();
        diagLog();
        levels();
        System.out.println(ok + " checks passed, " + ko + " failed");
        System.exit(ko == 0 ? 0 : 1);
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
            "/api/cover/0123456789ab", "/fonts/inter.woff2", "/api/lyrics", "/manifest.webmanifest", "/api/folders", "/api/playlists" };
        String[] no = { "/api/status", "/api/settings", "/api/jobs", "/api/key", "/r/v1/hello", "/api/album/xyz", "/api/album/0123456789ab/cover", "/fonts/../x.woff2", "/api/remote",
            "/api/updates", "/api/events", "/api/folders/x", "/api/playlists/1" };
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
}
