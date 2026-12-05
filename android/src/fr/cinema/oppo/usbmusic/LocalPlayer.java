package fr.cinema.oppo.usbmusic;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.drawable.Icon;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.MediaMetadata;
import android.media.MediaPlayer;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Playback on the phone in remote mode (phase 1 of the design: MediaPlayer over a MediaDataSource that reads through
 * RemoteClient). One queue, one track at a time, the next one prepared in advance when it is an original (near-gapless:
 * setNextMediaPlayer). Converted tracks are progressive FLAC of unknown size: the player cannot seek them, so a seek (and a
 * resume after a long pause) opens a new stream at &t= and the reported position is that offset plus the player's.
 * Everything here runs on the main thread; network work runs on the IO pool and comes back by post().
 * The service (PlaybackService) is what keeps the process alive and shows the notification.
 */
final class LocalPlayer {
    private static final String PREFS = "local_player";
    private static final String CHANNEL = "local_playback";
    private static final int NOTIFICATION_ID = 2;
    private static final long TICK_MS = 1000;
    private static final long PAUSE_RELEASE_MS = 15000;      // a paused conversion holds a server slot: closed after this
    private static final long[] BACKOFF_MS = { 1000, 2000, 4000, 8000, 15000, 15000, 15000, 15000, 15000, 15000 };
    private static final ExecutorService IO = Executors.newCachedThreadPool();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private static LocalPlayer instance;
    private static volatile boolean active;
    private static volatile String lastJson = "{\"state\":\"idle\"}";

    /** The last state pushed to the page, for the crash report. */
    static String lastState() { return lastJson; }

    /** Pushes the state to the page. Set by the activity, on the main thread. */
    interface Listener { void onState(String json); }

    private static Listener listener;

    static void setListener(Listener l) { listener = l; }

    /** Removes the listener only if it is still this one (a new screen may have set its own meanwhile). */
    static void clearListener(Listener l) { if (listener == l) listener = null; }

    /** True while a session exists on the phone (playing or paused): the OPPO's own controls stay out of the way and the volume keys are the phone's. */
    static boolean active() { return active; }

    static synchronized LocalPlayer get(Context c) {
        if (instance == null) instance = new LocalPlayer(c.getApplicationContext());
        return instance;
    }

    /** Unpairing: nothing may keep playing or be remembered from the server it was paired with. */
    static void stopAndForget(final Context c) {
        MAIN.post(() -> {
            LocalPlayer p = get(c);
            p.stopSession(true);
        });
    }

    // ---------------------------------------------------------------- model

    static final class Item {
        String album = "", key = "", title = "", artist = "", albumTitle = "", cover = "", mode = "";
        long durationMs;
        String format = "";
        int rate, bits, channels;

        static Item from(JSONObject o) {
            Item i = new Item();
            i.album = o.optString("album", "");
            i.key = o.optString("key", "");
            i.title = o.optString("title", "");
            i.artist = o.optString("artist", "");
            i.albumTitle = o.optString("albumTitle", "");
            i.cover = o.optString("cover", "");
            i.mode = o.optString("mode", "");
            i.durationMs = Math.round(o.optDouble("duration", 0) * 1000);
            JSONObject s = o.optJSONObject("source");
            if (s != null) {
                i.format = s.optString("format", "");
                i.rate = s.optInt("rate", 0);
                i.bits = s.optInt("bits", 0);
                i.channels = s.optInt("channels", 0);
            }
            return i;
        }

        JSONObject json() throws org.json.JSONException {
            JSONObject o = new JSONObject().put("album", album).put("key", key).put("title", title).put("artist", artist)
                    .put("albumTitle", albumTitle).put("cover", cover).put("mode", mode).put("duration", durationMs / 1000.0);
            if (!format.isEmpty()) o.put("source", new JSONObject().put("format", format).put("rate", rate).put("bits", bits).put("channels", channels));
            return o;
        }

        boolean valid() { return RemotePaths.validId(album) && RemotePaths.validKey(key); }
    }

    /** One track being played or prepared: its player, its source, where its stream starts. */
    private final class Seg {
        final int index;
        final Item item;
        final int gen;
        StreamSource src;
        MediaPlayer mp;
        boolean prepared, started, suspended, chained, reported;
        long offsetMs, durationMs, playedMs;
        long startMs;
        boolean pendingStart;            // prepared, seeking to its start position first
        String level = "orig";           // the playback level this segment's stream was asked at
        Seg(int index, Item item, int gen) { this.index = index; this.item = item; this.gen = gen; }
    }

    private final Context ctx;
    private final SharedPreferences prefs;
    private final AudioManager audio;
    private final List<Item> queue = new ArrayList<>();
    private int index;
    private Seg cur, nxt;
    private int gen;
    private boolean wantPlay, buffering, resumeOnGain, ducked;
    private String error = "";
    private int tries;
    private long posMs, posAt;                 // last sampled position and when (elapsedRealtime)
    private long lastSave;
    private boolean ticking;
    private MediaSession session;
    private PlaybackService service;
    private boolean foreground;
    private PowerManager.WakeLock wake;
    private WifiManager.WifiLock wifi;
    private AudioFocusRequest focusRequest;
    private boolean focusHeld;
    private boolean noisyRegistered;
    private Bitmap art;
    private String artFor = "";
    private final java.util.Map<String, String> prefetched = new java.util.HashMap<>();     // Prefetch.id -> the server's state
    private long prefetchAt;
    private int prefetchPolls;
    private String prefetchLevel;
    private final Runnable tick = new Runnable() { @Override public void run() { onTick(); } };
    private final Runnable suspendRun = new Runnable() { @Override public void run() { suspendConversion(); } };
    private final Runnable retryRun = new Runnable() { @Override public void run() { retryNow(); } };

    private LocalPlayer(Context c) {
        ctx = c;
        prefs = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        audio = (AudioManager) c.getSystemService(Context.AUDIO_SERVICE);
        restore();
        PlayedLog.flush(c);
    }

    // ---------------------------------------------------------------- persistence

    private void save() {
        lastSave = SystemClock.elapsedRealtime();
        if (queue.isEmpty()) { prefs.edit().clear().apply(); return; }
        try {
            JSONArray items = new JSONArray();
            for (Item i : queue) items.put(i.json());
            prefs.edit().putString("queue", items.toString()).putInt("index", index).putLong("pos", position()).apply();
        } catch (Exception ignored) {
            // not saved
        }
    }

    /** After the process died: the queue and the place where it stopped, paused (the person decides to go on). */
    private void restore() {
        try {
            JSONArray items = new JSONArray(prefs.getString("queue", "[]"));
            for (int i = 0; i < items.length(); i++) {
                Item it = Item.from(items.getJSONObject(i));
                if (it.valid()) queue.add(it);
            }
            index = Math.max(0, Math.min(prefs.getInt("index", 0), queue.size() - 1));
            posMs = prefs.getLong("pos", 0);
        } catch (Exception e) {
            queue.clear();
        }
        publish(false);
    }

    // ---------------------------------------------------------------- commands (main thread)

    void playQueue(String json) {
        try {
            JSONObject o = new JSONObject(json);
            JSONArray items = o.getJSONArray("items");
            List<Item> next = new ArrayList<>();
            int start = o.optInt("index", 0);
            for (int i = 0; i < items.length() && next.size() < 500; i++) {
                Item it = Item.from(items.getJSONObject(i));
                if (!it.valid()) { if (i < start) start--; continue; }
                next.add(it);
            }
            if (next.isEmpty()) return;
            queue.clear();
            queue.addAll(next);
            prefetched.clear(); prefetchPolls = 0; prefetchAt = 0; prefetchLevel = null;
            tries = 0;
            startItem(Math.max(0, Math.min(start, queue.size() - 1)), 0, true);
        } catch (Exception e) {
            error = "bad_queue";
            publish(false);
        }
    }

    void play() {
        if (queue.isEmpty()) return;
        if (wantPlay && buffering && error.isEmpty()) return;        // already on its way
        wantPlay = true;
        MAIN.removeCallbacks(suspendRun);
        if (cur == null || cur.suspended || cur.mp == null) { tries = 0; startItem(index, posMs, true); return; }
        if (error.length() > 0) { tries = 0; startItem(index, position(), true); return; }
        if (cur.prepared && !buffering) beginPlayback(cur);
        publish(true);
    }

    void pause() {
        wantPlay = false;
        resumeOnGain = false;
        MAIN.removeCallbacks(retryRun);
        if (cur != null && cur.mp != null && cur.started) {
            sample();
            try { cur.mp.pause(); } catch (IllegalStateException ignored) { /* not playing */ }
            if (cur.src != null && !cur.src.seekable()) {
                MAIN.removeCallbacks(suspendRun);
                MAIN.postDelayed(suspendRun, PAUSE_RELEASE_MS);
            }
        }
        releaseLocks();
        save();
        publish(true);
    }

    void toggle() { if (wantPlay) pause(); else play(); }

    void next() {
        if (queue.isEmpty()) return;
        if (index + 1 < queue.size()) { tries = 0; startItem(index + 1, 0, true); }
    }

    void prev() {
        if (queue.isEmpty()) return;
        if (position() > 3000 || index == 0) seekTo(0);
        else { tries = 0; startItem(index - 1, 0, true); }
    }

    void seekTo(long ms) {
        if (queue.isEmpty()) return;
        long dur = durationMs();
        ms = RemotePaths.clampSeek(ms, dur);
        posMs = ms; posAt = SystemClock.elapsedRealtime();
        if (cur != null && cur.mp != null && cur.prepared && cur.src != null && cur.src.seekable() && !cur.suspended) {
            buffering = true;
            cur.pendingStart = false;
            try { cur.mp.seekTo((int) ms); } catch (IllegalStateException e) { buffering = false; }
            publish(true);
        } else if (cur == null || cur.suspended || !wantPlay && cur.mp == null) {
            publish(true);                                     // loaded, not started (or a restored session): the place is kept
        } else {
            tries = 0;
            startItem(index, ms, wantPlay);                    // a conversion: a new request at the offset
        }
    }

    void stop() { stopSession(true); }

    /** Ends the session (the queue is forgotten when clear). */
    private void stopSession(boolean clear) {
        gen++;
        MAIN.removeCallbacks(retryRun);
        MAIN.removeCallbacks(suspendRun);
        MAIN.removeCallbacks(tick);
        ticking = false;
        releaseSegs();
        wantPlay = false; buffering = false; error = ""; tries = 0;
        releaseLocks();
        abandonFocus();
        unregisterNoisy();
        if (clear) { queue.clear(); index = 0; posMs = 0; prefs.edit().clear().apply(); }
        active = false;
        publish(false);
        if (session != null) { session.setActive(false); session.release(); session = null; }
        if (service != null) { service.stopForeground(true); service.stopSelf(); service = null; foreground = false; }
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null) nm.cancel(NOTIFICATION_ID);
    }

    // ---------------------------------------------------------------- starting a track

    private void releaseSegs() {
        release(cur); release(nxt);
        cur = null; nxt = null;
    }

    /** Players being released: off the main thread (a release waits for the player's reader thread, which may be on the network). */
    private static final ExecutorService RELEASER = Executors.newCachedThreadPool();

    /**
     * Frees a segment without ever waiting on the main thread: the listeners are cut, the source is closed first (its
     * pending reads fail at once, so the player's reader thread comes back), then the player is released on another thread.
     */
    private void release(Seg s) {
        if (s == null) return;
        final MediaPlayer mp = s.mp;
        final StreamSource src = s.src;
        s.mp = null;
        s.src = null;
        s.prepared = false;
        if (src != null) src.close();
        if (mp != null) {
            try { mp.setOnPreparedListener(null); mp.setOnCompletionListener(null); mp.setOnErrorListener(null); mp.setOnSeekCompleteListener(null); mp.setOnInfoListener(null); } catch (Throwable ignored) { /* released */ }
            try {
                RELEASER.execute(() -> {
                    try { mp.release(); } catch (Throwable e) { Diag.error("release", e); }
                });
            } catch (Throwable e) {
                try { mp.release(); } catch (Throwable ignored) { /* released */ }
            }
        }
    }

    /** A callback from the player or the pool: whatever goes wrong in it is logged, never fatal. */
    private void guarded(String where, Runnable r) {
        try { r.run(); } catch (Throwable t) { Diag.error(where, t); }
    }

    private void startItem(int idx, final long atMs, boolean play) {
        if (idx < 0 || idx >= queue.size()) return;
        MAIN.removeCallbacks(retryRun);
        MAIN.removeCallbacks(suspendRun);
        // the level of a track stays the same while it plays (a seek, a retry); a new track takes the one for the network now,
        // after the track just left has told Automatic how it went
        String keepLevel = cur != null && cur.index == idx ? cur.level : null;
        if (cur != null && cur.index != idx && cur.started) finished(cur);
        releaseSegs();
        final String level = keepLevel != null ? keepLevel : Playback.levelNow(ctx);
        final int g = ++gen;
        index = idx;
        wantPlay = play;
        error = "";
        buffering = true;
        posMs = Math.max(0, atMs); posAt = SystemClock.elapsedRealtime();
        art = null; artFor = "";
        final Item it = queue.get(idx);
        prefetchPolls = 0; prefetchAt = 0; prefetchLevel = null;
        final Seg seg = new Seg(idx, it, g);
        seg.level = level;
        seg.startMs = posMs;
        cur = seg;
        active = true;
        registerNoisy();
        if (play) acquireLocks();
        PlaybackService.start(ctx);
        publish(true);
        if (MediaControls.peek() != null) MediaControls.peek().hide();      // the OPPO's session gives way
        final StreamSource src = new StreamSource(ctx, it.album, it.key, seg.startMs, level);
        seg.src = src;
        IO.execute(() -> {
            StreamSource.Failure failure = null;
            try { src.open(); } catch (StreamSource.Failure f) { failure = f; } catch (java.io.IOException e) { failure = new StreamSource.Failure(String.valueOf(e.getMessage()), 0, 0); }
            catch (Throwable e) { Diag.error("open", e); failure = new StreamSource.Failure("open_failed", 0, 0); }
            final StreamSource.Failure fail = failure;
            MAIN.post(() -> guarded("opened", () -> {
                if (g != gen || cur != seg) { src.close(); return; }
                if (fail != null) openFailed(seg, fail); else prepare(seg);
            }));
        });
    }

    private void prepare(final Seg seg) {
        StreamSource src = seg.src;
        seg.offsetMs = src.offsetMs();
        seg.durationMs = src.durationMs() > 0 ? src.durationMs() : seg.item.durationMs;
        MediaPlayer mp = new MediaPlayer();
        seg.mp = mp;
        try {
            mp.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build());
            mp.setWakeMode(ctx, PowerManager.PARTIAL_WAKE_LOCK);
            mp.setOnPreparedListener(m -> guarded("prepared", () -> { if (live(seg, m)) onPrepared(seg); }));
            mp.setOnCompletionListener(m -> guarded("completion", () -> { if (live(seg, m)) onCompletion(seg); }));
            mp.setOnErrorListener((m, what, extra) -> {
                Diag.record("MediaPlayer error what=" + what + " extra=" + extra + " track " + seg.item.album + "/" + seg.item.key + " delivered=" + seg.item.mode);
                guarded("error", () -> { if (live(seg, m)) onError(seg, what, extra); });
                return true;
            });
            mp.setOnSeekCompleteListener(m -> guarded("seek", () -> { if (live(seg, m)) onSeekComplete(seg); }));
            mp.setOnInfoListener((m, what, extra) -> {
                guarded("info", () -> {
                    if (live(seg, m) && seg == cur && seg.started) {
                        if (what == MediaPlayer.MEDIA_INFO_BUFFERING_START) {
                            buffering = true; sample(); publish(true);
                            if (seg.src != null && wantPlay && PlaybackLevels.measurable(seg.src.cache(), seg.src.dst(), seg.src.rate())) Playback.AUTO.underrun(seg.src.bps());      // the level was too much for the network: lower next track
                        }
                        else if (what == MediaPlayer.MEDIA_INFO_BUFFERING_END) { buffering = false; sample(); publish(true); }
                    }
                });
                return false;
            });
            mp.setDataSource(src);
            mp.prepareAsync();
        } catch (Exception e) {
            onError(seg, MediaPlayer.MEDIA_ERROR_UNKNOWN, 0);
        }
    }

    /** A callback is for this segment's current player (not a released or replaced one) and of the current generation. */
    private boolean live(Seg seg, MediaPlayer m) {
        return seg.mp == m && m != null && (seg.gen == gen);
    }

    private void onPrepared(Seg seg) {
        if (seg == nxt) { nextPrepared(seg); return; }
        if (seg != cur || seg.gen != gen || seg.mp == null) return;
        seg.prepared = true;
        if (seg.src.seekable()) {
            try { int d = seg.mp.getDuration(); if (d > 0) seg.durationMs = d; } catch (IllegalStateException ignored) { /* kept */ }
        }
        art(seg.item);
        if (seg.src.seekable() && seg.startMs > 0) {          // an original: the start position is a seek of the player
            seg.pendingStart = true;
            try { seg.mp.seekTo((int) seg.startMs); } catch (IllegalStateException e) { seg.pendingStart = false; beginPlayback(seg); }
        } else beginPlayback(seg);
    }

    private void onSeekComplete(Seg seg) {
        if (seg != cur || seg.gen != gen) return;
        buffering = false;
        sample();
        if (seg.pendingStart) { seg.pendingStart = false; beginPlayback(seg); }
        else publish(true);
    }

    private void beginPlayback(Seg seg) {
        buffering = false;
        error = "";
        if (wantPlay && seg.mp != null) {
            if (!requestFocus()) { wantPlay = false; publish(true); return; }
            try {
                seg.mp.setVolume(ducked ? 0.3f : 1f, ducked ? 0.3f : 1f);
                seg.mp.start();
                seg.started = true;
                tries = 0;
                acquireLocks();
            } catch (IllegalStateException e) { onError(seg, MediaPlayer.MEDIA_ERROR_UNKNOWN, 0); return; }
        }
        sample();
        startTick();
        save();
        publish(true);
    }

    // ---------------------------------------------------------------- the next track (near-gapless for originals)

    private void maybePrepareNext() {
        if (nxt != null || cur == null || !cur.started || !cur.prepared || index + 1 >= queue.size()) return;     // not before this one plays
        final Item it = queue.get(index + 1);
        final String level = prefetchLevel != null ? prefetchLevel : cur.level;
        if (!"ready".equals(prefetched.get(Prefetch.id(it.album, it.key, level)))) return;     // only what the server has ready: a conversion would hold a slot for nothing
        final Seg seg = new Seg(index + 1, it, gen);
        seg.level = level;
        nxt = seg;
        final StreamSource src = new StreamSource(ctx, it.album, it.key, 0, level);
        seg.src = src;
        final int g = gen;
        IO.execute(() -> {
            boolean ok = true;
            try { src.open(); if (!src.seekable()) ok = false; } catch (Throwable e) { ok = false; }
            final boolean good = ok;
            MAIN.post(() -> guarded("next opened", () -> {
                if (g != gen || nxt != seg) { src.close(); return; }
                if (!good) { release(seg); nxt = null; return; }
                prepareNextPlayer(seg);
            }));
        });
    }

    /** A track was left (ended, or skipped): Automatic learns how it went, and a step down it asked for applies from the next one. */
    private void finished(Seg seg) {
        Item it = seg.item;
        if (it == null) return;
        boolean listened = seg.playedMs >= 20000;
        try {
            Playback.AUTO.trackEnded(PlaybackLevels.ceiling(Playback.metered(ctx), Playback.wifi(ctx), Playback.mobile(ctx)), Playback.auto(ctx),
                    Playback.offered(ctx), listened, it.rate, it.bits, it.channels, it.format);
        } catch (Throwable e) { Diag.error("auto level", e); }
    }

    /** Asks the server to prepare the next two queue items now, and again every few seconds until they are ready. */
    private void prefetchIfDue() {
        if (index + 1 >= queue.size() || prefetchPolls >= 24) return;
        long now = SystemClock.elapsedRealtime();
        if (prefetchAt != 0 && now - prefetchAt < 5000) return;
        String level = prefetchPolls == 0 || prefetchLevel == null ? Playback.levelNow(ctx) : prefetchLevel;
        final int n = Math.min(2, queue.size() - index - 1);
        final String[] albums = new String[n], keys = new String[n];
        boolean pending = prefetchPolls == 0;
        for (int i = 0; i < n; i++) {
            Item it = queue.get(index + 1 + i);
            albums[i] = it.album; keys[i] = it.key;
            if (!"ready".equals(prefetched.get(Prefetch.id(it.album, it.key, level)))) pending = true;
        }
        if (!pending) { prefetchPolls = 24; return; }
        prefetchAt = now;
        prefetchPolls++;
        prefetchLevel = level;
        final String lv = level;
        final int g = gen;
        IO.execute(() -> {
            final java.util.Map<String, String> r = Prefetch.request(ctx, albums, keys, lv);
            MAIN.post(() -> guarded("prefetch", () -> {
                if (g != gen) return;
                if (prefetched.size() > 40) prefetched.clear();
                prefetched.putAll(r);
            }));
        });
    }

    private void prepareNextPlayer(final Seg seg) {
        MediaPlayer mp = new MediaPlayer();
        seg.mp = mp;
        seg.durationMs = seg.src.durationMs() > 0 ? seg.src.durationMs() : seg.item.durationMs;
        try {
            mp.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build());
            mp.setWakeMode(ctx, PowerManager.PARTIAL_WAKE_LOCK);
            mp.setOnPreparedListener(m -> guarded("prepared", () -> { if (live(seg, m)) onPrepared(seg); }));
            mp.setOnCompletionListener(m -> guarded("completion", () -> { if (live(seg, m)) onCompletion(seg); }));
            mp.setOnErrorListener((m, what, extra) -> {
                Diag.record("MediaPlayer error (next) what=" + what + " extra=" + extra + " track " + seg.item.album + "/" + seg.item.key);
                guarded("error", () -> { if (live(seg, m)) onError(seg, what, extra); });
                return true;
            });
            mp.setOnSeekCompleteListener(m -> guarded("seek", () -> { if (live(seg, m)) onSeekComplete(seg); }));
            mp.setDataSource(seg.src);
            mp.prepareAsync();
        } catch (Exception e) {
            release(seg);
            nxt = null;
        }
    }

    private void nextPrepared(Seg seg) {
        seg.prepared = true;
        if (cur == null || !cur.started || cur.mp == null || seg.mp == null) return;
        try {
            cur.mp.setNextMediaPlayer(seg.mp);
            cur.chained = true;
        } catch (Exception e) {
            // not chained: the next track starts when this one ends, with a small gap
        }
    }

    // ---------------------------------------------------------------- track end, errors

    private void onCompletion(Seg seg) {
        if (seg != cur || seg.gen != gen) return;
        reportIfDue(seg, true);
        finished(seg);
        if (seg.chained && nxt != null && nxt.prepared && nxt.mp != null) {
            Seg finished = cur;
            cur = nxt; nxt = null;
            prefetchPolls = 0; prefetchAt = 0;
            cur.started = true;
            cur.startMs = 0; cur.offsetMs = 0;
            index = cur.index;
            posMs = 0; posAt = SystemClock.elapsedRealtime();
            art = null; artFor = "";
            release(finished);
            art(cur.item);
            sample();
            save();
            publish(true);
            return;
        }
        if (index + 1 < queue.size()) { tries = 0; startItem(index + 1, 0, wantPlay); }
        else endOfQueue();
    }

    private void endOfQueue() {
        stopSession(true);
    }

    private void openFailed(Seg seg, StreamSource.Failure f) {
        release(seg);
        cur = null;
        buffering = false;
        if (f.fatal()) {
            // a track this server will not stream (a SACD for now, a missing file): the next one, else a message
            error = f.status == 409 ? "unavailable" : f.status == 403 ? "revoked" : "not_found";
            if (f.status != 403 && index + 1 < queue.size() && wantPlay) { tries = 0; startItem(index + 1, 0, true); return; }
            wantPlay = false;
            releaseLocks();
            save();
            publish(true);
            return;
        }
        retryLater(f.retryAfterSec > 0 ? Math.min(f.retryAfterSec, 10) * 1000L : 0);
    }

    private void onError(Seg seg, int what, int extra) {
        if (seg == nxt) { release(seg); nxt = null; if (cur != null) cur.chained = false; return; }
        if (seg != cur || seg.gen != gen) return;
        long at = position();
        release(seg);
        cur = null;
        posMs = at; posAt = SystemClock.elapsedRealtime();
        retryLater(0);
    }

    /** Network drop or a busy server: the same track again at the same place, after a growing wait; gives up after about two minutes. */
    private void retryLater(long minWaitMs) {
        buffering = true;
        if (tries >= BACKOFF_MS.length) {
            buffering = false;
            wantPlay = false;
            error = "network";
            releaseLocks();
            save();
            publish(true);
            return;
        }
        long wait = Math.max(minWaitMs, BACKOFF_MS[tries]);
        tries++;
        MAIN.removeCallbacks(retryRun);
        MAIN.postDelayed(retryRun, wait);
        publish(true);
    }

    private void retryNow() {
        if (queue.isEmpty() || cur != null) return;
        int keep = tries;
        startItem(index, posMs, wantPlay);
        tries = keep;                                          // startItem does not reset it: the series goes on
    }

    private void suspendConversion() {
        if (wantPlay || cur == null || cur.src == null || cur.src.seekable()) return;
        long at = position();
        release(cur);
        cur = null;
        buffering = false;
        posMs = at; posAt = SystemClock.elapsedRealtime();
        save();
        publish(true);
    }

    // ---------------------------------------------------------------- position, listening time, played log

    private long durationMs() {
        if (cur != null && cur.durationMs > 0) return cur.durationMs;
        return index < queue.size() ? queue.get(index).durationMs : 0;
    }

    private long position() {
        if (cur != null && cur.mp != null && cur.prepared && cur.started && wantPlay && !buffering) {
            return RemotePaths.position(cur.offsetMs, playerPosition(), durationMs());
        }
        return posMs + (wantPlay && !buffering && cur != null && cur.started ? SystemClock.elapsedRealtime() - posAt : 0);
    }

    private long playerPosition() {
        Seg c = cur;
        MediaPlayer m = c == null ? null : c.mp;
        if (m == null) return 0;
        try { return m.getCurrentPosition(); } catch (RuntimeException e) { return 0; }
    }

    private void sample() {
        if (cur != null && cur.mp != null && cur.prepared && !cur.pendingStart) {
            long p = RemotePaths.position(cur.offsetMs, playerPosition(), durationMs());
            if (!buffering || p > 0) { posMs = p; posAt = SystemClock.elapsedRealtime(); }
        }
    }

    private void startTick() {
        if (ticking) return;
        ticking = true;
        MAIN.postDelayed(tick, TICK_MS);
    }

    private void onTick() {
        ticking = false;
        if (!active) return;
        if (cur != null && cur.started) {
            boolean moving = wantPlay && !buffering;
            long before = posMs;
            sample();
            if (moving) cur.playedMs += TICK_MS;
            reportIfDue(cur, false);
            if (moving && cur.src != null && PlaybackLevels.measurable(cur.src.cache(), cur.src.dst(), cur.src.rate())) {
                Item it = cur.item;
                Playback.AUTO.sample(SystemClock.elapsedRealtime(), cur.src.bps(), PlaybackLevels.bitrate(cur.level, it.rate, it.bits, it.channels, it.format));
            }
            if (wantPlay && cur.prepared) prefetchIfDue();
            if (moving && durationMs() > 0 && durationMs() - position() < 25000) maybePrepareNext();
            if (SystemClock.elapsedRealtime() - lastSave > 10000) save();
        }
        if (cur != null || wantPlay) startTick();
    }

    /** A track listened to for more than half (or to its end) goes to the server once. */
    private void reportIfDue(Seg seg, boolean ended) {
        if (seg.reported || seg.item == null) return;
        long dur = seg.durationMs > 0 ? seg.durationMs : seg.item.durationMs;
        boolean half = dur > 0 && seg.playedMs * 2 > dur;
        if (!(half || (ended && seg.playedMs >= 10000))) return;
        seg.reported = true;
        PlayedLog.add(ctx, seg.item.album, seg.item.key, System.currentTimeMillis() / 1000, Math.min(86400, seg.playedMs / 1000.0));
    }

    // ---------------------------------------------------------------- audio focus, noisy, locks

    private final AudioManager.OnAudioFocusChangeListener focusListener = new AudioManager.OnAudioFocusChangeListener() {
        @Override public void onAudioFocusChange(int change) {
            MAIN.post(() -> onFocus(change));
        }
    };

    private boolean requestFocus() {
        if (focusHeld) return true;
        int r;
        if (Build.VERSION.SDK_INT >= 26) {
            focusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                    .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                    .setOnAudioFocusChangeListener(focusListener).build();
            r = audio.requestAudioFocus(focusRequest);
        } else {
            r = requestLegacyFocus();
        }
        focusHeld = r == AudioManager.AUDIOFOCUS_REQUEST_GRANTED;
        return focusHeld;
    }

    @SuppressWarnings("deprecation")
    private int requestLegacyFocus() {
        return audio.requestAudioFocus(focusListener, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN);
    }

    @SuppressWarnings("deprecation")
    private void abandonFocus() {
        if (!focusHeld) return;
        focusHeld = false;
        if (Build.VERSION.SDK_INT >= 26 && focusRequest != null) audio.abandonAudioFocusRequest(focusRequest);
        else audio.abandonAudioFocus(focusListener);
    }

    private void onFocus(int change) {
        if (!active) return;
        switch (change) {
            case AudioManager.AUDIOFOCUS_GAIN:
                ducked = false;
                if (cur != null && cur.mp != null) { try { cur.mp.setVolume(1f, 1f); } catch (IllegalStateException ignored) { /* gone */ } }
                if (resumeOnGain) { resumeOnGain = false; play(); }
                break;
            case AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK:
                ducked = true;
                if (cur != null && cur.mp != null) { try { cur.mp.setVolume(0.3f, 0.3f); } catch (IllegalStateException ignored) { /* gone */ } }
                break;
            case AudioManager.AUDIOFOCUS_LOSS_TRANSIENT:
                if (wantPlay) { pause(); resumeOnGain = true; }
                break;
            case AudioManager.AUDIOFOCUS_LOSS:
                focusHeld = false;
                resumeOnGain = false;
                if (wantPlay) pause();
                break;
            default:
                break;
        }
    }

    private final BroadcastReceiver noisy = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) {
            if (AudioManager.ACTION_AUDIO_BECOMING_NOISY.equals(i.getAction()) && wantPlay) pause();
        }
    };

    private void registerNoisy() {
        if (noisyRegistered) return;
        ctx.registerReceiver(noisy, new IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY));
        noisyRegistered = true;
    }

    private void unregisterNoisy() {
        if (!noisyRegistered) return;
        noisyRegistered = false;
        try { ctx.unregisterReceiver(noisy); } catch (IllegalArgumentException ignored) { /* not registered */ }
    }

    @SuppressWarnings("deprecation")
    private void acquireLocks() {
        try {
            if (wake == null) {
                PowerManager pm = (PowerManager) ctx.getSystemService(Context.POWER_SERVICE);
                wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "oppousbmusic:local");
                wake.setReferenceCounted(false);
            }
            if (!wake.isHeld()) wake.acquire(6L * 3600 * 1000);
            if (wifi == null) {
                WifiManager wm = (WifiManager) ctx.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
                if (wm != null) {
                    wifi = wm.createWifiLock(Build.VERSION.SDK_INT >= 29 ? WifiManager.WIFI_MODE_FULL_LOW_LATENCY : WifiManager.WIFI_MODE_FULL_HIGH_PERF, "oppousbmusic:local");
                    wifi.setReferenceCounted(false);
                }
            }
            if (wifi != null && !wifi.isHeld()) wifi.acquire();
        } catch (RuntimeException ignored) {
            // locks refused: playback goes on without
        }
    }

    private void releaseLocks() {
        try { if (wake != null && wake.isHeld()) wake.release(); } catch (RuntimeException ignored) { /* released */ }
        try { if (wifi != null && wifi.isHeld()) wifi.release(); } catch (RuntimeException ignored) { /* released */ }
    }

    // ---------------------------------------------------------------- state for the page, the session, the notification

    /** JSON for the page: state, item, position and duration (seconds), buffering, error, signal. */
    String snapshot() {
        try {
            JSONObject o = new JSONObject();
            boolean has = !queue.isEmpty() && index < queue.size();
            Item it = has ? queue.get(index) : null;
            String state = !has ? "idle" : wantPlay ? "playing" : "paused";
            o.put("state", state);
            if (has) {
                o.put("item", it.json());
                o.put("index", index).put("count", queue.size());
                o.put("position", position() / 1000.0);
                long d = durationMs();
                o.put("duration", d / 1000.0);
            }
            o.put("buffering", buffering);
            o.put("error", error.isEmpty() ? JSONObject.NULL : error);
            o.put("session", active);
            if (tries > 0 && buffering) o.put("retry", tries);
            if (has) {
                JSONObject sig = new JSONObject();
                StreamSource s = cur != null ? cur.src : null;
                String format = s != null && !s.format().isEmpty() ? s.format() : it.format;
                int rate = s != null && s.rate() > 0 ? s.rate() : it.rate, bits = s != null && s.bits() > 0 ? s.bits() : it.bits, ch = s != null && s.channels() > 0 ? s.channels() : it.channels;
                String delivered = s != null && !s.delivered().isEmpty() ? s.delivered() : "";
                sig.put("format", format).put("rate", rate).put("bits", bits).put("channels", ch).put("delivered", delivered);
                if (s != null) {
                    sig.put("level", s.servedLevel().isEmpty() ? s.level() : s.servedLevel()).put("dRate", s.deliveredRate()).put("dBits", s.deliveredBits())
                            .put("dChannels", s.deliveredChannels()).put("dBitrate", s.deliveredBitrate()).put("area", s.area()).put("dst", s.dst())
                            .put("downmix", s.downmix()).put("cache", s.cache());
                    JSONArray st = new JSONArray();
                    for (String x : s.steps().split(",")) if (!x.isEmpty()) st.put(x);
                    sig.put("steps", st);
                    if (s.realtime() > 0) sig.put("realtime", s.realtime());
                    double bps = s.bps();
                    if (bps > 0) sig.put("bps", Math.round(bps));
                }
                sig.put("auto", Playback.auto(ctx)).put("autoSteps", Playback.AUTO.steps()).put("autoReason", Playback.AUTO.reason());
                sig.put("network", Playback.metered(ctx) ? "mobile" : "wifi");
                String mix = mixRate();
                if (!mix.isEmpty()) sig.put("mixRate", Integer.parseInt(mix));
                String route = routeName(cur);
                if (!route.isEmpty()) sig.put("route", route);
                o.put("signal", sig);
            }
            return o.toString();
        } catch (Exception e) {
            return "{\"state\":\"idle\"}";
        }
    }

    /** The rate Android's mixer outputs at (AudioManager's OUTPUT_SAMPLE_RATE), or "". */
    private String mixRate() {
        try { String r = audio.getProperty(AudioManager.PROPERTY_OUTPUT_SAMPLE_RATE); return r == null ? "" : String.valueOf(Integer.parseInt(r.trim())); }
        catch (RuntimeException e) { return ""; }
    }

    /** Where the player's sound goes: speaker, wired, bluetooth, usb, other (API 28+), or "". */
    private String routeName(Seg seg) {
        if (Build.VERSION.SDK_INT < 28 || seg == null || seg.mp == null) return "";
        try {
            android.media.AudioDeviceInfo d = seg.mp.getRoutedDevice();
            if (d == null) return "";
            switch (d.getType()) {
                case android.media.AudioDeviceInfo.TYPE_BUILTIN_SPEAKER: return "speaker";
                case android.media.AudioDeviceInfo.TYPE_BUILTIN_EARPIECE: return "earpiece";
                case android.media.AudioDeviceInfo.TYPE_WIRED_HEADPHONES: case android.media.AudioDeviceInfo.TYPE_WIRED_HEADSET: return "wired";
                case android.media.AudioDeviceInfo.TYPE_BLUETOOTH_A2DP: case android.media.AudioDeviceInfo.TYPE_BLUETOOTH_SCO: return "bluetooth";
                case android.media.AudioDeviceInfo.TYPE_USB_DEVICE: case android.media.AudioDeviceInfo.TYPE_USB_HEADSET: case android.media.AudioDeviceInfo.TYPE_USB_ACCESSORY: return "usb";
                default: return "other";
            }
        } catch (Throwable e) { return ""; }
    }

    /** The state now, from any thread (the page asks from a WebView thread: the main thread answers). */
    static String stateNow(final Context c) {
        if (Looper.myLooper() == Looper.getMainLooper()) return get(c).snapshot();
        java.util.concurrent.FutureTask<String> t = new java.util.concurrent.FutureTask<>(() -> get(c).snapshot());
        MAIN.post(t);
        try { return t.get(1500, java.util.concurrent.TimeUnit.MILLISECONDS); } catch (Exception e) { return lastJson; }
    }

    private void publish(boolean push) {
        lastJson = snapshot();
        updateSession();
        Listener l = listener;
        if (l != null) { try { l.onState(lastJson); } catch (Throwable e) { Diag.error("listener", e); } }
    }

    private void art(final Item it) {
        if (it.cover.isEmpty() || !RemotePaths.artPath(it.cover) || it.cover.equals(artFor)) return;
        artFor = it.cover;
        final String path = it.cover;
        IO.execute(() -> {
            byte[] b = RemoteProxy.fetch(ctx, path);
            Bitmap bmp = b == null ? null : BitmapFactory.decodeByteArray(b, 0, b.length);
            final Bitmap result = bmp;
            MAIN.post(() -> {
                if (result == null || !path.equals(artFor)) return;
                art = result;
                updateSession();
            });
        });
    }

    private PendingIntent openApp() {
        Intent i = new Intent(ctx, MainActivity.class).setAction(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP).putExtra(MainActivity.EXTRA_PATH, "#/now");
        return PendingIntent.getActivity(ctx, 2, i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private Notification.Action action(int icon, int label, String key) {
        Intent i = new Intent(ctx, PlaybackService.class).setAction(PlaybackService.ACTION).putExtra("cmd", key);
        PendingIntent pi = Build.VERSION.SDK_INT >= 26
                ? PendingIntent.getForegroundService(ctx, key.hashCode(), i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT)
                : PendingIntent.getService(ctx, key.hashCode(), i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Action.Builder(Icon.createWithResource(ctx, icon), ctx.getString(label), pi).build();
    }

    private void ensureSession() {
        if (session != null) return;
        session = new MediaSession(ctx, "OPPO USB Music (phone)");
        session.setFlags(MediaSession.FLAG_HANDLES_MEDIA_BUTTONS | MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS);
        session.setSessionActivity(openApp());
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { play(); }
            @Override public void onPause() { pause(); }
            @Override public void onSkipToNext() { next(); }
            @Override public void onSkipToPrevious() { prev(); }
            @Override public void onStop() { stop(); }
            @Override public void onSeekTo(long pos) { seekTo(pos); }
        }, MAIN);
    }

    private void updateSession() {
        try { updateSessionNow(); } catch (Throwable e) { Diag.error("session", e); }
    }

    private void updateSessionNow() {
        if (!active || queue.isEmpty() || index >= queue.size()) return;
        ensureSession();
        Item it = queue.get(index);
        MediaMetadata.Builder md = new MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE, it.title)
                .putString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE, it.title)
                .putString(MediaMetadata.METADATA_KEY_ARTIST, it.artist)
                .putString(MediaMetadata.METADATA_KEY_ALBUM, it.albumTitle);
        long dur = durationMs();
        if (dur > 0) md.putLong(MediaMetadata.METADATA_KEY_DURATION, dur);
        if (art != null) md.putBitmap(MediaMetadata.METADATA_KEY_ART, art);
        session.setMetadata(md.build());
        int st = buffering ? PlaybackState.STATE_BUFFERING : wantPlay ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED;
        session.setPlaybackState(new PlaybackState.Builder()
                .setActions(PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE | PlaybackState.ACTION_PLAY_PAUSE | PlaybackState.ACTION_SKIP_TO_NEXT
                        | PlaybackState.ACTION_SKIP_TO_PREVIOUS | PlaybackState.ACTION_STOP | PlaybackState.ACTION_SEEK_TO)
                .setState(st, position(), wantPlay && !buffering ? 1f : 0f, SystemClock.elapsedRealtime()).build());
        session.setActive(true);
        if (service != null) {
            Notification n = notification(it);
            if (!foreground) { service.foreground(NOTIFICATION_ID, n); foreground = true; }
            else {
                NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
                try { if (nm != null) nm.notify(NOTIFICATION_ID, n); } catch (SecurityException ignored) { /* notifications refused */ }
            }
        }
    }

    @SuppressWarnings("deprecation")
    private Notification notification(Item it) {
        Notification.Builder nb;
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            NotificationChannel ch = new NotificationChannel(CHANNEL, ctx.getString(R.string.channel_local), NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            ch.setSound(null, null);
            ch.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
            if (nm != null) nm.createNotificationChannel(ch);
            nb = new Notification.Builder(ctx, CHANNEL);
        } else nb = new Notification.Builder(ctx).setPriority(Notification.PRIORITY_LOW);
        boolean playing = wantPlay;
        String sub = (it.artist.isEmpty() ? it.albumTitle : it.artist + (it.albumTitle.isEmpty() ? "" : " — " + it.albumTitle));
        nb.setSmallIcon(R.drawable.ic_notification).setContentTitle(it.title).setContentText(sub.isEmpty() ? null : sub)
                .setContentIntent(openApp()).setVisibility(Notification.VISIBILITY_PUBLIC).setOngoing(playing).setShowWhen(false).setOnlyAlertOnce(true)
                .addAction(action(R.drawable.ic_media_previous, R.string.media_previous, "prev"))
                .addAction(playing ? action(R.drawable.ic_media_pause, R.string.media_pause, "pause") : action(R.drawable.ic_media_play, R.string.media_play, "play"))
                .addAction(action(R.drawable.ic_media_next, R.string.media_next, "next"))
                .addAction(action(R.drawable.ic_media_stop, R.string.media_stop, "stop"))
                .setStyle(new Notification.MediaStyle().setMediaSession(session.getSessionToken()).setShowActionsInCompactView(0, 1, 2));
        if (art != null) nb.setLargeIcon(art);
        return nb.build();
    }

    // ---------------------------------------------------------------- the service

    void attach(PlaybackService s) {
        service = s;
        foreground = false;
        if (active && !queue.isEmpty()) {
            updateSession();
            if (!foreground) {                       // the session could not build the notification: the service still has to go foreground (5 s)
                try { s.foreground(NOTIFICATION_ID, minimalNotification()); foreground = true; } catch (Throwable e) { Diag.error("foreground", e); }
            }
        } else {
            // started with nothing to show (a late start): the service must not stay
            MAIN.post(() -> { if (!active && service != null) { service.stopSelf(); } });
            try { s.foreground(NOTIFICATION_ID, minimalNotification()); } catch (Throwable e) { Diag.error("foreground", e); }
        }
    }

    void detach(PlaybackService s) {
        if (service == s) { service = null; foreground = false; }
    }

    @SuppressWarnings("deprecation")
    Notification minimalNotification() {
        Notification.Builder nb = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(ctx, ensureChannelOnly()) : new Notification.Builder(ctx);
        return nb.setSmallIcon(R.drawable.ic_notification).setContentTitle(ctx.getString(R.string.app_name)).setContentIntent(openApp()).build();
    }

    private String ensureChannelOnly() {
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null && Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, ctx.getString(R.string.channel_local), NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            ch.setSound(null, null);
            nm.createNotificationChannel(ch);
        }
        return CHANNEL;
    }

    /** A notification button. */
    void command(String cmd) {
        if ("play".equals(cmd)) play();
        else if ("pause".equals(cmd)) pause();
        else if ("next".equals(cmd)) next();
        else if ("prev".equals(cmd)) prev();
        else if ("stop".equals(cmd)) stop();
    }
}
