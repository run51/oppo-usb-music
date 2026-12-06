package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

/**
 * The heart on an album, "Listen later", or a smart list on the home page (the same call and queue, another path and queue): POST
 * /r/v1/favorite or /r/v1/later {album, on}, /r/v1/lists {list, on}. The choice is kept in the preferences until the
 * server has taken it (a phone with no network sends it later: at the next choice, when the app starts, on a timer), one entry
 * per album (the last choice wins; the call is idempotent). A refusal that asking again cannot change (400, 404) drops the entry;
 * 429 and network errors keep it. The queue logic is in RemotePaths (plain JVM tests).
 */
final class FavoriteLog {
    /** The hearts, and the Listen later list. */
    static final FavoriteLog FAVORITES = new FavoriteLog("remote_favorites", "/r/v1/favorite", "album");
    static final FavoriteLog LATER = new FavoriteLog("remote_later", "/r/v1/later", "album");
    /** "Show on the home page" of a smart list: POST /r/v1/lists {list, on} (the id queued is the list's). */
    static final FavoriteLog SMART_HOME = new FavoriteLog("remote_smart_home", "/r/v1/lists", "list");

    private static final String KEY = "queue";
    private static final int MAX = 200;
    private static final ExecutorService IO = Executors.newSingleThreadExecutor();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private final String prefsName, path, key;
    private boolean flushing, scheduled;
    private int failures;

    private FavoriteLog(String prefsName, String path, String key) {
        this.prefsName = prefsName;
        this.path = path;
        this.key = key;
    }

    private SharedPreferences prefs(Context c) {
        return c.getApplicationContext().getSharedPreferences(prefsName, Context.MODE_PRIVATE);
    }

    private synchronized String load(Context c) { return prefs(c).getString(KEY, ""); }

    private synchronized void save(Context c, String q) { prefs(c).edit().putString(KEY, q).apply(); }

    /** Forgets everything waiting (unpairing, another server): it belongs to the server it was chosen on. */
    void clear(Context c) {
        synchronized (this) {
            prefs(c).edit().clear().commit();
            failures = 0;
        }
    }

    /** Queues a choice and tries to send it now. Returns false when it cannot be kept (bad id, not paired). */
    boolean add(Context c, String album, boolean on) {
        if (!RemotePaths.validId(album) || RemoteClient.endpoint(c.getApplicationContext()) == null) return false;
        synchronized (this) { save(c, RemotePaths.favoriteQueueAdd(load(c), album, on, MAX)); }
        flush(c);
        return true;
    }

    /** What the server has not taken yet, as JSON {"<album>":true|false}: the page lays it over the server's list. */
    String pendingJson(Context c) { return RemotePaths.favoritePendingJson(load(c)); }

    void flush(final Context ctx) {
        final Context c = ctx.getApplicationContext();
        synchronized (this) {
            if (flushing || RemoteClient.endpoint(c) == null) return;
            flushing = true;
        }
        IO.execute(() -> {
            boolean retry = false;
            try {
                while (true) {
                    String first;
                    synchronized (this) {
                        java.util.List<String> q = RemotePaths.favoriteQueue(load(c));
                        if (q.isEmpty()) break;
                        first = q.get(0);
                    }
                    int code = send(c, first.substring(0, 12), first.endsWith("1"));
                    if (code == 200 || code == 400 || code == 404) {
                        synchronized (this) {
                            String now = load(c);
                            java.util.List<String> q = RemotePaths.favoriteQueue(now);
                            if (!q.isEmpty() && q.get(0).equals(first)) save(c, RemotePaths.favoriteQueueDrop(now));   // else a newer choice replaced it: that one goes next
                        }
                        failures = 0;
                    } else { retry = true; break; }
                }
            } finally {
                synchronized (this) { flushing = false; }
            }
            if (retry) later(c);
        });
    }

    private int send(Context c, String album, boolean on) {
        try {
            HttpsURLConnection h = RemoteClient.request(c, "POST", path, null, RemotePaths.queueBody(key, album, on).getBytes("UTF-8"), 6000, 10000);
            int code = h.getResponseCode();
            RemoteClient.body(h, 4096);
            return code;
        } catch (Exception e) {
            return 0;
        }
    }

    private void later(final Context c) {
        synchronized (this) {
            if (scheduled) return;
            scheduled = true;
        }
        long wait = Math.min(600, 15L << Math.min(failures++, 6)) * 1000L;
        MAIN.postDelayed(() -> {
            synchronized (this) { scheduled = false; }
            flush(c);
        }, wait);
    }
}
