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
import android.media.MediaDescription;
import android.net.Uri;
import android.os.Bundle;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;

import javax.net.ssl.HttpsURLConnection;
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
        String url = "";                 // an internet radio station's stream address (played by the phone directly, or relayed by the server)
        String sid = "", codec = "";     // the station's id on the server (for the relay) and the codec the directory says (flac, mp3, aac, ogg, hls)
        int bitrate;
        boolean relay;                   // the server's hint: this format needs the relay
        int directFails;                 // direct attempts that failed (not kept): two, and the relay takes over
        String live;                     // the live format the relay is asked for (RadioQueue.LIVE_*), null until the first attempt (not kept)
        String liveLevel = "";           // the level that attempt asked the relay for (not kept)
        boolean relayed;                 // the last attempt went through the relay (not kept: the signal path says what was delivered)
        int refusals;                    // times the relay said the station refuses us (not kept): the 3rd stops the tries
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
            i.url = o.optString("url", "");
            i.sid = o.optString("sid", "");
            i.codec = o.optString("codec", "");
            i.bitrate = o.optInt("bitrate", 0);
            i.relay = o.optBoolean("relay", false);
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
            if (!url.isEmpty()) o.put("url", url).put("sid", sid).put("codec", codec).put("bitrate", bitrate).put("relay", relay);
            if (!format.isEmpty()) o.put("source", new JSONObject().put("format", format).put("rate", rate).put("bits", bits).put("channels", channels));
            return o;
        }

        boolean station() { return !url.isEmpty(); }

        boolean valid() { return station() ? RadioQueue.validStationUrl(url) : RemotePaths.validId(album) && RemotePaths.validKey(key); }

        /** "album:key" of a library track (what the radio sends back as already played), else "". */
        String ref() { return station() ? "" : album + ":" + key; }
    }

    /** One track being played or prepared: its player, its source, where its stream starts. */
    private final class Seg {
        int index;
        final Item item;
        final int gen;
        StreamSource src;
        MediaPlayer mp;
        boolean prepared, started, suspended, chained, reported;
        long offsetMs, durationMs, playedMs;
        long startMs;
        boolean pendingStart;            // prepared, seeking to its start position first
        boolean relay;                   // a station played through the server's relay
        LiveLoopback loop;               // the loopback address a relayed station is played from
        boolean sounded;                 // playback began (the buffering watchdog stands down)
        String level = "orig";           // the playback level this segment's stream was asked at
        PcmTrack pcm;                    // the gapless engine's decoder for this track (null: MediaPlayer plays it, or not opened yet)
        boolean eng;                     // this track is played by the gapless engine
        Seg(int index, Item item, int gen) { this.index = index; this.item = item; this.gen = gen; }
    }

    /** What the gapless engine could not play (per track and level) and whether it is off for the session. */
    private static final EnginePlan.Memo MEMO = new EnginePlan.Memo();
    private GaplessEngine engine;

    private final Context ctx;
    private final SharedPreferences prefs;
    private final AudioManager audio;
    private final List<Item> queue = new ArrayList<>();
    private int index;
    private Seg cur, nxt;
    private int gen;
    private boolean wantPlay, buffering, resumeOnGain, ducked;
    private String error = "";
    private String errorNote = "";             // more about the error (a lossy version of a refusing station), "" when none
    private String stationFail = "";            // what the last failed attempt at a station was: "format" or "network"
    private int tries;
    private String radioSeed = "";             // the endless radio's first seed while it runs ("" when the queue is a plain one)
    private boolean radioBusy;
    private int radioFails;
    private long radioAt;
    private long posMs, posAt;                 // last sampled position and when (elapsedRealtime)
    private long lastSave;
    private boolean ticking;
    private MediaSession session;
    private String queueSig = "";               // what the car was last told about the queue
    private static final long CAR_ACTIONS = PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE | PlaybackState.ACTION_PLAY_PAUSE | PlaybackState.ACTION_SKIP_TO_NEXT
            | PlaybackState.ACTION_SKIP_TO_PREVIOUS | PlaybackState.ACTION_STOP | PlaybackState.ACTION_SEEK_TO | PlaybackState.ACTION_PLAY_FROM_MEDIA_ID
            | PlaybackState.ACTION_PLAY_FROM_SEARCH | PlaybackState.ACTION_SKIP_TO_QUEUE_ITEM;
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
    private int repeat = QueueOps.OFF;
    private int qv;                              // counts the queue's edits: the page asks for the list again when it changes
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
            prefs.edit().putString("queue", items.toString()).putInt("index", index).putLong("pos", position()).putInt("repeat", repeat).putString("radio", radioSeed).apply();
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
            repeat = Math.max(0, Math.min(2, prefs.getInt("repeat", 0)));
            radioSeed = prefs.getString("radio", "");
            if (!RadioQueue.validSeed(radioSeed)) radioSeed = "";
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
            String radio = o.optString("radio", "");
            if (!RadioQueue.validSeed(radio)) radio = "";
            List<Item> next = new ArrayList<>();
            int start = o.optInt("index", 0);
            for (int i = 0; i < items.length() && next.size() < 500; i++) {
                Item it = Item.from(items.getJSONObject(i));
                if (!it.valid()) { if (i < start) start--; continue; }
                next.add(it);
            }
            if (next.isEmpty() && !radio.isEmpty()) { radioStart(radio); return; }      // "radio from this artist": the server picks the first tracks
            if (next.isEmpty()) return;
            queue.clear();
            queue.addAll(next);
            radioSeed = next.get(0).station() ? "" : radio;
            radioFails = 0; radioAt = 0;
            prefetched.clear(); prefetchPolls = 0; prefetchAt = 0; prefetchLevel = null;
            tries = 0;
            startItem(Math.max(0, Math.min(start, queue.size() - 1)), 0, true);
            radioRefillIfDue();
        } catch (Exception e) {
            error = "bad_queue";
            publish(false);
        }
    }

    /** True when the track is on the phone (downloaded): no prefetch, no server. */
    private boolean isLocal(Item it) { return OfflineStore.file(ctx, it.album, it.key) != null; }

    /** The queue changed after the playing item: what was prepared for "next" is stale. */
    private void dropNext() {
        if (cur != null && cur.mp != null && cur.chained) { try { cur.mp.setNextMediaPlayer(null); } catch (Exception ignored) { /* not chained */ } }
        if (cur != null && cur.eng && engine != null) engine.setNext(null, null);
        if (cur != null) cur.chained = false;
        if (nxt != null) { release(nxt); nxt = null; }
        prefetchPolls = 0; prefetchAt = 0; prefetchLevel = null;
    }

    private void queueChanged() {
        qv++;
        dropNext();
        if (cur != null) cur.index = index;
        save();
        publish(true);
    }

    private List<Item> parseItems(String json) {
        List<Item> out = new ArrayList<>();
        try {
            JSONArray items = new JSONObject(json).getJSONArray("items");
            for (int i = 0; i < items.length() && out.size() < 500; i++) {
                Item it = Item.from(items.getJSONObject(i));
                if (it.valid()) out.add(it);
            }
        } catch (Exception ignored) { /* nothing valid */ }
        return out;
    }

    /** "Play next" (next = true) or "Add to the queue": {"items":[...]} like playQueue. With nothing queued it starts playing. */
    void queueAdd(String json, boolean next) {
        List<Item> add = parseItems(json);
        if (add.isEmpty()) return;
        if (queue.isEmpty()) { playQueue(json); return; }
        if (queue.size() + add.size() > 1000) return;
        if (next) index = QueueOps.insertNext(queue, index, add); else index = QueueOps.append(queue, index, add);
        queueChanged();
    }

    void queueRemove(int pos) {
        if (pos < 0 || pos >= queue.size()) return;
        int n = QueueOps.remove(queue, index, pos);
        qv++;
        if (n >= 0) { index = n; queueChanged(); return; }
        // the playing item itself: the one after it takes its place, else the session ends
        if (queue.isEmpty()) { stopSession(true); return; }
        index = Math.min(index, queue.size() - 1);
        tries = 0;
        startItem(index, 0, wantPlay);
    }

    void queueMove(int from, int to) {
        index = QueueOps.move(queue, index, from, to);
        queueChanged();
    }

    void queueJump(int pos) {
        if (pos < 0 || pos >= queue.size()) return;
        tries = 0;
        startItem(pos, 0, true);
    }

    void shuffleRest() {
        QueueOps.shuffleRest(queue, index, new java.util.Random());
        queueChanged();
    }

    void setRepeat(int mode) {
        repeat = Math.max(0, Math.min(2, mode));
        dropNext();
        save();
        publish(true);
    }

    /** The queue for the page: {"index":n,"repeat":"off|all|one","items":[{album,key,title,artist,albumTitle,duration}]}. */
    String queueJson() {
        try {
            JSONArray a = new JSONArray();
            for (Item i : queue) a.put(new JSONObject().put("album", i.album).put("key", i.key).put("title", i.title).put("artist", i.artist)
                    .put("albumTitle", i.albumTitle).put("duration", i.durationMs / 1000.0));
            return new JSONObject().put("index", index).put("repeat", QueueOps.repeatName(repeat)).put("qv", qv).put("items", a).toString();
        } catch (Exception e) {
            return "{\"items\":[]}";
        }
    }

    static String queueNow(final Context c) {
        if (Looper.myLooper() == Looper.getMainLooper()) return get(c).queueJson();
        java.util.concurrent.FutureTask<String> t = new java.util.concurrent.FutureTask<>(() -> get(c).queueJson());
        MAIN.post(t);
        try { return t.get(1500, java.util.concurrent.TimeUnit.MILLISECONDS); } catch (Exception e) { return "{\"items\":[]}"; }
    }

    // ---------------------------------------------------------------- the endless radio (the server picks, the phone asks as the queue runs low)

    /** "Radio from this track": what plays goes on, what was queued after it is dropped, and the radio fills the queue from here. */
    void radioHere() {
        if (queue.isEmpty() || index >= queue.size() || queue.get(index).station()) return;
        String seed = queue.get(index).ref();
        if (!RadioQueue.validSeed(seed)) return;
        while (queue.size() > index + 1) queue.remove(queue.size() - 1);
        radioSeed = seed;
        radioFails = 0; radioAt = 0;
        dropNext();
        radioRefillIfDue();
        save();
        publish(true);
    }

    /** A radio from an artist (no track to start with): the first picks come from the server, then the queue is played. */
    private void radioStart(final String seed) {
        if (radioBusy) return;
        radioBusy = true;
        final int g = gen;
        IO.execute(() -> {
            final List<Item> got = RadioFeed.next(ctx, seed, RadioQueue.BATCH, new ArrayList<String>());
            MAIN.post(() -> guarded("radio start", () -> {
                radioBusy = false;
                if (g != gen || got.isEmpty()) { if (got.isEmpty()) { error = "radio_empty"; publish(false); } return; }
                queue.clear();
                queue.addAll(got);
                radioSeed = seed;
                radioFails = 0; radioAt = 0;
                prefetched.clear(); prefetchPolls = 0; prefetchAt = 0; prefetchLevel = null;
                tries = 0;
                startItem(0, 0, true);
            }));
        });
    }

    /** Asks the server for more tracks when the radio's queue is running low (a no-op for a plain queue); one request at a time. */
    private void radioRefillIfDue() {
        if (radioSeed.isEmpty() || radioBusy || !RadioQueue.needsMore(index, queue.size())) return;
        long now = SystemClock.elapsedRealtime();
        if (radioAt != 0 && now - radioAt < RadioQueue.retryDelayMs(radioFails)) return;
        radioBusy = true;
        radioAt = now;
        final List<String> ids = new ArrayList<>();
        for (Item it : queue) if (!it.ref().isEmpty()) ids.add(it.ref());
        final String seed = RadioQueue.nextSeed(radioSeed, ids);
        final int g = gen;
        IO.execute(() -> {
            final List<Item> got = RadioFeed.next(ctx, seed, RadioQueue.BATCH, ids);
            MAIN.post(() -> guarded("radio more", () -> {
                radioBusy = false;
                if (g != gen || radioSeed.isEmpty()) return;
                if (got.isEmpty()) { radioFails++; return; }           // asked again later (a longer wait each time)
                radioFails = 0;
                for (Item it : got) if (queue.size() < RadioQueue.MAX_QUEUE) queue.add(it);
                save();
                publish(true);
            }));
        });
    }

    void play() {
        if (queue.isEmpty()) return;
        if (wantPlay && buffering && error.isEmpty()) return;        // already on its way
        wantPlay = true;
        MAIN.removeCallbacks(suspendRun);
        if (cur == null || cur.suspended || !hasPlayer(cur)) { tries = 0; startItem(index, posMs, true); return; }
        if (error.length() > 0) { tries = 0; startItem(index, position(), true); return; }
        if (cur.prepared && !buffering) beginPlayback(cur);
        publish(true);
    }

    void pause() {
        wantPlay = false;
        resumeOnGain = false;
        MAIN.removeCallbacks(retryRun);
        if (cur != null && hasPlayer(cur) && cur.started) {
            sample();
            if (cur.eng) engine().pause();
            else try { cur.mp.pause(); } catch (IllegalStateException ignored) { /* not playing */ }
            if (cur.src != null && !cur.src.seekable()) {
                MAIN.removeCallbacks(suspendRun);
                MAIN.postDelayed(suspendRun, PAUSE_RELEASE_MS);
            }
        } else if (cur != null && cur.eng && engine != null) engine.pause();
        releaseLocks();
        save();
        publish(true);
    }

    void toggle() { if (wantPlay) pause(); else play(); }

    void next() {
        if (queue.isEmpty()) return;
        int n = QueueOps.next(queue.size(), index, repeat, false);
        if (n >= 0) { tries = 0; startItem(n, 0, true); }
    }

    void prev() {
        if (queue.isEmpty()) return;
        if (position() > 3000 || index == 0) seekTo(0);
        else { tries = 0; startItem(index - 1, 0, true); }
    }

    void seekTo(long ms) {
        if (queue.isEmpty() || queue.get(index).station()) return;      // a live stream has no place to go to
        long dur = durationMs();
        ms = RemotePaths.clampSeek(ms, dur);
        posMs = ms; posAt = SystemClock.elapsedRealtime();
        if (cur != null && hasPlayer(cur) && cur.prepared && cur.src != null && cur.src.seekable() && !cur.suspended) {
            buffering = true;
            cur.pendingStart = false;
            if (cur.eng) engine().seek(cur.pcm, ms);
            else try { cur.mp.seekTo((int) ms); } catch (IllegalStateException e) { buffering = false; }
            publish(true);
        } else if (cur == null || cur.suspended || !wantPlay && !hasPlayer(cur)) {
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
        if (engine != null) { engine.shutdown(); engine = null; }
        wantPlay = false; buffering = false; error = ""; errorNote = ""; tries = 0;
        releaseLocks();
        abandonFocus();
        unregisterNoisy();
        if (clear) { queue.clear(); index = 0; posMs = 0; radioSeed = ""; prefs.edit().clear().apply(); }
        active = false;
        ON_AIR.clear();
        publish(false);
        if (session != null) {                  // kept for the life of the process: the car's media service holds its token
            try {
                session.setQueue(null); session.setMetadata(null); queueSig = "";
                session.setPlaybackState(new PlaybackState.Builder().setActions(CAR_ACTIONS).setState(PlaybackState.STATE_STOPPED, 0, 0f, SystemClock.elapsedRealtime()).build());
                session.setActive(false);
            } catch (RuntimeException e) { Diag.error("session stop", e); }
        }
        if (service != null) { service.stopForeground(true); service.stopSelf(); service = null; foreground = false; }
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null) nm.cancel(NOTIFICATION_ID);
    }

    // ---------------------------------------------------------------- starting a track

    private void releaseSegs() {
        release(cur); release(nxt);
        cur = null; nxt = null;
        if (engine != null) engine.silence();                      // what the engine had queued must not play on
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
        final LiveLoopback loop = s.loop;
        final PcmTrack pcm = s.pcm;
        s.mp = null;
        s.src = null;
        s.loop = null;
        s.pcm = null;
        s.prepared = false;
        if (loop != null) loop.close();
        if (src != null) src.close();
        if (pcm != null) {
            if (engine != null) engine.drop(pcm);
            try { RELEASER.execute(pcm::dispose); } catch (Throwable e) { pcm.dispose(); }
        }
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
        error = ""; errorNote = "";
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
        if (it.station()) watchBuffering(seg, g);
        registerNoisy();
        if (play) acquireLocks();
        PlaybackService.start(ctx);
        publish(true);
        if (MediaControls.peek() != null) MediaControls.peek().hide();      // the OPPO's session gives way
        if (it.station() && !RadioQueue.useRelay(it.sid, it.codec, it.relay, it.directFails)) { it.relayed = false; prepareStation(seg); return; }
        if (it.station()) { seg.relay = true; seg.startMs = 0; posMs = 0; }
        if (it.station()) {
            if (it.live == null) it.live = RadioQueue.liveStart(level, liveOk("liveFlac"), liveOk("liveWav"));
            it.relayed = true;
            it.liveLevel = level;
        }
        final StreamSource src = it.station() ? new StreamSource(ctx, it.sid, level, it.live) : new StreamSource(ctx, it.album, it.key, seg.startMs, level);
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

    /** What this phone is known to play live: false once a format gave no sound (kept per phone, apart from the queue's own prefs). */
    private boolean liveOk(String key) { return ctx.getSharedPreferences("live_relay", Context.MODE_PRIVATE).getBoolean(key, true); }

    private void liveSet(String key, boolean ok) {
        SharedPreferences p = ctx.getSharedPreferences("live_relay", Context.MODE_PRIVATE);
        if (ok) { if (!p.getBoolean(key, true)) p.edit().remove(key).apply(); } else p.edit().putBoolean(key, false).apply();
    }

    /** A station attempt with no sound: after FLAC_FALLBACK_MS a relayed one starts again asking for the next live format (FLAC, WAV, MP3 320), remembering what did not work; after BUFFER_TIMEOUT_MS it ends as an error the person can retry. */
    private void watchBuffering(final Seg seg, final int g) {
        final long since = SystemClock.elapsedRealtime();
        if (seg.item != null && seg.item.station()) MAIN.postDelayed(() -> guarded("live-fallback", () -> {
            String next = seg.item.live == null ? null : RadioQueue.liveNext(seg.level, seg.item.live);
            if (g != gen || cur != seg || !RadioQueue.liveFallbackDue(seg.relay, next != null, seg.sounded, since, SystemClock.elapsedRealtime())) return;
            Diag.record("relay: no sound after " + RadioQueue.FLAC_FALLBACK_MS / 1000 + " s (" + RadioQueue.liveFormat(seg.level, seg.item.live) + "): asking for " + RadioQueue.liveFormat(seg.level, next));
            liveSet(RadioQueue.LIVE_WAV.equals(seg.item.live) ? "liveWav" : "liveFlac", false);
            seg.item.live = next;
            release(seg);
            cur = null;
            int keep = tries;
            startItem(index, 0, wantPlay);
            tries = keep;
        }), RadioQueue.FLAC_FALLBACK_MS + 200);
        MAIN.postDelayed(() -> guarded("buffer-watch", () -> {
            if (g != gen || cur != seg || seg.sounded || !RadioQueue.bufferingTimedOut(buffering, since, SystemClock.elapsedRealtime())) return;
            release(seg);
            cur = null;
            buffering = false;
            wantPlay = false;
            error = "station_timeout";
            releaseLocks();
            save();
            publish(true);
        }), RadioQueue.BUFFER_TIMEOUT_MS + 500);
    }

    /** An internet radio station: the platform player opens its address itself (HTTP, HTTPS, HLS as the platform supports them). No conversion, no seeking. */
    private void prepareStation(final Seg seg) {
        MediaPlayer mp = new MediaPlayer();
        seg.mp = mp;
        try {
            mp.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build());
            mp.setWakeMode(ctx, PowerManager.PARTIAL_WAKE_LOCK);
            mp.setOnPreparedListener(m -> guarded("prepared", () -> { if (live(seg, m)) onPrepared(seg); }));
            mp.setOnCompletionListener(m -> guarded("completion", () -> { if (live(seg, m)) onCompletion(seg); }));
            mp.setOnErrorListener((m, what, extra) -> {
                Diag.record("MediaPlayer error what=" + what + " extra=" + extra + " station");
                guarded("error", () -> { if (live(seg, m)) onError(seg, what, extra); });
                return true;
            });
            mp.setOnInfoListener((m, what, extra) -> {
                guarded("info", () -> {
                    if (live(seg, m) && seg == cur && seg.started) {
                        if (what == MediaPlayer.MEDIA_INFO_BUFFERING_START) { buffering = true; publish(true); }
                        else if (what == MediaPlayer.MEDIA_INFO_BUFFERING_END) { buffering = false; publish(true); }
                    }
                });
                return false;
            });
            mp.setDataSource(seg.item.url);
            mp.prepareAsync();
        } catch (Exception e) {
            onError(seg, MediaPlayer.MEDIA_ERROR_UNKNOWN, 0);
        }
    }

    /** A library track whose stream is open: the gapless engine takes it when it can, else MediaPlayer. */
    private void prepare(final Seg seg) {
        String why = EnginePlan.refusal(Playback.gapless(ctx), seg.item.station(), MEMO.allow(memoKey(seg.item, seg.level)), Build.VERSION.SDK_INT);
        if (why.isEmpty()) { prepareEngine(seg); return; }
        if (why.equals("failed before")) Diag.record("gapless: " + memoKey(seg.item, seg.level) + " plays with MediaPlayer (the engine failed on it before)");
        prepareMediaPlayer(seg);
    }

    private void prepareMediaPlayer(final Seg seg) {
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
            if (src.liveStream() != null) {                  // a relayed station: an ordinary live HTTP stream on the loopback address
                seg.loop = new LiveLoopback(src.liveType(), src.liveStream());
                mp.setDataSource(seg.loop.url());
            } else mp.setDataSource(src);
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
        if (seg.src == null) { art(seg.item); beginPlayback(seg); return; }          // a station: live, starts at once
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
        seg.sounded = true;
        if (seg.relay && seg.item != null && RadioQueue.LIVE_FLAC.equals(seg.item.live) && !RadioQueue.lossyLevel(seg.level)) liveSet("liveFlac", true);          // FLAC started: only its own memory is cleared
        buffering = false;
        error = ""; errorNote = "";
        if (wantPlay && hasPlayer(seg)) {
            if (!requestFocus()) { wantPlay = false; publish(true); return; }
            try {
                if (seg.eng) { engine().setVolume(ducked ? 0.3f : 1f); engine().resume(); }
                else {
                    seg.mp.setVolume(ducked ? 0.3f : 1f, ducked ? 0.3f : 1f);
                    seg.mp.start();
                }
                seg.started = true;
                tries = 0;
                acquireLocks();
                final String played = seg.item.album;
                IO.execute(() -> OfflineStore.markPlayed(ctx, played));
            } catch (IllegalStateException e) { onError(seg, MediaPlayer.MEDIA_ERROR_UNKNOWN, 0); return; }
        }
        sample();
        startTick();
        save();
        publish(true);
    }

    // ---------------------------------------------------------------- the next track (near-gapless for originals)

    private void maybePrepareNext() {
        if (nxt != null || cur == null || !cur.started || !cur.prepared || index + 1 >= queue.size() || repeat == QueueOps.ONE) return;     // not before this one plays
        final Item it = queue.get(index + 1);
        final String level = prefetchLevel != null ? prefetchLevel : cur.level;
        if (!isLocal(it) && !"ready".equals(prefetched.get(Prefetch.id(it.album, it.key, level)))) return;     // only what the server has ready: a conversion would hold a slot for nothing
        final boolean viaEngine = cur.eng;                          // the engine chains its own kind only: a MediaPlayer track is chained by MediaPlayer
        if (viaEngine && !MEMO.allow(memoKey(it, level))) return;
        final Seg seg = new Seg(index + 1, it, gen);
        seg.level = level;
        nxt = seg;
        final StreamSource src = new StreamSource(ctx, it.album, it.key, 0, level);
        seg.src = src;
        final int g = gen;
        IO.execute(() -> {
            boolean ok = true;
            PcmTrack p = null;
            String why = "";
            boolean unsup = false;
            try {
                src.open();
                if (viaEngine) p = PcmTrack.open(src, memoKey(it, level));
                else if (!src.seekable()) ok = false;
            } catch (PcmTrack.Unsupported e) { ok = false; unsup = true; why = e.getMessage(); }
            catch (Throwable e) { ok = false; why = String.valueOf(e.getMessage()); }
            final boolean good = ok;
            final PcmTrack track = p;
            final String reason = why;
            final boolean unsupported = unsup;
            MAIN.post(() -> guarded("next opened", () -> {
                if (g != gen || nxt != seg) { src.close(); if (track != null) RELEASER.execute(track::dispose); return; }
                if (!good) {
                    if (unsupported) MEMO.unsupported(memoKey(it, level));
                    if (viaEngine) Diag.record("gapless: next track " + memoKey(it, level) + " not chained: " + reason);
                    release(seg); nxt = null; return;
                }
                if (viaEngine) {
                    if (cur == null || !cur.eng || engine == null) { release(seg); nxt = null; if (track != null) RELEASER.execute(track::dispose); return; }
                    seg.pcm = track; seg.eng = true; seg.prepared = true;
                    seg.durationMs = src.durationMs() > 0 ? src.durationMs() : it.durationMs;
                    engine.setNext(track, seg);
                } else prepareNextPlayer(seg);
            }));
        });
    }

    /** A track was left (ended, or skipped): Automatic learns how it went, and a step down it asked for applies from the next one. */
    private void finished(Seg seg) {
        Item it = seg.item;
        if (it == null || it.station()) return;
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
            if (!isLocal(it) && !"ready".equals(prefetched.get(Prefetch.id(it.album, it.key, level)))) pending = true;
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

    // ---------------------------------------------------------------- the gapless engine (tracks of the library; stations stay on MediaPlayer)

    private boolean hasPlayer(Seg s) { return s != null && (s.mp != null || (s.eng && s.pcm != null)); }

    private static String memoKey(Item it, String level) { return it.album + "/" + it.key + "/" + level; }

    private GaplessEngine engine() {
        if (engine == null) engine = new GaplessEngine(engineEvents);
        return engine;
    }

    /** Ducking and gain: the volume of whatever plays. */
    private void applyVolume(float v) {
        if (cur == null) return;
        if (cur.eng) { if (engine != null) engine.setVolume(v); }
        else if (cur.mp != null) { try { cur.mp.setVolume(v, v); } catch (IllegalStateException ignored) { /* gone */ } }
    }

    /** A track whose stream is open: the engine opens it (headers, decoder) off the main thread; if it cannot, the same track goes to MediaPlayer from a fresh stream. */
    private void prepareEngine(final Seg seg) {
        final StreamSource src = seg.src;
        seg.offsetMs = src.offsetMs();
        seg.durationMs = src.durationMs() > 0 ? src.durationMs() : seg.item.durationMs;
        final long at = src.seekable() ? seg.startMs : 0;           // an original is sought; a conversion was asked for at t and starts at 0
        final String key = memoKey(seg.item, seg.level);
        final int g = gen;
        IO.execute(() -> {
            PcmTrack p = null;
            String why = "";
            boolean network = false;
            try { p = PcmTrack.open(src, key); }
            catch (PcmTrack.SourceError e) { why = String.valueOf(e.getMessage()); network = true; }
            catch (Throwable e) { why = String.valueOf(e.getMessage()); }
            final PcmTrack track = p;
            final String reason = why;
            final boolean net = network;
            MAIN.post(() -> guarded("engine opened", () -> {
                if (g != gen || cur != seg || seg.src != src) { if (track != null) RELEASER.execute(track::dispose); return; }
                if (track == null) {
                    Diag.record("gapless: " + key + " not taken by the engine (" + reason + "): MediaPlayer plays it");
                    if (net) { release(seg); cur = null; retryLater(0); return; }          // the network failed while the headers were read: the usual waits
                    MEMO.unsupported(key);
                    int keep = tries;
                    startItem(index, Math.max(posMs, seg.startMs), wantPlay);       // a fresh stream: the one the extractor read from cannot always be read again
                    tries = keep;
                    return;
                }
                seg.pcm = track;
                seg.eng = true;
                engine().start(track, seg, at);
            }));
        });
    }

    private final GaplessEngine.Events engineEvents = new GaplessEngine.Events() {
        @Override public void onReady(Object tag) { guarded("engine ready", () -> engineReady((Seg) tag)); }
        @Override public void onSeeked(Object tag) { guarded("engine seeked", () -> engineSeeked((Seg) tag)); }
        @Override public void onAdvance(Object tag) { guarded("engine advance", () -> engineAdvanced((Seg) tag)); }
        @Override public void onEnded(Object tag) { guarded("engine ended", () -> engineEnded((Seg) tag)); }
        @Override public void onFailed(Object tag, String why, boolean blame) { guarded("engine failed", () -> engineFailed((Seg) tag, why, blame)); }
        @Override public void onBuffering(Object tag, boolean on) { guarded("engine buffering", () -> engineBuffering((Seg) tag, on)); }
    };

    private void engineReady(Seg seg) {
        if (seg != cur || seg.gen != gen || !seg.eng || seg.pcm == null) return;
        seg.prepared = true;
        art(seg.item);
        beginPlayback(seg);
    }

    private void engineSeeked(Seg seg) {
        if (seg != cur || seg.gen != gen || !seg.eng) return;
        buffering = false;
        if (wantPlay) engine().resume();
        sample();
        publish(true);
    }

    /** What plays has moved on to the chained track: the same bookkeeping as a MediaPlayer chain's completion. */
    private void engineAdvanced(Seg seg) {
        if (seg.gen != gen || cur == null) return;
        if (seg != nxt) {                                          // the queue changed after the engine had taken the chained track: go on from the queue
            onCompletion(cur);
            return;
        }
        Seg old = cur;
        reportIfDue(old, true);
        finished(old);
        radioRefillIfDue();
        MEMO.worked();
        cur = seg; nxt = null;
        prefetchPolls = 0; prefetchAt = 0;
        cur.started = true;
        cur.startMs = 0; cur.offsetMs = 0;
        index = cur.index;
        posMs = 0; posAt = SystemClock.elapsedRealtime();
        art = null; artFor = "";
        release(old);
        art(cur.item);
        final String played = cur.item.album;
        IO.execute(() -> OfflineStore.markPlayed(ctx, played));
        sample();
        save();
        publish(true);
    }

    private void engineEnded(Seg seg) {
        if (seg != cur || seg.gen != gen) return;
        MEMO.worked();
        onCompletion(seg);
    }

    private void engineBuffering(Seg seg, boolean on) {
        if (seg != cur || seg.gen != gen || !seg.started) return;
        buffering = on;
        sample();
        publish(true);
        if (on && seg.src != null && wantPlay && PlaybackLevels.measurable(seg.src.cache(), seg.src.dst(), seg.src.rate())) Playback.AUTO.underrun(seg.src.bps());
    }

    private void engineFailed(Seg seg, String why, boolean blame) {
        if (seg.gen != gen) return;
        String key = memoKey(seg.item, seg.level);
        if (seg == nxt) {                                          // the chained track could not be decoded: no chain, it plays when its turn comes (with MediaPlayer if the engine is to blame)
            MEMO.failed(key, blame);
            release(nxt); nxt = null;
            return;
        }
        if (seg != cur) return;
        MEMO.failed(key, blame);
        long at = position();
        Diag.record("gapless: " + key + " leaves the engine at " + at / 1000 + " s: " + why);
        if (why.startsWith("seek:")) {                             // a seek that found the engine on another track: start again at the place asked for
            int keep = tries;
            startItem(index, posMs, wantPlay);
            tries = keep;
            return;
        }
        release(seg);
        cur = null;
        posMs = at; posAt = SystemClock.elapsedRealtime();
        if (blame) { int keep = tries; startItem(index, at, wantPlay); tries = keep; }       // MediaPlayer takes over at the same place (the memory sends this track there)
        else retryLater(0);                                         // the network: the usual waits
    }

    // ---------------------------------------------------------------- track end, errors

    private void onCompletion(Seg seg) {
        if (seg != cur || seg.gen != gen) return;
        if (seg.item.station()) {                                // a live stream does not end: it was cut, so it is opened again
            release(seg); cur = null; posMs = 0; posAt = SystemClock.elapsedRealtime();
            retryLater(0);
            return;
        }
        reportIfDue(seg, true);
        finished(seg);
        radioRefillIfDue();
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
        int n = QueueOps.next(queue.size(), index, repeat, true);
        if (n >= 0) { tries = 0; startItem(n, 0, wantPlay); }
        else endOfQueue();
    }

    private void endOfQueue() {
        stopSession(true);
    }

    private void openFailed(Seg seg, StreamSource.Failure f) {
        release(seg);
        cur = null;
        buffering = false;
        if (seg.item != null && seg.item.station() && !RadioQueue.relayError(f.status).isEmpty()) {       // the server cannot relay this station
            error = RadioQueue.relayError(f.status);
            wantPlay = false;
            releaseLocks();
            save();
            publish(true);
            return;
        }
        if (seg.item != null && seg.item.station() && "station_refused".equals(f.error)) {          // the station turns the relay away: slow, and few, tries
            long wait = RadioQueue.refusedWait(++seg.item.refusals);
            if (wait < 0) {
                error = "station_refused";
                errorNote = f.alt;
                wantPlay = false;
                releaseLocks();
                save();
                publish(true);
                return;
            }
            buffering = true;
            MAIN.removeCallbacks(retryRun);
            MAIN.postDelayed(retryRun, wait);
            publish(true);
            return;
        }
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
        if (seg.item != null && seg.item.station()) stationFail = "network";
        retryLater(f.retryAfterSec > 0 ? Math.min(f.retryAfterSec, 10) * 1000L : 0);
    }

    private void onError(Seg seg, int what, int extra) {
        if (seg == nxt) { release(seg); nxt = null; if (cur != null) cur.chained = false; return; }
        if (seg != cur || seg.gen != gen) return;
        long at = position();
        boolean station = seg.item != null && seg.item.station();
        if (station && !seg.relay) {                              // a direct attempt that failed: counted, and what failed is remembered
            seg.item.directFails++;
            stationFail = RadioQueue.errorKind(what, extra);
        } else if (station) stationFail = "network";
        release(seg);
        cur = null;
        posMs = station ? 0 : at; posAt = SystemClock.elapsedRealtime();
        retryLater(0);
    }

    /** Network drop or a busy server: the same track again at the same place, after a growing wait; gives up after about two minutes. */
    private void retryLater(long minWaitMs) {
        buffering = true;
        if (tries >= BACKOFF_MS.length) {
            buffering = false;
            wantPlay = false;
            error = index < queue.size() && queue.get(index).station() && "format".equals(stationFail) ? "station_format" : "network";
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
        if (cur != null && cur.prepared && cur.started && wantPlay && !buffering) {
            if (cur.eng) { long e = enginePosition(cur); if (e >= 0) return RemotePaths.position(cur.offsetMs, e, durationMs()); }
            else if (cur.mp != null) return RemotePaths.position(cur.offsetMs, playerPosition(), durationMs());
        }
        return posMs + (wantPlay && !buffering && cur != null && cur.started ? SystemClock.elapsedRealtime() - posAt : 0);
    }

    private long playerPosition() {
        Seg c = cur;
        MediaPlayer m = c == null ? null : c.mp;
        if (m == null) return 0;
        try { return m.getCurrentPosition(); } catch (RuntimeException e) { return 0; }
    }

    /** Where the gapless engine is in this track (ms), -1 when it does not know yet; a track the output has left is at its end. */
    private long enginePosition(Seg seg) {
        GaplessEngine e = engine;
        if (e == null || seg.pcm == null) return -1;
        long p = e.positionMs(seg);
        return p == Long.MAX_VALUE ? Math.max(0, durationMs()) : p;
    }

    private void sample() {
        if (cur != null && hasPlayer(cur) && cur.prepared && !cur.pendingStart) {
            long pm = cur.eng ? enginePosition(cur) : playerPosition();
            if (pm < 0) return;
            long p = RemotePaths.position(cur.offsetMs, pm, durationMs());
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
            if (moving && cur.src != null && !cur.item.station() && PlaybackLevels.measurable(cur.src.cache(), cur.src.dst(), cur.src.rate())) {
                Item it = cur.item;
                Playback.AUTO.sample(SystemClock.elapsedRealtime(), cur.src.bps(), PlaybackLevels.bitrate(cur.level, it.rate, it.bits, it.channels, it.format));
            }
            if (wantPlay && cur.prepared) prefetchIfDue();
            radioRefillIfDue();
            if (moving && durationMs() > 0 && durationMs() - position() < 25000) maybePrepareNext();
            if (SystemClock.elapsedRealtime() - lastSave > 10000) save();
        }
        if (cur != null || wantPlay) startTick();
    }

    /** A track listened to for more than half (or to its end) goes to the server once. */
    private void reportIfDue(Seg seg, boolean ended) {
        if (seg.reported || seg.item == null || seg.item.station()) return;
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
                applyVolume(1f);
                if (resumeOnGain) { resumeOnGain = false; play(); }
                break;
            case AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK:
                ducked = true;
                applyVolume(0.3f);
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
            if (!errorNote.isEmpty() && "station_refused".equals(error)) o.put("errorNote", errorNote);
            o.put("session", active).put("repeat", QueueOps.repeatName(repeat)).put("qv", qv);
            if (!radioSeed.isEmpty()) o.put("radio", true);
            if (has && it.station() && !onAir.isEmpty() && stationKey(it).equals(onAirFor)) o.put("onAir", onAir);
            if (tries > 0 && buffering) o.put("retry", tries);
            if (has) {
                JSONObject sig = new JSONObject();
                StreamSource s = cur != null ? cur.src : null;
                String format = s != null && !s.format().isEmpty() ? s.format() : it.station() && !it.codec.isEmpty() ? it.codec.toUpperCase(java.util.Locale.ROOT) : it.format;
                int rate = s != null && s.rate() > 0 ? s.rate() : it.rate, bits = s != null && s.bits() > 0 ? s.bits() : it.bits, ch = s != null && s.channels() > 0 ? s.channels() : it.channels;
                String level0 = it.station() ? it.liveLevel : "";
                boolean relayed = it.station() && it.relayed;                    // a relayed station reports what the relay delivers (the format asked for until its headers are in), never "direct"
                String delivered = s != null && !s.delivered().isEmpty() ? s.delivered()
                        : relayed ? RadioQueue.liveFormat(level0.isEmpty() ? "balanced" : level0, it.live) : it.station() ? "direct" : "";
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
                if (relayed && it.live != null && !level0.isEmpty()) {
                    String failed = RadioQueue.liveFailed(level0, it.live);
                    if (!failed.isEmpty()) {
                        JSONArray fl = new JSONArray();
                        for (String x : failed.split(",")) fl.put(x);
                        sig.put("liveFailed", fl);                                                          // the formats this phone could not play: a fallback happened
                    }
                }
                sig.put("auto", Playback.auto(ctx)).put("autoSteps", Playback.AUTO.steps()).put("autoReason", Playback.AUTO.reason());
                sig.put("network", Playback.metered(ctx) ? "mobile" : "wifi");
                String mix = mixRate();
                if (!mix.isEmpty()) sig.put("mixRate", Integer.parseInt(mix));
                String route = routeName(cur);
                if (!route.isEmpty()) sig.put("route", route);
                if (cur != null && cur.eng && engine != null) sig.put("engine", "gapless").put("out", engine.output());
                else if (cur != null && !it.station()) sig.put("engine", "player");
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
        if (seg != null && seg.eng) {
            try { return routeOf(engine == null ? null : engine.routedDevice()); } catch (Throwable e) { return ""; }
        }
        if (Build.VERSION.SDK_INT < 28 || seg == null || seg.mp == null) return "";
        try { return routeOf(seg.mp.getRoutedDevice()); } catch (Throwable e) { return ""; }
    }

    private static String routeOf(android.media.AudioDeviceInfo d) {
        if (d == null) return "";
        try {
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

    // ---------------------------------------------------------------- the title on air (stations)

    private static final long ON_AIR_MS = 20000, ON_AIR_FIRST_MS = 3000;
    private static final java.util.Map<String, String> ON_AIR = new java.util.concurrent.ConcurrentHashMap<>();    // station id -> the title on air now (the car's radio list shows it)

    /** The title on air of a station the phone is playing now, else "". Any thread. */
    static String onAirTitle(String stationId) { String t = ON_AIR.get(stationId); return t == null ? "" : t; }

    private String onAir = "", onAirFor = "";      // the title the station says is on air, and the station (id|address) it was read for
    private boolean onAirTicking;

    private static String stationKey(Item it) { return it.sid + "|" + it.url; }

    /** The station being played right now (the title is only asked for while it sounds), else null. */
    private Item onAirItem() { return active && wantPlay && !queue.isEmpty() && index < queue.size() && queue.get(index).station() ? queue.get(index) : null; }

    /** Starts asking for the on-air title when a station plays (from publish). A station that sends none changes nothing. */
    private void onAirCheck() {
        if (onAirTicking || onAirItem() == null) return;
        onAirTicking = true;
        onAirTick(ON_AIR_FIRST_MS);
    }

    private void onAirTick(long delay) {
        MAIN.postDelayed(() -> guarded("on air", () -> {
            final Item it = onAirItem();
            if (it == null) { onAirTicking = false; return; }
            final String key = stationKey(it);
            final boolean relayed = it.relayed;
            IO.execute(() -> {
                String title = "";
                try {
                    if (relayed) {               // the server reads it from the relay it runs for this phone
                        HttpsURLConnection h = RemoteClient.request(ctx, "GET", "/r/v1/radio/title", null, null, 5000, 8000);
                        byte[] b = RemoteClient.body(h, 4096);
                        if (h.getResponseCode() == 200) {
                            JSONObject o = new JSONObject(new String(b, "UTF-8"));
                            if (it.sid.equals(o.optString("station", ""))) title = o.optString("title", "");
                        }
                    } else if (RadioQueue.validStationUrl(it.url)) {
                        title = IcyTitle.fetch(it.url, 6000);          // the phone looks at the station itself: the server is not involved
                    }
                } catch (Throwable ignored) { /* no title this time */ }
                final String got = title == null ? "" : title;
                MAIN.post(() -> guarded("on air", () -> {
                    if (!key.equals(onAirFor)) { onAir = ""; onAirFor = key; }
                    Item now = onAirItem();
                    if (now != null && key.equals(stationKey(now)) && !got.equals(onAir)) { onAir = got; ON_AIR.clear(); if (!got.isEmpty()) ON_AIR.put(now.sid, got); publish(true); }
                    if (onAirItem() != null) onAirTick(ON_AIR_MS); else onAirTicking = false;
                }));
            });
        }), delay);
    }

    private void publish(boolean push) {
        lastJson = snapshot();
        onAirCheck();
        updateSession();
        Listener l = listener;
        if (l != null) { try { l.onState(lastJson); } catch (Throwable e) { Diag.error("listener", e); } }
    }

    private void art(final Item it) {
        if (it.cover.isEmpty() || !RemotePaths.artPath(it.cover) || it.cover.equals(artFor)) return;
        artFor = it.cover;
        final String path = it.cover;
        IO.execute(() -> {
            byte[] b = AutoCovers.bytes(ctx, path);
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
            @Override public void onPlay() { if (queue.isEmpty()) AutoPlay.resume(ctx); else play(); }
            @Override public void onPause() { pause(); }
            @Override public void onPlayFromMediaId(String mediaId, Bundle extras) { AutoPlay.fromMediaId(ctx, mediaId); }
            @Override public void onPlayFromSearch(String query, Bundle extras) { AutoPlay.fromSearch(ctx, query, extras); }
            @Override public void onSkipToQueueItem(long id) { queueJump((int) id); }
            @Override public void onCustomAction(String action, Bundle extras) {
                if ("radio".equals(action)) radioHere();
                else if ("fav".equals(action) && !queue.isEmpty() && index < queue.size() && !queue.get(index).station()) {
                    AutoLibrary.toggleFavorite(ctx, queue.get(index).album);
                    updateSession();
                }
            }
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
        boolean onAirNow = it.station() && !onAir.isEmpty() && stationKey(it).equals(onAirFor);        // a station: the title on air first, the station under it
        MediaMetadata.Builder md = new MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE, onAirNow ? onAir : it.title)
                .putString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE, onAirNow ? onAir : it.title)
                .putString(MediaMetadata.METADATA_KEY_ARTIST, onAirNow ? it.title : it.artist)
                .putString(MediaMetadata.METADATA_KEY_ALBUM, it.albumTitle);
        long dur = durationMs();
        if (dur > 0) md.putLong(MediaMetadata.METADATA_KEY_DURATION, dur);
        if (art != null) { md.putBitmap(MediaMetadata.METADATA_KEY_ART, art); md.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, art); }
        md.putString(MediaMetadata.METADATA_KEY_MEDIA_ID, mediaIdOf(it));
        // The car's page builds its lines from the DISPLAY_* keys when a display title is set (MediaMetadata.getDescription): without a
        // display subtitle the artist and the album never show, so they are given here: "Artist - Album" under the title, then the quality.
        // The quality is what the player really receives (the stream's own headers) before what the item announced; the car shows the
        // subtitle line on every head unit but often not the description, so the quality also goes on the subtitle line.
        StreamSource qs = cur != null ? cur.src : null;
        String qual = it.station() ? "" : AutoLines.quality(qs != null && !qs.format().isEmpty() ? qs.format() : it.format,
                qs != null && qs.bits() > 0 ? qs.bits() : it.bits, qs != null && qs.rate() > 0 ? qs.rate() : it.rate);
        md.putString(MediaMetadata.METADATA_KEY_DISPLAY_SUBTITLE, onAirNow || it.station() ? it.title : AutoLines.withQuality(AutoLines.subtitle(it.artist, it.albumTitle), qual));
        md.putString(MediaMetadata.METADATA_KEY_DISPLAY_DESCRIPTION, it.station() ? sourceLine(it) : AutoLines.detail(qual, sourceLine(it)));
        session.setMetadata(md.build());
        updateCarQueue();
        int st = buffering ? PlaybackState.STATE_BUFFERING : wantPlay ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED;
        PlaybackState.Builder pb = new PlaybackState.Builder()
                .setActions(CAR_ACTIONS).setActiveQueueItemId(index)
                .setState(st, position(), wantPlay && !buffering ? 1f : 0f, SystemClock.elapsedRealtime());
        if (!it.station()) {                                    // the car's two extra buttons: the heart of this album, and "radio from this track"
            boolean fav = AutoLibrary.isFavorite(it.album);
            pb.addCustomAction(new PlaybackState.CustomAction.Builder("fav", ctx.getString(fav ? R.string.auto_fav_remove : R.string.auto_fav_add), fav ? R.drawable.ic_auto_fav_on : R.drawable.ic_auto_fav).build());
            pb.addCustomAction(new PlaybackState.CustomAction.Builder("radio", ctx.getString(R.string.auto_radio_track), R.drawable.ic_auto_radio).build());
        }
        session.setPlaybackState(pb.build());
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

    private static String mediaIdOf(Item it) { return it.station() ? AutoTree.station(it.sid.isEmpty() ? "unknown" : it.sid) : AutoTree.track(it.album, it.key); }

    /** Where the sound comes from and at what quality, for the car: "Downloaded · FLAC 16/44.1", "Remote · mobile data · Balanced", "Radio · FLAC". */
    private String sourceLine(Item it) {
        String sep = " \u00b7 ";
        if (it.station()) return ctx.getString(R.string.auto_src_radio) + (it.codec.isEmpty() ? "" : sep + it.codec.toUpperCase(java.util.Locale.ROOT));
        if (isLocal(it)) {
            return ctx.getString(R.string.auto_src_downloaded);
        }
        String level = cur != null ? cur.level : "orig";
        int res = ctx.getResources().getIdentifier("auto_lvl_" + level, "string", R.class.getPackage().getName());
        return ctx.getString(R.string.auto_src_remote) + sep + ctx.getString(Playback.metered(ctx) ? R.string.auto_net_mobile : R.string.auto_net_wifi) + (res == 0 ? "" : sep + ctx.getString(res));
    }

    /** The part of the queue the car lists (a window around the current track), sent again only when it changes. */
    private void updateCarQueue() {
        int[] w = AutoQueue.shown(queue.size(), index);
        String sig = qv + ":" + queue.size() + ":" + w[0];
        if (sig.equals(queueSig)) return;
        queueSig = sig;
        List<MediaSession.QueueItem> out = new ArrayList<>();
        for (int i = w[0]; i < w[1]; i++) {
            Item q = queue.get(i);
            MediaDescription.Builder d = new MediaDescription.Builder().setMediaId(mediaIdOf(q)).setTitle(q.title).setSubtitle(q.artist);
            if (q.station()) { if (RadioQueue.validStationId(q.sid) && !q.cover.isEmpty()) d.setIconUri(Uri.parse("content://" + CoverProvider.AUTHORITY + "/logo/" + q.sid)); }
            else d.setIconUri(Uri.parse("content://" + CoverProvider.AUTHORITY + "/cover/" + q.album));
            out.add(new MediaSession.QueueItem(d.build(), i));      // the id is the position in the whole queue
        }
        session.setQueue(out);
        session.setQueueTitle(ctx.getString(R.string.app_name));
    }

    /** The session's token for the car's media service (main thread). */
    MediaSession.Token sessionToken() {
        ensureSession();
        return session.getSessionToken();
    }

    /** True when a queue is loaded (playing, paused or restored). Main thread. */
    boolean hasQueue() { return !queue.isEmpty(); }

    /** The car shows this and nothing plays: STATE_ERROR with a message, on the shared session. Ignored while something is loaded. Main thread. */
    void carError(String message) {
        if (!queue.isEmpty()) return;
        ensureSession();
        session.setPlaybackState(new PlaybackState.Builder().setActions(CAR_ACTIONS)
                .setState(PlaybackState.STATE_ERROR, 0, 0f, SystemClock.elapsedRealtime()).setErrorMessage(message).build());
        session.setActive(true);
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
