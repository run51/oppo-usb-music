package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.net.Uri;
import android.webkit.WebResourceResponse;

import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.Map;
import javax.net.ssl.HttpsURLConnection;

/**
 * Remote mode of the page: the WebView loads https://oppo.remote/ and every request it makes is answered here, from the
 * paired server over the pinned mutual-TLS connection (RemoteClient), never from the network by the WebView itself.
 * Only the server's read-only paths are served (RemotePaths.allowedGet). Answers with an ETag are kept on disk and
 * revalidated (If-None-Match); when the server cannot be reached the kept copy is served, so a brief disconnection
 * still shows the library. Pictures and fonts are served from the copy for an hour without asking.
 */
final class RemoteProxy {
    static final String HOST = "oppo.remote";
    private static final long FRESH_MS = 3600_000L;
    private static final long MAX_CACHE = 64L << 20, TRIM_TO = 48L << 20;
    private static final int MAX_BODY = 48 << 20;
    private static final Object LOCK = new Object();      // the cache's files: one writer or reader at a time (a body and its meta go together)
    private static int writes, tmpCounter;
    private static volatile long failedAt;           // the server could not be reached several times in a row: for a few seconds the copies are served at once
    private static final java.util.concurrent.atomic.AtomicInteger consecutiveFailures = new java.util.concurrent.atomic.AtomicInteger();
    private static final int FAILURES_BEFORE_DOWN = 3;

    private RemoteProxy() {}

    private static File dir(Context c) {
        File d = new File(c.getCacheDir(), "remote");
        if (!d.isDirectory()) d.mkdirs();
        return d;
    }

    static void clear(Context c) {
        synchronized (LOCK) {
            File[] files = dir(c).listFiles();
            if (files != null) for (File f : files) f.delete();
        }
        failedAt = 0;
        consecutiveFailures.set(0);
    }

    private static String name(String pathQuery) {
        try {
            byte[] d = MessageDigest.getInstance("SHA-1").digest(pathQuery.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (byte b : d) sb.append(String.format("%02x", b));
            return sb.toString();
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static final class Entry {
        String etag = "", mime = "application/octet-stream", enc = null;
        int status = 200;
        long time;
        byte[] body;
    }

    private static Entry read(Context c, String key) {
        synchronized (LOCK) { return readLocked(c, key); }
    }

    private static Entry readLocked(Context c, String key) {
        File meta = new File(dir(c), key + ".meta"), body = new File(dir(c), key + ".body");
        if (!meta.isFile() || !body.isFile()) return null;
        try {
            JSONObject m = new JSONObject(new String(readFile(meta), StandardCharsets.UTF_8));
            Entry e = new Entry();
            e.etag = m.optString("etag", "");
            e.mime = m.optString("mime", e.mime);
            e.enc = m.isNull("enc") ? null : m.optString("enc", null);
            e.status = m.optInt("status", 200);
            e.time = m.optLong("time", 0);
            e.body = readFile(body);
            return e;
        } catch (Exception ex) {
            return null;
        }
    }

    private static byte[] readFile(File f) throws IOException {
        try (java.io.FileInputStream in = new java.io.FileInputStream(f)) {
            byte[] b = new byte[(int) f.length()];
            int n = 0, r;
            while (n < b.length && (r = in.read(b, n, b.length - n)) > 0) n += r;
            return b;
        }
    }

    private static void write(Context c, String key, Entry e) {
        File tb = null, tm = null;
        try {
            JSONObject m = new JSONObject().put("etag", e.etag).put("mime", e.mime).put("enc", e.enc == null ? JSONObject.NULL : e.enc)
                    .put("status", e.status).put("time", e.time);
            int n;
            synchronized (LOCK) { n = ++tmpCounter; }
            tb = new File(dir(c), key + "." + n + ".tb");              // names of their own: two writers of one key never share a file
            tm = new File(dir(c), key + "." + n + ".tm");
            try (FileOutputStream o = new FileOutputStream(tb)) { o.write(e.body); }
            try (FileOutputStream o = new FileOutputStream(tm)) { o.write(m.toString().getBytes(StandardCharsets.UTF_8)); }
            synchronized (LOCK) {
                File b = new File(dir(c), key + ".body"), mf = new File(dir(c), key + ".meta");
                if (tb.renameTo(b) & tm.renameTo(mf)) { tb = null; tm = null; }
            }
        } catch (Exception ignored) {
            // not cached
        } finally {
            if (tb != null) tb.delete();
            if (tm != null) tm.delete();
        }
        boolean trim;
        synchronized (LOCK) { trim = ++writes % 50 == 0; }
        if (trim) trim(c);
    }

    private static void touch(Context c, String key, Entry e) {
        e.time = System.currentTimeMillis();
        write(c, key, e);
    }

    /** Oldest entry first (its body and its meta together), until the cache is back under its limit; stray temporary files go. */
    private static void trim(Context c) {
        synchronized (LOCK) {
            File[] files = dir(c).listFiles();
            if (files == null) return;
            java.util.Map<String, long[]> entries = new HashMap<>();       // key -> {size, last modified}
            long total = 0;
            long now = System.currentTimeMillis();
            for (File f : files) {
                String n = f.getName();
                if (n.endsWith(".tb") || n.endsWith(".tm")) {
                    if (now - f.lastModified() > 60000) f.delete();
                    continue;
                }
                int dot = n.lastIndexOf('.');
                if (dot < 0) { f.delete(); continue; }
                long[] e = entries.get(n.substring(0, dot));
                if (e == null) entries.put(n.substring(0, dot), e = new long[2]);
                e[0] += f.length();
                e[1] = Math.max(e[1], f.lastModified());
                total += f.length();
            }
            if (total <= MAX_CACHE) return;
            java.util.List<Map.Entry<String, long[]>> order = new java.util.ArrayList<>(entries.entrySet());
            Collections.sort(order, new Comparator<Map.Entry<String, long[]>>() {
                public int compare(Map.Entry<String, long[]> a, Map.Entry<String, long[]> b) { return Long.compare(a.getValue()[1], b.getValue()[1]); }
            });
            for (Map.Entry<String, long[]> e : order) {
                if (total <= TRIM_TO) break;
                new File(dir(c), e.getKey() + ".body").delete();
                new File(dir(c), e.getKey() + ".meta").delete();
                total -= e.getValue()[0];
            }
        }
    }

    /** A cover (or any cacheable path) for the notification: from the copy, else from the server. Blocking; null when neither has it. */
    static byte[] fetch(Context c, String pathQuery) {
        String path = pathQuery.contains("?") ? pathQuery.substring(0, pathQuery.indexOf('?')) : pathQuery;
        if (!RemotePaths.allowedGet(path)) return null;
        Entry e = answer(c, pathQuery, path, null);
        return e != null && e.status == 200 ? e.body : null;
    }

    private static Entry answer(Context c, String pathQuery, String path, Map<String, String> request) {
        String key = name(pathQuery);
        Entry have = read(c, key);
        if (have != null && have.status == 200 && RemotePaths.longLived(path) && System.currentTimeMillis() - have.time < FRESH_MS) return have;
        if (consecutiveFailures.get() >= FAILURES_BEFORE_DOWN && System.currentTimeMillis() - failedAt < 8000) return have != null && have.status == 200 ? have : null;   // no pile of timeouts while it is down
        HttpsURLConnection h;
        try {
            String[] headers = have != null && !have.etag.isEmpty() ? new String[] { "If-None-Match", have.etag } : null;
            h = RemoteClient.request(c, "GET", pathQuery, headers, null, 5000, 20000);
            int code = h.getResponseCode();
            if (code == 304 && have != null) {
                failedAt = 0;
                consecutiveFailures.set(0);
                h.getInputStream().close();
                touch(c, key, have);
                return have;
            }
            Entry e = new Entry();
            e.status = code;
            e.etag = h.getHeaderField("ETag") == null ? "" : h.getHeaderField("ETag");
            String ct = h.getContentType();
            if (ct != null) {
                String[] parts = ct.split(";");
                e.mime = parts[0].trim();
                for (int i = 1; i < parts.length; i++) {
                    String p = parts[i].trim();
                    if (p.toLowerCase(java.util.Locale.ROOT).startsWith("charset=")) e.enc = p.substring(8).trim();
                }
            }
            e.body = RemoteClient.body(h, MAX_BODY);
            e.time = System.currentTimeMillis();
            failedAt = 0;
            consecutiveFailures.set(0);
            if (code == 200 && !e.etag.isEmpty()) write(c, key, e);
            return e;
        } catch (IOException ex) {
            if (!(ex.getMessage() != null && ex.getMessage().equals("too_big"))) {
                // one refused or failed connect is not "the server is down": only several in a row, across requests
                if (consecutiveFailures.incrementAndGet() >= FAILURES_BEFORE_DOWN) failedAt = System.currentTimeMillis();
                RemoteClient.failed();                                 // the next request races the addresses again
            }
            if (have != null && have.status == 200) return have;       // brief disconnection: what was seen last
            return null;
        }
    }

    private static WebResourceResponse empty(int status, String reason) {
        return new WebResourceResponse("text/plain", "utf-8", status, reason, new HashMap<String, String>(), new ByteArrayInputStream(new byte[0]));
    }

    private static WebResourceResponse json(int status, String reason, String body) {
        Map<String, String> h = new HashMap<>();
        h.put("Cache-Control", "no-store");
        return new WebResourceResponse("application/json", "utf-8", status, reason, h, new ByteArrayInputStream(body.getBytes(StandardCharsets.UTF_8)));
    }

    /** Answers one request of the page. Called on a WebView thread. */
    static WebResourceResponse handle(Context c, String method, Uri url, Map<String, String> request) {
        if (!HOST.equals(url.getHost())) return empty(403, "Forbidden");                   // nothing leaves for another site
        String path = url.getEncodedPath() == null || url.getEncodedPath().isEmpty() ? "/" : url.getEncodedPath();
        String pathQuery = path + (url.getEncodedQuery() == null ? "" : "?" + url.getEncodedQuery());
        if (!"GET".equals(method)) return json(405, "Method Not Allowed", "{\"error\":\"remote_unavailable\"}");
        if (!RemotePaths.allowedGet(path)) return empty(404, "Not Found");
        Entry e = answer(c, pathQuery, path, request);
        if (e == null || e.status >= 500) {                            // no server: what is on the phone still shows
            WebResourceResponse off = offline(c, path);
            if (off != null) return off;
        }
        boolean page = "/".equals(path) || "/index.html".equals(path);
        if (e == null) {
            if (RemoteClient.endpoint(c) == null) return json(403, "Forbidden", "{\"error\":\"not_paired\"}");
            if (page && RemoteClient.revoked(c)) {
                Map<String, String> h = new HashMap<>();
                h.put("Cache-Control", "no-store");
                return new WebResourceResponse("text/html", "utf-8", 403, "Forbidden", h, new ByteArrayInputStream(revokedHtml(c, false, false).getBytes(StandardCharsets.UTF_8)));
            }
            if (page) return unreachablePage(c);
            return json(503, "Service Unavailable", "{\"error\":\"unreachable\"}");
        }
        Map<String, String> h = new HashMap<>();
        h.put("Cache-Control", RemotePaths.longLived(path) ? "private, max-age=3600" : "no-store");
        int code = e.status;
        if (code < 200 || code > 599 || (code >= 300 && code < 400)) code = 502;
        return new WebResourceResponse(e.mime, e.enc, code, reason(code), h, new ByteArrayInputStream(e.body == null ? new byte[0] : e.body));
    }

    private static final java.util.regex.Pattern ALBUM = java.util.regex.Pattern.compile("^/api/album/([0-9a-f]{12})$");
    private static final java.util.regex.Pattern COVER = java.util.regex.Pattern.compile("^/api/cover/([0-9a-f]{12})$");

    /** The answer from the offline store for a path, or null: downloaded albums, their covers, and a library made of them when nothing else is known. */
    private static WebResourceResponse offline(Context c, String path) {
        if (OfflineStore.all(c).isEmpty()) return null;
        java.util.regex.Matcher m = ALBUM.matcher(path);
        if (m.matches()) {
            String js = OfflineStore.albumJsonOffline(c, m.group(1));
            return js == null ? null : json(200, "OK", js);
        }
        m = COVER.matcher(path);
        if (m.matches()) {
            byte[] b = OfflineStore.cover(c, m.group(1));
            if (b == null || b.length == 0) return null;
            Map<String, String> h = new HashMap<>();
            h.put("Cache-Control", "no-store");
            return new WebResourceResponse(b.length > 3 && (b[0] & 255) == 0x89 ? "image/png" : "image/jpeg", null, 200, "OK", h, new ByteArrayInputStream(b));
        }
        if ("/api/library".equals(path)) return json(200, "OK", OfflineStore.syntheticLibrary(c));
        if ("/api/favorites".equals(path) || "/api/later".equals(path) || "/api/history".equals(path) || "/api/folders".equals(path) || "/api/playlists".equals(path)) return json(200, "OK", "[]");
        if ("/api/tracks".equals(path)) return json(200, "OK", "{\"tracks\":[]}");
        return null;
    }

    private static String reason(int code) {
        switch (code) {
            case 200: return "OK";
            case 403: return "Forbidden";
            case 404: return "Not Found";
            case 409: return "Conflict";
            case 429: return "Too Many Requests";
            case 503: return "Service Unavailable";
            default: return code >= 500 ? "Server Error" : code >= 400 ? "Client Error" : "OK";
        }
    }

    private static String esc(String s) {
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;");
    }

    /** The small "server unreachable" page: the reason, a hint when no address from the Internet is known yet, a retry button. */
    static String unreachableHtml(Context c, boolean retryByApp) {
        String hint = RemoteClient.hasInternetEndpoint(c) ? "" : "<p class=hint>" + esc(c.getString(R.string.remote_no_endpoint_hint)) + "</p>";
        return "<!doctype html><html><head><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1\">"
                + "<style>body{margin:0;background:#0e0f12;color:#f6f3ee;font:16px system-ui,sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center}"
                + "div{max-width:320px;padding:24px}h1{font-size:20px;margin:0 0 8px}p{color:#aaa;margin:0 0 20px}p.hint{color:#e8c98a;font-size:14px}"
                + "button{font:inherit;color:#0e0f12;background:#9db8e8;border:0;border-radius:999px;padding:10px 22px}button.o{background:#333;color:#f6f3ee;margin:4px}</style></head><body><div>"
                + "<h1>" + esc(c.getString(R.string.remote_unreachable_title)) + "</h1><p>" + esc(c.getString(R.string.remote_unreachable_text)) + "</p>" + hint
                + "<button onclick=\"" + (retryByApp ? "OppoMusic.retry()" : "location.reload()") + "\">" + esc(c.getString(R.string.remote_retry)) + "</button>"
                + (OfflineStore.all(c).isEmpty() ? "" : " <button style=\"background:#333;color:#f6f3ee\" onclick=\"OppoMusic.openDownloads()\">" + esc(c.getString(R.string.downloads_button)) + "</button>")
                + "</div></body></html>";
    }

    /** Under every native problem page: the short diagnostic (mode and why, version, addresses and their last error) and the button that copies it. The same text is queued to reach the server. */
    static String diagBlock(Context c, String problem) {
        String text = Diag.shortText(c, problem);
        Diag.queue(c, Diag.report(c, problem));
        new Thread(() -> Diag.flushQueued(c.getApplicationContext()), "diag-flush").start();      // the plain port answers at home even when the paired connection does not
        return "<details style=\"margin-top:14px;text-align:left\"><summary style=\"color:#aaa;font-size:13px;cursor:pointer\">" + esc(c.getString(R.string.diag_details)) + "</summary>"
                + "<pre style=\"white-space:pre-wrap;word-break:break-all;font-size:11px;color:#bbb;max-height:40vh;overflow:auto\">" + esc(text) + "</pre></details>"
                + "<button class=o onclick=\"OppoMusic.copyDiag()\">" + esc(c.getString(R.string.diag_copy)) + "</button>";
    }

    /** Anything the app could not do at start (an exception, a page that never came): says why, with a way to try again. Never a blank screen. */
    static String errorHtml(Context c, String why) {
        return shell("<h1>" + esc(c.getString(R.string.problem_title)) + "</h1><p>" + esc(why) + "</p>"
                + "<button onclick=\"OppoMusic.retry()\">" + esc(c.getString(R.string.remote_retry)) + "</button>"
                + (OfflineStore.all(c).isEmpty() ? "" : "<button class=o onclick=\"OppoMusic.openDownloads()\">" + esc(c.getString(R.string.downloads_button)) + "</button>")
                + diagBlock(c, why));
    }

    private static String shell(String inner) {
        return "<!doctype html><html><head><meta charset=utf-8><meta name=viewport content=\"width=device-width,initial-scale=1\">"
                + "<style>body{margin:0;background:#0e0f12;color:#f6f3ee;font:16px system-ui,sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center;text-align:center}"
                + "div{max-width:320px;padding:24px}h1{font-size:20px;margin:0 0 8px}p{color:#aaa;margin:0 0 20px}"
                + "button{font:inherit;color:#0e0f12;background:#9db8e8;border:0;border-radius:999px;padding:10px 22px;margin:4px}button.o{background:#333;color:#f6f3ee}</style></head><body><div>"
                + inner + "</div></body></html>";
    }

    /** The server refused this phone (revoked). At home (homeReachable) the button opens the home page, where it can be paired again. */
    static String revokedHtml(Context c, boolean homeReachable, boolean retryByApp) {
        return shell("<h1>" + esc(c.getString(R.string.remote_revoked_title)) + "</h1><p>" + esc(c.getString(R.string.remote_revoked_text)) + "</p>"
                + (homeReachable ? "<button onclick=\"OppoMusic.pairAgain()\">" + esc(c.getString(R.string.remote_pair_again)) + "</button>"
                : "<button onclick=\"" + (retryByApp ? "OppoMusic.retry()" : "location.reload()") + "\">" + esc(c.getString(R.string.remote_retry)) + "</button>")
                + (OfflineStore.all(c).isEmpty() ? "" : "<button class=o onclick=\"OppoMusic.openDownloads()\">" + esc(c.getString(R.string.downloads_button)) + "</button>")
                + diagBlock(c, "revoked"));
    }

    /** Never paired and the home server is not reachable: say what to do, not "server unreachable". */
    static String notPairedHtml(Context c) {
        return shell("<h1>" + esc(c.getString(R.string.remote_not_paired_title)) + "</h1><p>" + esc(c.getString(R.string.remote_not_paired_text)) + "</p>"
                + "<button onclick=\"OppoMusic.retry()\">" + esc(c.getString(R.string.remote_retry)) + "</button>"
                + "<button class=o onclick=\"OppoMusic.changeServer()\">" + esc(c.getString(R.string.remote_server_address)) + "</button>" + diagBlock(c, "not paired"));
    }

    /** The page itself could not be fetched and no copy exists: a small page that says so and tries again on a tap. */
    private static WebResourceResponse unreachablePage(Context c) {
        String html = unreachableHtml(c, false);
        Map<String, String> h = new HashMap<>();
        h.put("Cache-Control", "no-store");
        return new WebResourceResponse("text/html", "utf-8", 503, "Service Unavailable", h, new ByteArrayInputStream(html.getBytes(StandardCharsets.UTF_8)));
    }
}
