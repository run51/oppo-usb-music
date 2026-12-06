package fr.cinema.oppo.usbmusic;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.os.Build;
import android.os.IBinder;
import android.os.StatFs;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.net.ssl.HttpsURLConnection;

/**
 * Downloads for offline listening, with our own downloader (DownloadManager has no mutual TLS): the queue of albums and tracks,
 * the settings (quality, storage limit, Wi-Fi only, smart downloads) and the worker that goes through the queue. Each file is
 * prepare (the size) -> download endpoint (202 until ready) -> Range resume -> SHA-256 -> rename (DownloadCore). The queue lives in the
 * preferences, so that a kill or a reboot resumes where it was (the partial file too). The worker runs in DownloadService
 * (foreground, dataSync) or inside the smart job's own time.
 */
final class Downloads {
    private Downloads() {}

    private static final String PREFS = "downloads";
    static final String DEFAULT_LEVEL = "cd";
    static final String[] LEVELS = { "orig", "cd", "balanced", "bandwidth", "hires96" };
    private static final long MAX_WAIT_MS = 15 * 60_000L;           // a SACD conversion can take minutes
    private static final long RESERVE = 200L << 20;                 // free space kept for the phone itself

    private static SharedPreferences prefs(Context c) { return c.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE); }

    // ---------------------------------------------------------------- settings

    static String quality(Context c) {
        String v = prefs(c).getString("quality", DEFAULT_LEVEL);
        for (String l : LEVELS) if (l.equals(v)) return v;
        return DEFAULT_LEVEL;
    }

    static void setQuality(Context c, String level) {
        for (String l : LEVELS) if (l.equals(level)) prefs(c).edit().putString("quality", level).apply();
    }

    static long freeBytes(Context c) {
        try { return new StatFs(OfflineStore.root(c).getPath()).getAvailableBytes(); } catch (RuntimeException e) { return 0; }
    }

    static long limit(Context c) {
        long v = prefs(c).getLong("limit", 0);
        return v > 0 ? v : OfflinePolicy.defaultLimit(freeBytes(c) + OfflineStore.used(c));
    }

    static void setLimit(Context c, long bytes) { prefs(c).edit().putLong("limit", Math.max(64L << 20, bytes)).apply(); }

    static boolean wifiOnly(Context c) { return prefs(c).getBoolean("wifiOnly", true); }

    static void setWifiOnly(Context c, boolean v) { prefs(c).edit().putBoolean("wifiOnly", v).apply(); }

    static boolean smartOn(Context c) { return prefs(c).getBoolean("smart", false); }

    static long smartLimit(Context c) { return prefs(c).getLong("smartLimit", 0); }

    static boolean smartCharging(Context c) { return prefs(c).getBoolean("smartCharging", true); }

    static boolean smartIdle(Context c) { return prefs(c).getBoolean("smartIdle", true); }

    /** Sources: favorite, recent, discovery (all on by default). */
    static String smartSources(Context c) { return prefs(c).getString("smartSources", "favorite,recent,discovery"); }

    static void setSmart(Context c, boolean on, long smartLimit, boolean charging, boolean idle, String sources) {
        prefs(c).edit().putBoolean("smart", on).putLong("smartLimit", Math.max(0, smartLimit)).putBoolean("smartCharging", charging)
                .putBoolean("smartIdle", idle).putString("smartSources", sources == null ? "" : sources).apply();
        if (smartActive(c)) SmartDownloadJob.schedule(c); else SmartDownloadJob.cancel(c);
    }

    /** The smart lists kept downloaded on this phone (their members are a source of the smart downloads), "Keep downloaded" on each list. */
    static java.util.List<String> keptLists(Context c) { return RemotePaths.keptLists(prefs(c).getString("keptLists", "")); }

    /** Keeps (or stops keeping) a smart list downloaded; the daily job (and one run now, in the background) fetches its albums. */
    static boolean setKeptList(final Context c, String id, boolean on) {
        if (!RemotePaths.validId(id)) return false;
        synchronized (Downloads.class) {
            prefs(c).edit().putString("keptLists", RemotePaths.keptListsSet(prefs(c).getString("keptLists", ""), id, on, 50)).apply();
        }
        if (smartActive(c)) SmartDownloadJob.schedule(c); else SmartDownloadJob.cancel(c);
        if (on) new Thread(new Runnable() { public void run() { SmartDownloadJob.runNow(c); } }, "smart-kept-now").start();
        return true;
    }

    /** Smart downloads run when they are on, or when a list is kept (then its members are the only source if the sources are off). */
    static boolean smartActive(Context c) { return smartOn(c) || !keptLists(c).isEmpty(); }

    static boolean metered(Context c) {
        try {
            ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
            return cm == null || cm.isActiveNetworkMetered();
        } catch (RuntimeException e) { return true; }
    }

    // ---------------------------------------------------------------- the queue

    static final class Job {
        String album, key, origin;      // key null: the whole album
        Job(String album, String key, String origin) { this.album = album; this.key = key; this.origin = origin; }
    }

    private static final Object LOCK = new Object();
    private static final AtomicBoolean running = new AtomicBoolean();
    private static volatile boolean cancel;
    private static volatile String curAlbum = "", curKey = "", curTitle = "", error = "", errorAlbum = "";
    static volatile long curDone, curTotal, albumDone, albumTotal;
    private static volatile int albumIndex, albumCount;

    private static List<Job> readQueue(Context c) {
        List<Job> out = new ArrayList<>();
        try {
            JSONArray a = new JSONArray(prefs(c).getString("queue", "[]"));
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                String id = o.optString("album"), key = o.isNull("key") ? null : o.optString("key", null);
                if (RemotePaths.validId(id) && (key == null || RemotePaths.validKey(key))) out.add(new Job(id, key, o.optString("origin", OfflinePolicy.MANUAL)));
            }
        } catch (Exception ignored) { /* empty */ }
        return out;
    }

    private static void writeQueue(Context c, List<Job> q) {
        try {
            JSONArray a = new JSONArray();
            for (Job j : q) a.put(new JSONObject().put("album", j.album).put("key", j.key == null ? JSONObject.NULL : j.key).put("origin", j.origin));
            prefs(c).edit().putString("queue", a.toString()).apply();
        } catch (Exception ignored) { /* kept as it was */ }
    }

    static List<Job> queue(Context c) { synchronized (LOCK) { return readQueue(c); } }

    /** Adds an album (key null) or one track to the queue and starts the worker. A manual request for something queued as smart makes it manual. */
    static void enqueue(Context c, String album, String key, String origin) { enqueue(c, album, key, origin, true); }

    /** `startWorker` false: only queued (the smart job: a background job must not start a foreground service, its own drain() does the work). */
    static void enqueue(Context c, String album, String key, String origin, boolean startWorker) {
        if (!RemotePaths.validId(album) || (key != null && !RemotePaths.validKey(key))) return;
        synchronized (LOCK) {
            List<Job> q = readQueue(c);
            boolean have = false;
            for (Job j : q) {
                if (j.album.equals(album) && (j.key == null ? key == null : j.key.equals(key))) {
                    have = true;
                    if (OfflinePolicy.MANUAL.equals(origin)) j.origin = OfflinePolicy.MANUAL;
                }
            }
            if (!have) q.add(new Job(album, key, origin));
            writeQueue(c, q);
            if (OfflinePolicy.MANUAL.equals(origin) && key == null) OfflineStore.keep(c, album);       // already held as smart: now it is kept
        }
        if (errorAlbum.equals(album)) { error = ""; errorAlbum = ""; }
        if (startWorker) start(c);
    }

    /** Starts the worker if it is not running: in the foreground service. */
    static void start(Context c) {
        c = c.getApplicationContext();
        if (running.get()) return;
        Intent i = new Intent(c, DownloadService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i); else c.startService(i);
        } catch (RuntimeException e) {
            startUnmanaged(c);                                          // not allowed in the background: the process is alive, work in a thread
        }
    }

    /** The worker in a plain thread of the process (no foreground service, no notification). */
    static void startUnmanaged(Context c) {
        final Context cc = c.getApplicationContext();
        new Thread(() -> drain(cc, null), "downloads").start();
    }

    /** Resumes what a kill left in the queue (called when the app starts). */
    static void resume(Context c) {
        if (!queue(c).isEmpty() && !running.get()) start(c);
    }

    static void cancelAll(Context c) {
        List<Job> was;
        synchronized (LOCK) { was = readQueue(c); writeQueue(c, new ArrayList<Job>()); }       // the queue first: a worker that sees the cancel finds it empty
        cancel = true;
        java.util.HashSet<String> seen = new java.util.HashSet<>();
        for (Job j : was) if (seen.add(j.album)) OfflineStore.cleanPartials(c, j.album);          // unfinished copies of what will not come
    }

    /** Removes an album from the queue and from the phone. */
    static void removeAlbum(Context c, String album) {
        synchronized (LOCK) {
            List<Job> q = readQueue(c);
            for (java.util.Iterator<Job> it = q.iterator(); it.hasNext();) if (it.next().album.equals(album)) it.remove();
            writeQueue(c, q);
        }
        if (album.equals(curAlbum)) cancel = true;
        List<String> ids = new ArrayList<>();
        ids.add(album);
        OfflineStore.remove(c, ids, false);
    }

    static void removeTrack(Context c, String album, String key) {
        OfflineStore.removeTrack(c, album, key);
    }

    static void removeSmart(Context c) { OfflineStore.removeSmart(c); }

    static void removeAll(Context c) { cancelAll(c); OfflineStore.removeAll(c); }

    // ---------------------------------------------------------------- state for the screens and the page

    static String stateJson(Context c, String album) {
        try {
            JSONObject o = new JSONObject();
            o.put("quality", quality(c)).put("limit", limit(c)).put("used", OfflineStore.used(c)).put("smartUsed", OfflineStore.usedBy(c, true))
                    .put("free", freeBytes(c)).put("wifiOnly", wifiOnly(c)).put("smart", smartOn(c)).put("levels", new JSONArray(java.util.Arrays.asList(LEVELS)))
                    .put("running", running.get()).put("error", error).put("errorAlbum", errorAlbum);
            if (running.get()) o.put("active", new JSONObject().put("album", curAlbum).put("key", curKey).put("title", curTitle).put("done", curDone).put("total", curTotal)
                    .put("albumDone", albumDone).put("albumTotal", albumTotal));
            JSONArray q = new JSONArray();
            for (Job j : queue(c)) q.put(new JSONObject().put("album", j.album).put("key", j.key == null ? JSONObject.NULL : j.key).put("origin", j.origin));
            o.put("queue", q);
            if (album != null && !album.isEmpty()) {
                JSONObject tr = new JSONObject();
                for (OfflineStore.Entry e : OfflineStore.all(c)) if (e.album.equals(album)) tr.put(e.key, e.origin);
                o.put("tracks", tr);
            } else {
                o.put("albums", OfflineStore.summary(c));
            }
            return o.toString();
        } catch (Exception e) {
            return "{}";
        }
    }

    /** Saves {quality?, wifiOnly?, smart?} (the page's Settings > This phone > Downloads); returns the state like stateJson. */
    static String saveSettings(Context c, String json, String album) {
        try {
            JSONObject o = new JSONObject(json == null ? "{}" : json);
            if (o.has("quality")) setQuality(c, o.optString("quality"));
            if (o.has("wifiOnly")) { setWifiOnly(c, o.optBoolean("wifiOnly", true)); if (smartActive(c)) SmartDownloadJob.schedule(c); }
            if (o.has("smart")) setSmart(c, o.optBoolean("smart"), smartLimit(c), smartCharging(c), smartIdle(c), smartSources(c));
        } catch (Exception e) { Diag.error("saveSettings", e); }
        return stateJson(c, album);
    }

    static boolean active() { return running.get(); }

    /** True when the queue waits for Wi-Fi or the network (the last worker stopped for that). */
    static boolean waitingForNetwork(Context c) { return ("wifi".equals(error) || "network".equals(error)) && !queue(c).isEmpty(); }

    static String progressText(Context c) {
        return curTitle.isEmpty() ? "" : curTitle + (albumTotal > 0 ? " " + Math.min(100, albumDone * 100 / albumTotal) + " %" : "");
    }

    // ---------------------------------------------------------------- the worker

    interface Stop extends DrainCore.Stop { }

    /**
     * Goes through the queue until it is empty, a job must wait, or `stop` says so. Blocking; one worker at a time (DrainCore: it
     * looks at the queue again after letting go, so nothing queued meanwhile is lost). A wait for Wi-Fi or the network is picked up
     * again by a one-shot job of the system's scheduler, under the right network condition.
     */
    static void drain(final Context ctx, final Stop stop) {
        final Context c = ctx.getApplicationContext();
        DrainCore.drain(running, stop, new DrainCore.Host() {
            public boolean empty() { synchronized (LOCK) { return readQueue(c).isEmpty(); } }
            public boolean cancelled() { return cancel; }
            public void clearCancel() { cancel = false; }
            public void finished() { curAlbum = ""; curKey = ""; curTitle = ""; }
            public void waiting() {
                if ("wifi".equals(error) || "network".equals(error)) SmartDownloadJob.scheduleResume(c, "wifi".equals(error));
            }
            public boolean step() {
                Job j;
                synchronized (LOCK) {
                    List<Job> q = readQueue(c);
                    if (q.isEmpty()) return true;
                    j = q.get(0);
                }
                boolean done;
                try {
                    done = runJob(c, j, stop);
                } catch (Throwable t) {
                    Diag.error("download " + j.album, t);
                    error = "failed";
                    errorAlbum = j.album;
                    done = true;
                }
                if (done) synchronized (LOCK) {
                    List<Job> q = readQueue(c);
                    for (java.util.Iterator<Job> it = q.iterator(); it.hasNext();) { Job x = it.next(); if (x.album.equals(j.album) && (x.key == null ? j.key == null : x.key.equals(j.key))) { it.remove(); break; } }
                    writeQueue(c, q);
                }
                return done;                                             // false: waiting for Wi-Fi or the server, it stays queued
            }
        });
    }

    private static JSONObject getJson(Context c, String path, int max) throws IOException {
        HttpsURLConnection h = RemoteClient.request(c, "GET", path, null, null, 8000, 30000);
        int code = h.getResponseCode();
        byte[] b = RemoteClient.body(h, max);
        if (code != 200) throw new DownloadCore.Refused(code);
        try { return new JSONObject(new String(b, "UTF-8")); } catch (org.json.JSONException e) { throw new IOException("bad_json"); }
    }

    /** The transport of DownloadCore over the paired connection. */
    static DownloadCore.Transport transport(final Context c) {
        return (path, from, ifRange) -> {
            java.util.ArrayList<String> hdr = new java.util.ArrayList<>();
            if (from > 0) { hdr.add("Range"); hdr.add("bytes=" + from + "-"); }
            if (ifRange != null) { hdr.add("If-Range"); hdr.add(ifRange); }
            HttpsURLConnection h = RemoteClient.request(c, "GET", path, hdr.toArray(new String[0]), null, 8000, 60000);
            DownloadCore.Reply r = new DownloadCore.Reply();
            r.status = h.getResponseCode();
            try { String ra = h.getHeaderField("Retry-After"); r.retryAfterSec = ra == null ? 0 : Integer.parseInt(ra.trim()); } catch (NumberFormatException e) { r.retryAfterSec = 0; }
            r.sha = h.getHeaderField("X-OUM-SHA256");
            r.etag = h.getHeaderField("ETag");
            r.source = h.getHeaderField("X-OUM-Source");
            r.delivered = h.getHeaderField("X-OUM-Delivered");
            r.contentType = h.getContentType();
            String cr = h.getHeaderField("Content-Range");
            if (cr != null) {
                java.util.regex.Matcher m = java.util.regex.Pattern.compile("bytes (\\d+)-(\\d+)/(\\d+)").matcher(cr);
                if (m.find()) { r.rangeStart = Long.parseLong(m.group(1)); r.rangeTotal = Long.parseLong(m.group(3)); }
            }
            String cl = h.getHeaderField("Content-Length");
            try { r.contentLength = cl == null ? -1 : Long.parseLong(cl.trim()); } catch (NumberFormatException e) { r.contentLength = -1; }
            if (r.status == 200 || r.status == 206) r.body = h.getInputStream();
            else {
                try { r.error = new String(RemoteClient.body(h, 4096), "UTF-8"); } catch (IOException ignored) { /* the status is what matters */ }
                r.body = new java.io.ByteArrayInputStream(new byte[0]);
            }
            return r;
        };
    }

    static String extension(String contentType) {
        String t = contentType == null ? "" : contentType.toLowerCase(java.util.Locale.ROOT);
        if (t.contains("flac")) return ".flac";
        if (t.contains("ogg")) return ".ogg";
        if (t.contains("mpeg")) return ".mp3";
        if (t.contains("mp4")) return ".m4a";
        if (t.contains("aac")) return ".aac";
        if (t.contains("wav")) return ".wav";
        return ".bin";
    }

    /** Evicts the oldest smart albums (OfflinePolicy.evictFor: unprotected, not `album`) so that `need` more bytes fit. True when something went. */
    private static boolean makeRoom(Context c, String album, long need) {
        List<String> ev = OfflinePolicy.evictFor(new ArrayList<OfflinePolicy.Track>(OfflineStore.all(c)), OfflineStore.lastPlayed(c), System.currentTimeMillis(), limit(c), need, album);
        if (ev.isEmpty()) return false;
        OfflineStore.remove(c, ev, true);
        return true;
    }

    /** One job. True when it is finished (done or given up), false when it must wait (Wi-Fi, server). */
    private static boolean runJob(final Context c, Job j, final Stop stop) throws IOException {
        if (wifiOnly(c) && metered(c)) { error = "wifi"; errorAlbum = ""; return false; }
        if (!RemoteClient.paired(c)) { error = "not_paired"; return false; }
        final String level = quality(c);
        curAlbum = j.album; curKey = j.key == null ? "" : j.key; curTitle = ""; curDone = 0; curTotal = 0; albumDone = 0; albumTotal = 0;
        JSONObject album;
        JSONObject sizes;
        try {
            album = getJson(c, "/api/album/" + j.album, 4 << 20);
            sizes = getJson(c, "/r/v1/size/" + j.album + "?q=" + level, 1 << 20);
        } catch (DownloadCore.Refused r) {
            error = "refused_" + r.status; errorAlbum = j.album;
            return true;
        } catch (IOException e) {
            error = "network"; errorAlbum = "";
            return false;
        }
        error = ""; errorAlbum = "";
        curTitle = album.optString("title", "");
        // the tracks wanted, in the page's order, with what the server will deliver for each
        java.util.Map<String, Long> bytes = new java.util.HashMap<>();
        JSONArray st = sizes.optJSONArray("tracks");
        for (int i = 0; st != null && i < st.length(); i++) bytes.put(st.optJSONObject(i).optString("key"), st.optJSONObject(i).optLong("bytes"));
        List<JSONObject> trackJson = new ArrayList<>();
        JSONArray discs = album.optJSONArray("discs");
        for (int i = 0; discs != null && i < discs.length(); i++) {
            JSONObject disc = discs.optJSONObject(i);
            JSONArray ts = disc == null ? null : disc.optJSONArray("tracks");
            for (int k = 0; ts != null && k < ts.length(); k++) trackJson.add(ts.optJSONObject(k));
        }
        JSONArray files = album.optJSONArray("tracks");
        for (int i = 0; files != null && i < files.length(); i++) trackJson.add(files.optJSONObject(i));
        final List<JSONObject> todo = new ArrayList<>();
        long need = 0;
        for (JSONObject t : trackJson) {
            String key = t == null ? "" : t.optString("key");
            if (!RemotePaths.validKey(key) || !bytes.containsKey(key) || (j.key != null && !j.key.equals(key))) continue;
            OfflineStore.Entry have = OfflineStore.find(c, j.album, key);
            if (have != null) {
                if (OfflinePolicy.MANUAL.equals(j.origin) && have.smart()) { have.origin = OfflinePolicy.MANUAL; OfflineStore.put(c, have); }
                continue;                                              // already here: kept at the level it was downloaded at
            }
            todo.add(t);
            need += bytes.get(key);
        }
        long used = OfflineStore.used(c);
        boolean smart = OfflinePolicy.SMART.equals(j.origin);
        if (!smart && !OfflinePolicy.fits(limit(c), used, need)) makeRoom(c, j.album, need);       // a manual download beats the smart ones
        used = OfflineStore.used(c);
        if (!OfflinePolicy.fits(limit(c), used, need) || (smart && !OfflinePolicy.fits(OfflinePolicy.smartBudget(limit(c), OfflineStore.usedBy(c, false), smartLimit(c)), OfflineStore.usedBy(c, true), need))) {
            error = "limit"; errorAlbum = j.album;
            return true;
        }
        if (need + RESERVE > freeBytes(c)) { error = "space"; errorAlbum = j.album; return true; }
        byte[] cover = RemoteProxy.fetch(c, "/api/cover/" + j.album + "?s=600");
        if (!todo.isEmpty() || OfflineStore.hasAlbum(c, j.album)) OfflineStore.saveAlbum(c, j.album, album.toString(), cover);
        albumTotal = need;
        final DownloadCore.Control ctl = new DownloadCore.Control() {
            public boolean cancelled() { return cancel || (stop != null && stop.stopped()); }
            public void sleep(long ms) throws InterruptedException { Thread.sleep(ms); }
            public void progress(long done, long total) { curDone = done; curTotal = total; }
        };
        for (JSONObject t : todo) {
            String key = t.optString("key");
            long size = bytes.get(key);
            if (ctl.cancelled()) return !(stop != null && stop.stopped());
            if (!OfflinePolicy.fits(limit(c), OfflineStore.used(c), size) && (smart || !makeRoom(c, j.album, size) || !OfflinePolicy.fits(limit(c), OfflineStore.used(c), size))) { error = "limit"; errorAlbum = j.album; return true; }
            curKey = key; curDone = 0; curTotal = size;
            String name = j.album + "_" + key.replace(':', '_') + "_" + level;
            DownloadCore.Result res = null;
            int shaFails = 0;
            for (int attempt = 0; attempt < 6 && res == null; attempt++) {
                try {
                    res = DownloadCore.fetch(transport(c), "/r/v1/download/" + j.album + "/" + key + "?q=" + level, OfflineStore.files(c), name + ".dl", ctl, MAX_WAIT_MS);
                } catch (DownloadCore.Cancelled e) {
                    if (stop != null && stop.stopped()) return false;            // the job was stopped: it stays queued, the partial file stays for the resume
                    DownloadCore.discard(OfflineStore.files(c), name + ".dl");
                    return true;
                } catch (DownloadCore.ShaMismatch e) {
                    if (++shaFails > 1) { error = "sha"; errorAlbum = j.album; return true; }
                } catch (DownloadCore.Refused e) {
                    error = e.reason.isEmpty() ? "refused_" + e.status : e.reason; errorAlbum = j.album;
                    res = null;
                    break;
                } catch (IOException e) {
                    Diag.record("download " + j.album + "/" + key + ": " + e);
                    RemoteClient.failed();
                    if (attempt >= 5) { error = "network"; errorAlbum = ""; return false; }
                    try { Thread.sleep(Math.min(30000, 2000L << attempt)); } catch (InterruptedException ie) { Thread.currentThread().interrupt(); return false; }
                    if (wifiOnly(c) && metered(c)) { error = "wifi"; return false; }
                }
            }
            if (res == null) continue;
            // the file carries its final name only now, from the content type of the answer
            File dir = OfflineStore.files(c);
            String finalName = name + extension(res.contentType);
            File dest = new File(dir, finalName);
            if (dest.exists()) dest.delete();
            if (!res.file.renameTo(dest)) { res.file.delete(); error = "storage"; errorAlbum = j.album; return true; }
            OfflineStore.Entry e = new OfflineStore.Entry(j.album, key, level, j.origin, dest.length(), System.currentTimeMillis());
            e.file = finalName; e.sha = res.sha; e.source = res.source == null ? "" : res.source; e.delivered = res.delivered == null ? "" : res.delivered;
            e.title = t.optString("title", ""); e.duration = t.optDouble("duration", 0);
            OfflineStore.put(c, e);
            albumDone += dest.length();
        }
        return true;
    }
}
