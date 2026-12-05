package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

/**
 * The heart on an album, from the phone: POST /r/v1/favorite {album, on}. The choice is kept in the preferences until the
 * server has taken it (a phone with no network sends it later: at the next choice, when the app starts, on a timer), one entry
 * per album (the last choice wins; the call is idempotent). A refusal that asking again cannot change (400, 404) drops the entry;
 * 429 and network errors keep it. The queue logic is in RemotePaths (plain JVM tests).
 */
final class FavoriteLog {
    private static final String PREFS = "remote_favorites";
    private static final String KEY = "queue";
    private static final int MAX = 200;
    private static final ExecutorService IO = Executors.newSingleThreadExecutor();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static boolean flushing, scheduled;
    private static int failures;

    private FavoriteLog() {}

    private static SharedPreferences prefs(Context c) {
        return c.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static synchronized String load(Context c) { return prefs(c).getString(KEY, ""); }

    private static synchronized void save(Context c, String q) { prefs(c).edit().putString(KEY, q).apply(); }

    /** Forgets everything waiting (unpairing, another server): it belongs to the server it was chosen on. */
    static void clear(Context c) {
        synchronized (FavoriteLog.class) {
            prefs(c).edit().clear().commit();
            failures = 0;
        }
    }

    /** Queues a choice and tries to send it now. Returns false when it cannot be kept (bad id, not paired). */
    static boolean add(Context c, String album, boolean on) {
        if (!RemotePaths.validId(album) || RemoteClient.endpoint(c.getApplicationContext()) == null) return false;
        synchronized (FavoriteLog.class) { save(c, RemotePaths.favoriteQueueAdd(load(c), album, on, MAX)); }
        flush(c);
        return true;
    }

    /** What the server has not taken yet, as JSON {"<album>":true|false}: the page lays it over the server's list. */
    static String pendingJson(Context c) { return RemotePaths.favoritePendingJson(load(c)); }

    static void flush(final Context ctx) {
        final Context c = ctx.getApplicationContext();
        synchronized (FavoriteLog.class) {
            if (flushing || RemoteClient.endpoint(c) == null) return;
            flushing = true;
        }
        IO.execute(() -> {
            boolean retry = false;
            try {
                while (true) {
                    String first;
                    synchronized (FavoriteLog.class) {
                        java.util.List<String> q = RemotePaths.favoriteQueue(load(c));
                        if (q.isEmpty()) break;
                        first = q.get(0);
                    }
                    int code = send(c, first.substring(0, 12), first.endsWith("1"));
                    if (code == 200 || code == 400 || code == 404) {
                        synchronized (FavoriteLog.class) {
                            String now = load(c);
                            java.util.List<String> q = RemotePaths.favoriteQueue(now);
                            if (!q.isEmpty() && q.get(0).equals(first)) save(c, RemotePaths.favoriteQueueDrop(now));   // else a newer choice replaced it: that one goes next
                        }
                        failures = 0;
                    } else { retry = true; break; }
                }
            } finally {
                synchronized (FavoriteLog.class) { flushing = false; }
            }
            if (retry) later(c);
        });
    }

    private static int send(Context c, String album, boolean on) {
        try {
            HttpsURLConnection h = RemoteClient.request(c, "POST", "/r/v1/favorite", null, RemotePaths.favoriteBody(album, on).getBytes("UTF-8"), 6000, 10000);
            int code = h.getResponseCode();
            RemoteClient.body(h, 4096);
            return code;
        } catch (Exception e) {
            return 0;
        }
    }

    private static void later(final Context c) {
        synchronized (FavoriteLog.class) {
            if (scheduled) return;
            scheduled = true;
        }
        long wait = Math.min(600, 15L << Math.min(failures++, 6)) * 1000L;
        MAIN.postDelayed(() -> {
            synchronized (FavoriteLog.class) { scheduled = false; }
            flush(c);
        }, wait);
    }
}
