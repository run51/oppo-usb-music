package fr.cinema.oppo.usbmusic;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.drawable.Icon;
import android.media.AudioAttributes;
import android.media.AudioManager;
import android.media.MediaMetadata;
import android.media.VolumeProvider;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Lock-screen / notification controls for the music the OPPO plays.
 * The page sends the player state (GET /api/status of the service) through window.OppoMusic.status(json);
 * in the background the app asks the service itself. Buttons send POST /api/key {"key": ...}.
 * When the service has a volume control (the Denon, or the OPPO itself: status.volume), the session declares a remote
 * volume: the phone's volume keys set it, also on the lock screen, with Android's own volume panel.
 * All state changes run on the main thread.
 */
final class MediaControls {

    static final String ACTION_COMMAND = "fr.cinema.oppo.usbmusic.COMMAND";
    static final String EXTRA_KEY = "key";

    private static final String CHANNEL = "playback";
    private static final int NOTIFICATION_ID = 1;
    private static final ExecutorService IO = Executors.newFixedThreadPool(2);
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final long POLL_MS = 5000;

    private static MediaControls instance;

    private final Context app;
    private MediaSession session;
    private boolean shown;
    private String base = "", title = "", subtitle = "", image = "";
    private boolean playing, buffering;
    private long positionMs, durationMs;
    private JSONObject volumeState;
    private VolumeProvider volume;
    private String volumeKey = "";
    private double volumeMin, volumeStep = 1;
    private long volumeTouched;

    private final Map<String, Bitmap> artCache = new LinkedHashMap<String, Bitmap>(4, 0.75f, true) {
        @Override protected boolean removeEldestEntry(Map.Entry<String, Bitmap> eldest) { return size() > 4; }
    };
    private String artLoading;

    /** While the notification is shown the app polls the service: in the background the page stops. */
    private final Runnable poll = new Runnable() {
        @Override public void run() {
            if (!shown) return;
            refresh(app);
            MAIN.postDelayed(this, POLL_MS);
        }
    };
    private boolean polling;

    private MediaControls(Context context) {
        app = context.getApplicationContext();
    }

    /** Main thread only. */
    static MediaControls get(Context context) {
        if (instance == null) instance = new MediaControls(context);
        return instance;
    }

    /** Main thread only; null if there are no controls yet. */
    static MediaControls peek() {
        return instance;
    }

    static String server(Context context) {
        return context.getApplicationContext().getSharedPreferences(MainActivity.PREFS, Context.MODE_PRIVATE)
                .getString(MainActivity.KEY_SERVER, "").replaceAll("/+$", "");
    }

    private static String str(JSONObject o, String key) {
        return o == null || o.isNull(key) ? "" : o.optString(key, "").trim();
    }

    /**
     * Applies a /api/status answer. Shown while a title plays or is paused, kept while loading, removed
     * otherwise. Returns true when it plays or is paused.
     */
    boolean apply(String serverBase, String json) {
        if (LocalPlayer.active()) { hide(); return false; }      // the phone plays: the OPPO's session stays out of the way
        JSONObject s;
        try { s = new JSONObject(json); } catch (Exception e) { return false; }
        String state = s.optBoolean("reachable", false) ? str(s, "state").toUpperCase(Locale.ROOT) : "";
        JSONObject album = s.optJSONObject("album"), info = s.optJSONObject("info");
        String track = str(s, "title");
        String t = !track.isEmpty() ? track : album != null ? str(album, "title") : info != null
                ? (str(info, "title").isEmpty() ? str(info, "album") : str(info, "title")) : "";
        boolean active = state.equals("PLAY") || state.equals("PAUSE");
        if (t.isEmpty() || !(active || (shown && state.equals("LOADING")))) {
            hide();
            return false;
        }
        base = serverBase;
        title = t;
        if (album != null) {
            subtitle = track.isEmpty() ? str(album, "artist") : str(album, "artist") + " — " + str(album, "title");
        } else if (info != null) {
            String artist = str(info, "artist"), alb = str(info, "album");
            subtitle = !str(info, "title").isEmpty() && !alb.isEmpty() ? (artist.isEmpty() ? alb : artist + " — " + alb) : artist;
        } else {
            subtitle = "";
        }
        int n = s.optInt("track", 0), total = s.optInt("tracks", 0);
        if (n > 0) {
            String tr = app.getString(R.string.media_track, total > 0 ? n + "/" + total : String.valueOf(n));
            subtitle = subtitle.isEmpty() ? tr : subtitle + " · " + tr;
        }
        long elapsed = s.isNull("elapsed") ? 0 : Math.max(0, s.optLong("elapsed", 0));
        long remaining = s.isNull("remaining") ? -1 : s.optLong("remaining", -1);
        positionMs = elapsed * 1000L;
        durationMs = remaining >= 0 ? (elapsed + remaining) * 1000L : 0;
        image = album != null && album.optBoolean("cover", false)
                ? base + "/api/cover/" + str(album, "id") + "?s=600" : "";
        buffering = state.equals("LOADING");
        playing = state.equals("PLAY");
        volumeState = s.optJSONObject("volume");
        render();
        return active;
    }

    /** Removes the notification and releases the session. */
    void hide() {
        shown = false;
        polling = false;
        MAIN.removeCallbacks(poll);
        NotificationManager nm = (NotificationManager) app.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null) nm.cancel(NOTIFICATION_ID);
        if (session != null) {
            session.setActive(false);
            session.release();
            session = null;
        }
        volume = null;
        volumeKey = "";
    }

    /**
     * The session's volume: remote (the amplifier's or the OPPO's, in steps of status.volume.step from min to max)
     * while one is available, else the phone's own. The provider sends absolute volumes, so quick presses add up.
     */
    private void applyVolume(JSONObject v) {
        String control = str(v, "control");
        boolean ok = ("denon".equals(control) || "oppo".equals(control)) && v.optBoolean("available", false) && !v.isNull("volume");
        if (!ok) {
            if (volume != null) {
                session.setPlaybackToLocal(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build());
                volume = null;
                volumeKey = "";
            }
            return;
        }
        double min = v.optDouble("min", 0), max = v.optDouble("max", 100), step = v.optDouble("step", 1);
        if (!(step > 0)) step = 1;
        int steps = Math.max(1, (int) Math.round((max - min) / step));
        int current = Math.max(0, Math.min(steps, (int) Math.round((v.optDouble("volume", min) - min) / step)));
        String key = control + ":" + steps + ":" + min + ":" + step;
        if (volume == null || !key.equals(volumeKey)) {
            volumeMin = min;
            volumeStep = step;
            volumeKey = key;
            volume = new VolumeProvider(VolumeProvider.VOLUME_CONTROL_ABSOLUTE, steps, current) {
                @Override public void onAdjustVolume(int direction) {
                    if (direction == 0) return;
                    setVolumeTo(this, getCurrentVolume() + direction);
                }
                @Override public void onSetVolumeTo(int to) {
                    setVolumeTo(this, to);
                }
            };
            session.setPlaybackToRemote(volume);
        } else if (SystemClock.elapsedRealtime() - volumeTouched > 2500) {
            volume.setCurrentVolume(current);     // changed elsewhere (the page, the amplifier's remote)
        }
    }

    private void setVolumeTo(VolumeProvider p, int to) {
        int v = Math.max(0, Math.min(p.getMaxVolume(), to));
        volumeTouched = SystemClock.elapsedRealtime();
        p.setCurrentVolume(v);
        final String b = server(app);
        if (b.isEmpty()) return;
        final String body = String.format(Locale.ROOT, "{\"volume\":%.1f}", volumeMin + v * volumeStep);
        IO.execute(() -> request("POST", b + "/api/volume", body));
    }

    /** The app's own volume keys (in the foreground): to the remote volume when there is one, with the volume panel. */
    boolean adjustVolume(int direction) {
        if (session == null || volume == null) return false;
        session.getController().adjustVolume(direction, AudioManager.FLAG_SHOW_UI);
        return true;
    }

    private void render() {
        shown = true;
        if (!polling) { polling = true; MAIN.postDelayed(poll, POLL_MS); }
        ensureSession();
        applyVolume(volumeState);
        Bitmap art = image.isEmpty() ? null : artCache.get(image);
        if (art == null && !image.isEmpty()) loadArt(image);

        MediaMetadata.Builder md = new MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE, title)
                .putString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE, title);
        if (!subtitle.isEmpty()) {
            md.putString(MediaMetadata.METADATA_KEY_ARTIST, subtitle)
              .putString(MediaMetadata.METADATA_KEY_DISPLAY_SUBTITLE, subtitle);
        }
        if (durationMs > 0) md.putLong(MediaMetadata.METADATA_KEY_DURATION, durationMs);
        if (art != null) md.putBitmap(MediaMetadata.METADATA_KEY_ART, art);
        session.setMetadata(md.build());

        int st = buffering ? PlaybackState.STATE_BUFFERING : playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED;
        session.setPlaybackState(new PlaybackState.Builder()
                .setActions(PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE | PlaybackState.ACTION_PLAY_PAUSE
                        | PlaybackState.ACTION_SKIP_TO_NEXT | PlaybackState.ACTION_SKIP_TO_PREVIOUS | PlaybackState.ACTION_STOP)
                .setState(st, positionMs, playing ? 1f : 0f, SystemClock.elapsedRealtime())
                .build());
        session.setActive(true);

        Notification.Builder nb = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(app, ensureChannel()) : legacyBuilder();
        nb.setSmallIcon(R.drawable.ic_notification)
          .setContentTitle(title)
          .setContentText(subtitle.isEmpty() ? null : subtitle)
          .setContentIntent(openApp())
          .setVisibility(Notification.VISIBILITY_PUBLIC)
          .setOngoing(playing)
          .setShowWhen(false)
          .setOnlyAlertOnce(true)
          .addAction(action(R.drawable.ic_media_previous, R.string.media_previous, "prev"))
          .addAction(playing
                  ? action(R.drawable.ic_media_pause, R.string.media_pause, "pause")
                  : action(R.drawable.ic_media_play, R.string.media_play, "play"))
          .addAction(action(R.drawable.ic_media_next, R.string.media_next, "next"))
          .addAction(action(R.drawable.ic_media_stop, R.string.media_stop, "stop"))
          .setStyle(new Notification.MediaStyle()
                  .setMediaSession(session.getSessionToken())
                  .setShowActionsInCompactView(0, 1, 2));
        if (art != null) nb.setLargeIcon(art);
        NotificationManager nm = (NotificationManager) app.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        try {
            nm.notify(NOTIFICATION_ID, nb.build());
        } catch (SecurityException e) {
            // notifications refused: the MediaSession alone still handles the media buttons
        }
    }

    @SuppressWarnings("deprecation")
    private Notification.Builder legacyBuilder() {
        return new Notification.Builder(app).setPriority(Notification.PRIORITY_LOW);
    }

    private String ensureChannel() {
        NotificationManager nm = (NotificationManager) app.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm != null && Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, app.getString(R.string.channel_playback), NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            ch.setSound(null, null);
            ch.setLockscreenVisibility(Notification.VISIBILITY_PUBLIC);
            nm.createNotificationChannel(ch);
        }
        return CHANNEL;
    }

    private void ensureSession() {
        if (session != null) return;
        session = new MediaSession(app, "OPPO USB Music");
        session.setFlags(MediaSession.FLAG_HANDLES_MEDIA_BUTTONS | MediaSession.FLAG_HANDLES_TRANSPORT_CONTROLS);
        session.setSessionActivity(openApp());
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { command("play"); }
            @Override public void onPause() { command("pause"); }
            @Override public void onSkipToNext() { command("next"); }
            @Override public void onSkipToPrevious() { command("prev"); }
            @Override public void onStop() { command("stop"); }
        }, MAIN);
    }

    private void command(String key) {
        if ("pause".equals(key)) { playing = false; render(); }
        else if ("play".equals(key)) { playing = true; render(); }
        else if ("stop".equals(key)) hide();
        send(app, key);
    }

    private PendingIntent openApp() {
        Intent i = new Intent(app, MainActivity.class)
                .setAction(Intent.ACTION_MAIN)
                .addCategory(Intent.CATEGORY_LAUNCHER)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return PendingIntent.getActivity(app, 0, i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    private Notification.Action action(int icon, int label, String key) {
        Intent i = new Intent(app, CommandReceiver.class).setAction(ACTION_COMMAND).putExtra(EXTRA_KEY, key);
        PendingIntent pi = PendingIntent.getBroadcast(app, key.hashCode(), i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Action.Builder(Icon.createWithResource(app, icon), app.getString(label), pi).build();
    }

    private void loadArt(final String url) {
        if (url.equals(artLoading)) return;
        artLoading = url;
        IO.execute(() -> {
            Bitmap bmp = null;
            HttpURLConnection c = null;
            try {
                c = (HttpURLConnection) new URL(url).openConnection();
                c.setConnectTimeout(5000);
                c.setReadTimeout(8000);
                if (c.getResponseCode() == 200) {
                    try (InputStream in = c.getInputStream()) { bmp = BitmapFactory.decodeStream(in); }
                }
            } catch (Exception e) {
                // no artwork
            } finally {
                if (c != null) c.disconnect();
            }
            final Bitmap result = bmp;
            MAIN.post(() -> {
                if (url.equals(artLoading)) artLoading = null;
                if (result == null) return;
                artCache.put(url, result);
                if (shown && url.equals(image)) render();
            });
        });
    }

    // ---------------------------------------------------------------- service requests (worker threads)

    private static String request(String method, String url, String body) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url).openConnection();
            c.setRequestMethod(method);
            c.setConnectTimeout(5000);
            c.setReadTimeout(30000);   // starting a disc can take a while
            c.setRequestProperty("Accept", "application/json");
            if (body != null) {
                byte[] data = body.getBytes(StandardCharsets.UTF_8);
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                c.setFixedLengthStreamingMode(data.length);
                try (OutputStream out = c.getOutputStream()) { out.write(data); }
            }
            if (c.getResponseCode() != 200) return null;
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
            return out.toString("UTF-8");
        } catch (Exception e) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    /** Reads GET /api/status and applies it. */
    static void refresh(Context context) {
        final Context app = context.getApplicationContext();
        final String b = server(app);
        if (b.isEmpty()) return;
        IO.execute(() -> {
            final String json = request("GET", b + "/api/status", null);
            if (json != null) MAIN.post(() -> get(app).apply(b, json));
        });
    }

    static boolean validKey(String key) {
        return "play".equals(key) || "pause".equals(key) || "prev".equals(key) || "next".equals(key) || "stop".equals(key);
    }

    /** POST /api/key {"key": key}, then shows the new state, also with the app in the background. */
    static void send(Context context, final String key) {
        final Context app = context.getApplicationContext();
        final String b = server(app);
        if (!validKey(key) || b.isEmpty()) return;
        IO.execute(() -> {
            request("POST", b + "/api/key", "{\"key\":\"" + key + "\"}");
            try { Thread.sleep(900); } catch (InterruptedException ignored) { }
            final String json = request("GET", b + "/api/status", null);
            if (json != null) MAIN.post(() -> get(app).apply(b, json));
        });
    }
}
