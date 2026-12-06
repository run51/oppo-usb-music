package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.media.MediaDataSource;

import java.io.IOException;
import java.io.InputStream;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.net.ssl.HttpsURLConnection;

/**
 * What MediaPlayer reads one track from: GET /r/v1/stream/<album>/<key>?q=<level> over the paired connection.
 * A file of known size (an original, or a conversion the server already finished: a 206 with Content-Range) is read by Range
 * blocks with a read-ahead (BlockReader). A conversion in progress is a stream with no length (FLAC or Ogg/Opus): one request
 * read in order (SeqBuffer), size -1; the player cannot seek it, so a seek is a new source opened with &amp;t= (the engine's job;
 * offsetMs says where this one starts, from X-Start). What the server did is read from its X-Source-* / X-Delivered* / X-Steps headers.
 * open() does the first request on the caller's thread, so that a refusal (409, 429, 404) is known before the player is built.
 */
final class StreamSource extends MediaDataSource {
    /** A refusal or a failure with the server's status (0: network). */
    static final class Failure extends IOException {
        final int status;
        final int retryAfterSec;
        String alt = "";               // a lossy version of the same station the server knows (a hint only: never switched to by itself)
        String error = "";             // the server's {"error": ...} when the body said one ("station_refused" for a station that turns the relay away)
        Failure(String msg, int status, int retryAfterSec) { super(msg); this.status = status; this.retryAfterSec = retryAfterSec; }
        Failure error(String e) { this.error = e == null ? "" : e; return this; }
        /** A refusal that asking again will not change (a missing track, a SACD, a revoked phone). */
        boolean fatal() { return status == 404 || status == 409 || status == 403 || status == 400 || status == 410; }
    }

    private static final int BLOCK = 1 << 20;
    private static final Pattern RANGE = Pattern.compile("bytes (\\d+)-(\\d+)/(\\d+)");
    private static final ExecutorService POOL = Executors.newCachedThreadPool();

    private final Context ctx;
    private final String album, key, level;
    private final String relayPath;                // a live station relayed by the server (GET /r/v1/radio/stream/<id>): no key, no seeking, no download
    private final long startMs;
    private BlockReader blocks;
    private SeqBuffer seq;
    private HttpsURLConnection seqConn;
    private long offsetMs;
    private String format = "", delivered = "", area = "", steps = "", downmix = "", cache = "", servedLevel = "";
    private int rate, bits, channels, dRate, dBits, dChannels, dBitrate;
    private boolean dst;
    private double realtime;
    private final PlaybackLevels.Gauge gauge = new PlaybackLevels.Gauge(15000);
    private long durationMs;
    private volatile boolean closed;
    private java.io.RandomAccessFile local;       // a downloaded file: read from the phone, no server
    private long localSize;

    StreamSource(Context ctx, String album, String key, long startMs, String level) {
        this.ctx = ctx.getApplicationContext();
        this.album = album;
        this.key = key;
        this.startMs = startMs;
        this.level = PlaybackLevels.valid(level) ? level : "orig";
        this.relayPath = null;
    }

    /** A live station relayed by the server at a level (MP3 for Balanced and Bandwidth, FLAC / WAV / MP3 320 otherwise). */
    StreamSource(Context ctx, String stationId, String level) { this(ctx, stationId, level, RadioQueue.LIVE_FLAC); }

    /** live: the format asked for (RadioQueue.LIVE_*): "" the first choice, "wav", "lossy" (MP3 320) when the phone's player did not start the one before. */
    StreamSource(Context ctx, String stationId, String level, String live) {
        this.ctx = ctx.getApplicationContext();
        this.album = "";
        this.key = "";
        this.startMs = 0;
        this.level = PlaybackLevels.valid(level) ? level : "balanced";
        this.relayPath = RadioQueue.relayPath(stationId, this.level, live);
    }

    private String path() { return relayPath != null ? relayPath : RemotePaths.stream(album, key, startMs, level); }

    String level() { return level; }
    String servedLevel() { return servedLevel; }
    int deliveredRate() { return dRate; }
    int deliveredBits() { return dBits; }
    int deliveredChannels() { return dChannels; }
    int deliveredBitrate() { return dBitrate; }
    String area() { return area; }
    String steps() { return steps; }
    String downmix() { return downmix; }
    String cache() { return cache; }
    boolean dst() { return dst; }
    double realtime() { return realtime; }
    /** Measured throughput of this source (bits a second, over the time the network was waited on), 0 when unknown. */
    double bps() { return gauge.bps(android.os.SystemClock.elapsedRealtime()); }

    boolean seekable() { return blocks != null || local != null; }
    boolean offline() { return local != null; }
    long offsetMs() { return offsetMs; }
    long durationMs() { return durationMs; }
    String format() { return format; }
    int rate() { return rate; }
    int bits() { return bits; }
    int channels() { return channels; }
    String delivered() { return delivered; }

    private InputStream liveIn;
    private String liveType = "";
    /** A relayed station: the bytes as they come (no buffer, no size), for the loopback server. Null for everything else. */
    InputStream liveStream() { return liveIn; }
    String liveType() { return liveType; }

    private void readHeaders(HttpsURLConnection h) {
        format = nz(h.getHeaderField("X-Source-Format"));
        rate = num(h.getHeaderField("X-Source-Rate"));
        bits = num(h.getHeaderField("X-Source-Bits"));
        channels = num(h.getHeaderField("X-Source-Channels"));
        delivered = nz(h.getHeaderField("X-Delivered"));
        servedLevel = nz(h.getHeaderField("X-Level"));
        dRate = num(h.getHeaderField("X-Delivered-Rate"));
        dBits = num(h.getHeaderField("X-Delivered-Bits"));
        dChannels = num(h.getHeaderField("X-Delivered-Channels"));
        dBitrate = num(h.getHeaderField("X-Delivered-Bitrate"));
        area = nz(h.getHeaderField("X-Area"));
        steps = nz(h.getHeaderField("X-Steps"));
        downmix = nz(h.getHeaderField("X-Downmix"));
        cache = nz(h.getHeaderField("X-Cache"));
        dst = "1".equals(h.getHeaderField("X-Source-Dst"));
        try { String rt = h.getHeaderField("X-Realtime"); realtime = rt == null ? 0 : Double.parseDouble(rt.trim()); } catch (NumberFormatException e) { realtime = 0; }
        String d = h.getHeaderField("X-Duration");
        if (d != null) try { durationMs = Math.round(Double.parseDouble(d.trim()) * 1000); } catch (NumberFormatException ignored) { /* unknown */ }
    }

    private static String nz(String s) { return s == null ? "" : s; }

    private static int num(String s) {
        try { return s == null ? 0 : Integer.parseInt(s.trim()); } catch (NumberFormatException e) { return 0; }
    }

    private static Failure failure(HttpsURLConnection h, int code) {
        int retry = num(h.getHeaderField("Retry-After"));
        String err = "", alt = "";
        try { String b = new String(RemoteClient.body(h, 4096), "UTF-8"); err = RadioQueue.errorOf(b); alt = RadioQueue.altOf(b); } catch (IOException ignored) { /* the status is what matters */ }
        Failure f = new Failure("http_" + code, code, retry).error(err);
        f.alt = alt;
        return f;
    }

    /** First request. Blocking. Throws Failure (status 0: the network). */
    void open() throws IOException {
        java.io.File lf = relayPath != null ? null : OfflineStore.file(ctx, album, key);          // downloaded: played from the file, whatever the level and the network
        if (lf != null) {
            try { openLocal(lf, OfflineStore.find(ctx, album, key)); return; }
            catch (IOException | RuntimeException e) { Diag.record("offline file " + album + "/" + key + ": " + e); local = null; }
        }
        String path = path();
        HttpsURLConnection h;
        try {
            long t0 = android.os.SystemClock.elapsedRealtime();
            h = RemoteClient.request(ctx, "GET", path, relayPath != null ? null : new String[] { "Range", "bytes=0-" + (BLOCK - 1) }, null, 6000, relayPath != null ? 25000 : 95000);        // a SACD can take a while to start
            int code = h.getResponseCode();
            if (code != 200 && code != 206) throw failure(h, code);
            readHeaders(h);
            if (relayPath != null) {                                  // live: handed on as it is (see LiveLoopback), never a data source of unknown size
                liveType = nz(h.getContentType());
                seqConn = h;
                liveIn = new TimedStream(h.getInputStream(), gauge);
                return;
            }
            String range = h.getHeaderField("Content-Range");
            Matcher m = range == null ? null : RANGE.matcher(range);
            if (code == 206 && m != null && m.find()) {
                final long total = Long.parseLong(m.group(3));
                byte[] first = RemoteClient.body(h, BLOCK + 16);
                gauge.record(android.os.SystemClock.elapsedRealtime(), first.length, Math.max(1, android.os.SystemClock.elapsedRealtime() - t0));
                if (first.length != Long.parseLong(m.group(2)) - Long.parseLong(m.group(1)) + 1) throw new IOException("short_block");
                blocks = new BlockReader(this::fetch, total, BLOCK, 6, 1, POOL, 45000);       // one block ahead: the server allows a few connections per phone
                blocks.preload(0, first);
                offsetMs = 0;
                return;
            }
            // not random access: a conversion in progress (no length) or an original sent whole
            seqConn = h;
            InputStream in = new TimedStream(h.getInputStream(), gauge);
            seq = new SeqBuffer(in, 6 << 20, 1 << 20);
            seq.setTimeout(40000);
            offsetMs = serverStart(h, startMs);                           // the server starts a conversion at t (X-Start), an original at 0
        } catch (Failure f) {
            Diag.record("open " + path + ": " + f.getMessage());
            throw f;
        } catch (IOException e) {
            RemoteClient.failed();                               // the next request races the addresses again
            Diag.record("open " + path + ": " + e);
            throw new Failure(String.valueOf(e.getMessage()), 0, 0);
        } catch (RuntimeException e) {                           // a malformed answer must fail this track, not the process
            Diag.error("open " + path, e);
            throw new Failure("bad_answer", 0, 0);
        }
    }

    private void openLocal(java.io.File f, OfflineStore.Entry e) throws IOException {
        local = new java.io.RandomAccessFile(f, "r");
        localSize = local.length();
        offsetMs = 0;
        durationMs = Math.round(e.duration * 1000);
        cache = "offline";
        servedLevel = e.level;
        try {
            if (!e.source.isEmpty()) {
                org.json.JSONObject s = new org.json.JSONObject(e.source);
                String fmt = s.optString("fmt", "");
                format = fmt.equals("dst") || fmt.equals("dsd") ? "SACD" : fmt.toUpperCase(java.util.Locale.ROOT);
                rate = s.optInt("rate"); bits = s.optInt("bits"); channels = s.optInt("ch"); area = s.optString("area", "");
                dst = fmt.equals("dst");
            }
            if (!e.delivered.isEmpty()) {
                org.json.JSONObject d = new org.json.JSONObject(e.delivered);
                delivered = d.optString("codec", "");
                dRate = d.optInt("rate"); dBits = d.optInt("bits"); dChannels = d.optInt("ch"); dBitrate = d.optInt("br");
                org.json.JSONArray st = d.optJSONArray("steps");
                StringBuilder sb = new StringBuilder();
                for (int i = 0; st != null && i < st.length(); i++) sb.append(i > 0 ? "," : "").append(st.optString(i));
                steps = sb.toString();
                downmix = steps.contains("downmix") ? "itu775" : "none";
            }
        } catch (org.json.JSONException ignored) { /* the labels stay empty */ }
    }

    /** Where the stream the server sent starts, in ms: its X-Start (a conversion at t), 0 when it has none (an original). */
    private static long serverStart(HttpsURLConnection h, long fallbackMs) {
        String v = h.getHeaderField("X-Start");
        if (v == null) return 0;
        try { return Math.round(Double.parseDouble(v.trim()) * 1000); } catch (NumberFormatException e) { return fallbackMs; }
    }

    /** Counts what an input stream gives and how long the reads waited: the network's speed. */
    private static final class TimedStream extends InputStream {
        private final InputStream in;
        private final PlaybackLevels.Gauge gauge;
        TimedStream(InputStream in, PlaybackLevels.Gauge gauge) { this.in = in; this.gauge = gauge; }
        @Override public int read() throws IOException { byte[] b = new byte[1]; int n = read(b, 0, 1); return n < 0 ? -1 : b[0] & 255; }
        @Override public int read(byte[] b, int off, int len) throws IOException {
            long t0 = android.os.SystemClock.elapsedRealtime();
            int n = in.read(b, off, len);
            long now = android.os.SystemClock.elapsedRealtime();
            if (n > 0) gauge.record(now, n, Math.max(1, now - t0));
            return n;
        }
        @Override public void close() throws IOException { in.close(); }
    }

    /** One block by a Range request, tried again on a network failure or a busy server. */
    private byte[] fetch(long start, int len) throws IOException {
        String path = path();
        Failure last = null;
        for (int attempt = 0; attempt < 4 && !closed; attempt++) {
            if (attempt > 0) {
                try { Thread.sleep(last != null && last.retryAfterSec > 0 ? Math.min(5, last.retryAfterSec) * 1000L : 400L << attempt); }
                catch (InterruptedException e) { Thread.currentThread().interrupt(); throw new IOException("interrupted"); }
            }
            try {
                long t0 = android.os.SystemClock.elapsedRealtime();
                HttpsURLConnection h = RemoteClient.request(ctx, "GET", path, new String[] { "Range", "bytes=" + start + "-" + (start + len - 1) }, null, 6000, 20000);
                int code = h.getResponseCode();
                if (code != 206) throw failure(h, code);
                byte[] d = RemoteClient.body(h, len + 16);
                if (d.length != len) throw new IOException("short_block");
                gauge.record(android.os.SystemClock.elapsedRealtime(), d.length, Math.max(1, android.os.SystemClock.elapsedRealtime() - t0));
                return d;
            } catch (Failure f) {
                Diag.record("block " + path + " " + start + ": " + f.getMessage());
                if (f.fatal()) throw f;
                last = f;
            } catch (IOException e) {
                Diag.record("block " + path + " " + start + ": " + e);
                last = new Failure(String.valueOf(e.getMessage()), 0, 0);
                RemoteClient.failed();
            }
        }
        throw last != null ? last : new IOException("closed");
    }

    @Override
    public int readAt(long position, byte[] buffer, int offset, int size) throws IOException {
        if (closed) throw new IOException("closed");
        try {
            if (local != null) {
                synchronized (local) {
                    if (position >= localSize) return -1;
                    local.seek(position);
                    return local.read(buffer, offset, (int) Math.min(size, localSize - position));
                }
            }
            if (blocks != null) return blocks.readAt(position, buffer, offset, size);
            if (seq != null) return seq.readAt(position, buffer, offset, size);
        } catch (IOException e) {
            if (!closed) Diag.record("read " + path() + " at " + position + ": " + e.getMessage());
            throw e;
        }
        throw new IOException("not_open");
    }

    @Override
    public long getSize() {
        return local != null ? localSize : blocks != null ? blocks.size() : -1;
    }

    /** The first n bytes of a track, from the start (a seekable source: the block already in hand), fewer at its end. Blocking. */
    byte[] head(int n) throws IOException {
        byte[] b = new byte[n];
        int got = 0;
        while (got < n) {
            int r = readAt(got, b, got, n - got);
            if (r <= 0) break;
            got += r;
        }
        return got == n ? b : java.util.Arrays.copyOf(b, got);
    }

    /** The last n bytes of a seekable source, by a small request of their own (not a whole block); null when the source cannot do that. Blocking. */
    byte[] tail(int n) throws IOException {
        if (closed) throw new IOException("closed");
        if (local != null) {
            synchronized (local) {
                int len = (int) Math.min(n, localSize);
                byte[] b = new byte[len];
                local.seek(localSize - len);
                local.readFully(b);
                return b;
            }
        }
        if (blocks == null) return null;
        int len = (int) Math.min(n, blocks.size());
        return len <= 0 ? null : fetch(blocks.size() - len, len);
    }

    /** Bytes held in advance by a converted stream (a hint of how long the network can fail). */
    long buffered() { return seq != null ? seq.buffered() : 0; }

    /**
     * Called by the player when it is released or reset, on whatever thread that is (the main one): it only flags and wakes
     * the pending reads (they fail with "closed"); the connection is shut on the pool. It never waits for the network.
     */
    @Override
    public void close() {
        closed = true;
        try { if (local != null) local.close(); } catch (Throwable ignored) { /* closing */ }
        try { if (blocks != null) blocks.close(); } catch (Throwable ignored) { /* closing */ }
        try { if (seq != null) seq.close(); } catch (Throwable ignored) { /* closing */ }
        final HttpsURLConnection c = seqConn;
        if (c != null) {
            try { POOL.execute(() -> { try { c.disconnect(); } catch (Throwable ignored) { /* frees the server's conversion slot */ } }); }
            catch (Throwable ignored) { /* pool refused */ }
        }
    }

    boolean isClosed() { return closed; }
}
