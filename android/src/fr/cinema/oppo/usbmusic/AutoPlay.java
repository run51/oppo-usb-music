package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Plays what the car asks for on the phone, with the app's screen closed: builds the queue natively (AutoLibrary) and hands it to
 * LocalPlayer, which applies the usual quality rules and prefers downloaded files. Called from the session's callbacks (main
 * thread); the work runs on a pool and the queue is handed over on the main thread. Failures show as STATE_ERROR in the car.
 */
final class AutoPlay {
    private AutoPlay() {}

    private static final ExecutorService IO = Executors.newCachedThreadPool();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private static void deliver(final Context c, final String queueJson, final String errorIfNone) {
        MAIN.post(() -> {
            if (queueJson == null) { LocalPlayer.get(c).carError(errorIfNone); return; }
            try { LocalPlayer.get(c).playQueue(queueJson); } catch (Throwable e) { Diag.error("auto play", e); }
        });
    }

    /** The message when nothing could be built: no pairing and no download, no server and no download, or just this one not available. */
    static String why(Context c) {
        AutoTree.Problem p = AutoTree.problem(AutoLibrary.paired(c), OfflineStore.all(c).size(), false);
        return p == AutoTree.Problem.NOT_PAIRED ? c.getString(R.string.auto_err_not_paired)
                : p == AutoTree.Problem.UNREACHABLE ? c.getString(R.string.auto_err_unreachable) : c.getString(R.string.auto_err_unavailable);
    }

    static void fromMediaId(Context ctx, final String mediaId) {
        final Context c = ctx.getApplicationContext();
        final AutoTree.Node n = AutoTree.parse(mediaId);
        switch (n.kind) {
            case ALBUM: case ALBUM_SHUFFLE: case ALBUM_RADIO: case TRACK: case STATION: case SHUFFLE: case ENDLESS: break;
            default: return;
        }
        IO.execute(() -> {
            String json = null;
            try {
                switch (n.kind) {
                    case ALBUM: json = AutoLibrary.albumQueue(c, n.album, null); break;
                    case TRACK: json = AutoLibrary.albumQueue(c, n.album, n.key); break;
                    case STATION: json = AutoLibrary.stationQueue(c, n.station); break;
                    case SHUFFLE: json = AutoLibrary.shuffleQueue(c); break;
                    case ALBUM_SHUFFLE: json = shuffled(AutoLibrary.albumQueue(c, n.album, null)); break;
                    case ALBUM_RADIO: json = "{\"items\":[],\"index\":0,\"radio\":\"" + n.album + "\"}"; break;     // the player asks the server (or the phone's own files) for tracks like it
                    case ENDLESS: {
                        String seed = AutoLibrary.endlessSeed(c);
                        json = seed == null ? null : "{\"items\":[],\"index\":0,\"radio\":\"" + seed + "\"}";
                        break;
                    }
                    default: break;
                }
            } catch (Throwable e) { Diag.error("auto media id", e); }
            deliver(c, json, why(c));
        });
    }

    /** "Play music" with no words (also the play button with nothing loaded). Main thread. */
    static void resume(Context ctx) {
        final Context c = ctx.getApplicationContext();
        final LocalPlayer p = LocalPlayer.get(c);
        if (p.hasQueue()) { p.play(); return; }
        IO.execute(() -> {
            String json = null;
            try {
                String last = lastHeldAlbum(c);
                int downloaded = AutoLibrary.downloaded(c).size();
                switch (AutoQueue.emptyVoice(false, last != null, downloaded, AutoLibrary.paired(c))) {
                    case LAST_PLAYED_ALBUM: json = AutoLibrary.albumQueue(c, last, null); break;
                    case SHUFFLE_DOWNLOADED: json = AutoLibrary.shuffleQueue(c); break;
                    case SERVER_HISTORY: {
                        List<AutoTree.Album> h = AutoLibrary.albums(c, AutoTree.RECENT).albums;
                        if (!h.isEmpty()) json = AutoLibrary.albumQueue(c, h.get(0).id, null);
                        break;
                    }
                    default: break;
                }
            } catch (Throwable e) { Diag.error("auto resume", e); }
            deliver(c, json, why(c));
        });
    }

    private static String lastHeldAlbum(Context c) {
        String best = null;
        long at = -1;
        for (Map.Entry<String, Long> e : OfflineStore.lastPlayed(c).entrySet())
            if (e.getValue() > at && OfflineStore.hasAlbum(c, e.getKey())) { best = e.getKey(); at = e.getValue(); }
        return best;
    }

    static void fromSearch(Context ctx, final String query, Bundle extras) {
        final Context c = ctx.getApplicationContext();
        final String text = AutoSearch.text(query, extras == null ? null : extras.getString(MediaStore.EXTRA_MEDIA_ARTIST),
                extras == null ? null : extras.getString(MediaStore.EXTRA_MEDIA_ALBUM), extras == null ? null : extras.getString(MediaStore.EXTRA_MEDIA_TITLE));
        if (text.isEmpty()) { resume(c); return; }
        IO.execute(() -> {
            String json = null;
            try {
                List<AutoTree.Album> all = new ArrayList<>(AutoLibrary.library(c).values());
                List<AutoTree.Album> hits = AutoSearch.albums(text, all, AutoLibrary.heldIds(c));
                List<AutoTree.Station> st = AutoLibrary.paired(c) ? AutoSearch.stations(text, AutoLibrary.favoriteStations(c)) : new ArrayList<AutoTree.Station>();
                boolean stationFirst = !st.isEmpty() && (hits.isEmpty() || AutoTree.fold(st.get(0).name).equals(AutoTree.fold(text)));
                if (stationFirst) json = AutoLibrary.stationQueue(c, st.get(0).id);
                else if (!hits.isEmpty()) {
                    List<AutoTree.Album> group = AutoSearch.artistGroup(text, hits, 3);     // "play <artist>": a few of their albums
                    if (group.size() > 1) {
                        List<String> parts = new ArrayList<>();
                        for (AutoTree.Album a : group) { String q = AutoLibrary.albumQueue(c, a.id, null); if (q != null) parts.add(q); }
                        json = merge(parts);
                    } else json = AutoLibrary.albumQueue(c, hits.get(0).id, null);
                }
            } catch (Throwable e) { Diag.error("auto search", e); }
            deliver(c, json, json == null && !AutoLibrary.paired(c) && OfflineStore.all(c).isEmpty() ? why(c) : String.format(java.util.Locale.ROOT, c.getString(R.string.auto_err_nothing_found), text));
        });
    }

    /** The queue's items in a random order, starting at the first. Null stays null. */
    static String shuffled(String queue) {
        if (queue == null) return null;
        try {
            JSONArray a = new JSONObject(queue).getJSONArray("items");
            List<Object> l = new ArrayList<>();
            for (int i = 0; i < a.length(); i++) l.add(a.get(i));
            java.util.Collections.shuffle(l);
            return new JSONObject().put("items", new JSONArray(l)).put("index", 0).toString();
        } catch (Exception e) {
            return null;
        }
    }

    /** Several {"items":[...]} queues as one, in order, starting at the first item. Null when none. */
    static String merge(List<String> queues) {
        try {
            JSONArray items = new JSONArray();
            for (String q : queues) { JSONArray a = new JSONObject(q).getJSONArray("items"); for (int i = 0; i < a.length(); i++) items.put(a.get(i)); }
            return items.length() == 0 ? null : new JSONObject().put("items", items).put("index", 0).toString();
        } catch (Exception e) {
            return null;
        }
    }
}
