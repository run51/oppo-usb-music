package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

/**
 * Tracks the phone has played, sent to the server (POST /r/v1/played {album, key, at, seconds}) so that the listening
 * history at home shows them. Kept in the preferences until the server has taken them: a phone with no network at the
 * time sends them later (at the next track, when the network comes back, when the app starts). A refusal that asking
 * again cannot change (400, 404) drops the entry; the server accepts a time up to 14 days old.
 */
final class PlayedLog {
    private static final String PREFS = "remote_played";
    private static final String KEY = "queue";
    private static final int MAX = 300;
    private static final ExecutorService IO = Executors.newSingleThreadExecutor();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static boolean flushing, scheduled;
    private static int failures;

    private PlayedLog() {}

    private static SharedPreferences prefs(Context c) {
        return c.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static synchronized JSONArray load(Context c) {
        try { return new JSONArray(prefs(c).getString(KEY, "[]")); } catch (Exception e) { return new JSONArray(); }
    }

    private static synchronized void save(Context c, JSONArray a) {
        prefs(c).edit().putString(KEY, a.toString()).apply();
    }

    /** Forgets everything waiting (unpairing, or pairing with another server): it belongs to the server it was played for. */
    static void clear(Context c) {
        synchronized (PlayedLog.class) {
            prefs(c).edit().clear().commit();
            failures = 0;
        }
    }

    static void add(Context c, String album, String key, long atSec, double seconds) {
        if (!RemotePaths.validId(album) || !RemotePaths.validKey(key)) return;
        if (RemoteClient.endpoint(c.getApplicationContext()) == null) return;           // not paired: nobody to tell
        synchronized (PlayedLog.class) {
            JSONArray a = load(c), out = new JSONArray();
            try {
                int skip = Math.max(0, a.length() + 1 - MAX);
                for (int i = skip; i < a.length(); i++) out.put(a.get(i));
                out.put(new JSONObject().put("album", album).put("key", key).put("at", atSec).put("seconds", Math.round(seconds * 10) / 10.0));
            } catch (Exception e) {
                return;
            }
            save(c, out);
        }
        flush(c);
    }

    static synchronized int pending(Context c) { return load(c).length(); }

    /** Sends what is waiting, in order, on a worker thread; stops at the first failure and tries again later. */
    static void flush(final Context ctx) {
        final Context c = ctx.getApplicationContext();
        synchronized (PlayedLog.class) {
            if (flushing || RemoteClient.endpoint(c) == null) return;
            flushing = true;
        }
        IO.execute(() -> {
            boolean retry = false;
            try {
                while (true) {
                    JSONObject first;
                    synchronized (PlayedLog.class) {
                        JSONArray a = load(c);
                        if (a.length() == 0) break;
                        first = a.optJSONObject(0);
                        if (first == null || first.optLong("at") < System.currentTimeMillis() / 1000 - 13L * 86400) { drop(c); continue; }
                    }
                    int code = send(c, first);
                    if (code == 200 || code == 400 || code == 404) { drop(c); failures = 0; }
                    else { retry = true; break; }
                }
            } finally {
                synchronized (PlayedLog.class) { flushing = false; }
            }
            if (retry) later(c);
        });
    }

    private static synchronized void drop(Context c) {
        JSONArray a = load(c), out = new JSONArray();
        try { for (int i = 1; i < a.length(); i++) out.put(a.get(i)); } catch (Exception ignored) { /* kept as is */ }
        save(c, out);
    }

    private static int send(Context c, JSONObject entry) {
        try {
            HttpsURLConnection h = RemoteClient.request(c, "POST", "/r/v1/played", null, entry.toString().getBytes("UTF-8"), 6000, 10000);
            int code = h.getResponseCode();
            RemoteClient.body(h, 4096);
            return code;
        } catch (Exception e) {
            return 0;
        }
    }

    private static void later(final Context c) {
        synchronized (PlayedLog.class) {
            if (scheduled) return;
            scheduled = true;
        }
        long wait = Math.min(600, 15L << Math.min(failures++, 6)) * 1000L;
        MAIN.postDelayed(() -> {
            synchronized (PlayedLog.class) { scheduled = false; }
            flush(c);
        }, wait);
    }
}
