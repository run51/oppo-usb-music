package fr.cinema.oppo.usbmusic;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Locale;

/**
 * One file from GET /r/v1/download/<album>/<key>?q=: waits while the server makes it (202), resumes a partial file with a
 * Range request (If-Range with the version it started from), checks the whole file against the server's SHA-256 and only then
 * renames it into place. No Android classes: the transport is given, so the checks run on a plain JVM (android/test).
 * A file that fails its check is deleted and never placed; a partial file survives a kill and a dropped connection.
 */
final class DownloadCore {
    private DownloadCore() {}

    /** One answer of the transport. */
    static final class Reply {
        int status, retryAfterSec;
        String error = "";                                // the start of the body of a refusal (the server's {"error": ...})
        long contentLength = -1, rangeStart = -1, rangeTotal = -1;
        String sha, etag, source, delivered, contentType;
        InputStream body;
        void close() { if (body != null) try { body.close(); } catch (IOException ignored) { /* closing */ } }
    }

    /** The network: GET path with Range bytes=from- (from > 0) and If-Range (when not null). */
    interface Transport { Reply get(String pathQuery, long from, String ifRange) throws IOException; }

    interface Control {
        boolean cancelled();
        void sleep(long ms) throws InterruptedException;
        void progress(long done, long total);
    }

    /** What the server refused for good (a missing track, a level it cannot make). */
    static final class Refused extends IOException {
        final int status;
        final String reason;                                  // the server's error id when it gave one ("no_ffmpeg"), else ""
        Refused(int status) { this(status, ""); }
        Refused(int status, String reason) { super("http_" + status + (reason.isEmpty() ? "" : " " + reason)); this.status = status; this.reason = reason; }
    }

    /** 503 answers that will not change by waiting: the server has no converter, or cannot make this disc track. */
    static boolean permanent503(String body) {
        return body != null && (body.contains("no_ffmpeg") || body.contains("sacd_unsupported"));
    }

    /** The file is not what the server said it is. */
    static final class ShaMismatch extends IOException {
        ShaMismatch(String why) { super("sha_" + why); }
    }

    static final class Cancelled extends IOException {
        Cancelled() { super("cancelled"); }
    }

    static final class Result {
        File file;
        String sha, source, delivered, contentType;
        long bytes;
    }

    static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format(Locale.ROOT, "%02x", x));
        return sb.toString();
    }

    static String sha256(File f) throws IOException {
        try (InputStream in = new FileInputStream(f)) {
            MessageDigest d = MessageDigest.getInstance("SHA-256");
            byte[] b = new byte[1 << 16];
            int n;
            while ((n = in.read(b)) > 0) d.update(b, 0, n);
            return hex(d.digest());
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String readMeta(File meta) {
        try (InputStream in = new FileInputStream(meta)) {
            byte[] b = new byte[(int) Math.min(meta.length(), 200)];
            int n = in.read(b);
            return n <= 0 ? null : new String(b, 0, n, StandardCharsets.UTF_8).trim();
        } catch (IOException e) {
            return null;
        }
    }

    private static void writeMeta(File meta, String s) throws IOException {
        try (FileOutputStream o = new FileOutputStream(meta)) { o.write(s.getBytes(StandardCharsets.UTF_8)); }
    }

    /**
     * Downloads `path` into dir/name (through dir/name.part). Throws IOException for a network failure or a short body (the
     * partial file stays: call again to resume), Refused for a refusal, ShaMismatch when the check fails (nothing is kept),
     * Cancelled. maxWaitMs: how long the server may keep answering 202 (or busy) before it is given up.
     */
    static Result fetch(Transport t, String path, File dir, String name, Control c, long maxWaitMs) throws IOException {
        File part = new File(dir, name + ".part"), meta = new File(dir, name + ".part.v"), dest = new File(dir, name);
        long waited = 0;
        int restarts = 0;                                     // starts over after a 416 or a bad range: a few, never an endless loop
        for (;;) {                                            // the 202 / 429 / 503 rounds are bounded by maxWaitMs (each sleeps 1 s at least)
            if (c.cancelled()) throw new Cancelled();
            long have = part.isFile() ? part.length() : 0;
            String version = have > 0 ? readMeta(meta) : null;
            if (have > 0 && version == null) { part.delete(); have = 0; }
            Reply r = t.get(path, have, have > 0 ? version : null);
            try {
                int s = r.status;
                if (s == 503 && permanent503(r.error)) throw new Refused(503, r.error.contains("no_ffmpeg") ? "no_ffmpeg" : "sacd_unsupported");
                if (s == 202 || s == 429 || s == 503) {
                    long ms = Math.max(1, Math.min(30, r.retryAfterSec <= 0 ? 2 : r.retryAfterSec)) * 1000L;
                    waited += ms;
                    if (waited > maxWaitMs) throw new IOException("timeout");
                    r.close();
                    try { c.sleep(ms); } catch (InterruptedException e) { Thread.currentThread().interrupt(); throw new Cancelled(); }
                    continue;
                }
                if (s == 416) {                                   // our partial file is not a prefix of anything: again from the start
                    part.delete(); meta.delete();
                    if (have == 0) throw new Refused(416);
                    if (++restarts > 5) throw new IOException("too_many_rounds");
                    continue;
                }
                if (s != 200 && s != 206) throw new Refused(s);
                boolean append = s == 206;
                if (append && (r.rangeStart != have || have <= 0)) {
                    part.delete(); meta.delete();
                    if (++restarts > 5) throw new IOException("too_many_rounds");
                    continue;
                }
                long total = append ? r.rangeTotal : r.contentLength;
                String ver = r.etag != null ? r.etag : r.sha != null ? "\"" + r.sha + "\"" : "";
                if (!append) writeMeta(meta, ver.isEmpty() ? "none" : ver);
                long done = append ? have : 0;
                try (FileOutputStream out = new FileOutputStream(part, append)) {
                    byte[] buf = new byte[1 << 16];
                    int n;
                    while ((n = r.body.read(buf)) > 0) {
                        out.write(buf, 0, n);
                        done += n;
                        c.progress(done, total);
                        if (c.cancelled()) { out.close(); part.delete(); meta.delete(); throw new Cancelled(); }
                    }
                }
                if (total >= 0 && done != total) throw new IOException("short_body");
                if (r.sha == null || r.sha.length() != 64) { part.delete(); meta.delete(); throw new ShaMismatch("missing"); }
                String got = sha256(part);
                if (!got.equalsIgnoreCase(r.sha)) { part.delete(); meta.delete(); throw new ShaMismatch("differs"); }
                if (dest.exists() && !dest.delete()) throw new IOException("cannot_replace");
                if (!part.renameTo(dest)) throw new IOException("cannot_rename");
                meta.delete();
                Result res = new Result();
                res.file = dest; res.sha = got; res.source = r.source; res.delivered = r.delivered; res.contentType = r.contentType; res.bytes = dest.length();
                return res;
            } finally {
                r.close();
            }
        }
    }

    /** Removes the leftovers of an unfinished file. */
    static void discard(File dir, String name) {
        new File(dir, name + ".part").delete();
        new File(dir, name + ".part.v").delete();
    }
}
