package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * What the car's browse tree and its play commands read: the downloaded albums (OfflineStore, no network), the server's library,
 * history, favourites, Listen later and radio stations (the same routes the page uses, through RemoteProxy, so the copies it
 * keeps answer when the server does not), and the queues built from them for LocalPlayer. All blocking: never on the main thread.
 * The id lists are also kept here (the proxy keeps only what carries an ETag), and without a server only downloaded albums are listed.
 */
final class AutoLibrary {
    private AutoLibrary() {}

    private static final String PREFS = "auto_cache";
    private static final long LIBRARY_MS = 120000;
    private static final Map<String, String> STATIONS = new ConcurrentHashMap<>();      // station id -> its queue item (JSON), from the last lists shown
    private static Map<String, AutoTree.Album> library;
    private static long libraryAt;

    /** True when the phone has a network at all (the server may still not answer). */
    static boolean online(Context c) {
        try {
            ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
            return cm != null && cm.getActiveNetwork() != null;
        } catch (RuntimeException e) {
            return true;
        }
    }

    static boolean paired(Context c) { return RemoteClient.endpoint(c) != null; }

    /** Forgets what belongs to the server (unpairing, another server). */
    static void forget(Context c) {
        c.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().commit();
        STATIONS.clear();
        synchronized (AutoLibrary.class) { library = null; libraryAt = 0; }
    }

    private static String get(Context c, String path) {
        if (!paired(c) || !online(c)) return null;
        byte[] b = RemoteProxy.fetch(c, path);
        return b == null ? null : new String(b, StandardCharsets.UTF_8);
    }

    // ---------------------------------------------------------------- albums

    static List<AutoTree.Album> downloaded(Context c) {
        List<AutoTree.Album> out = new ArrayList<>();
        try {
            JSONArray a = new JSONArray(OfflineStore.albumsInfo(c));
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                String id = o.optString("id", "");
                if (RemotePaths.validId(id)) out.add(new AutoTree.Album(id, o.optString("title", ""), o.optString("artist", ""), o.optString("artistId", ""), o.optString("genre", "")));
            }
        } catch (Exception e) {
            Diag.record("auto downloaded: " + e);
        }
        return out;
    }

    static Set<String> heldIds(Context c) {
        Set<String> out = new HashSet<>();
        for (OfflineStore.Entry e : OfflineStore.all(c)) out.add(e.album);
        return out;
    }

    /** Every album the car can name: the server's library when it answers (or the proxy's copy of it), plus the downloaded ones. */
    static synchronized Map<String, AutoTree.Album> library(Context c) {
        long now = System.currentTimeMillis();
        if (library != null && now - libraryAt < LIBRARY_MS) return library;
        Map<String, AutoTree.Album> m = new LinkedHashMap<>();
        String js = get(c, "/api/library");
        boolean fromServer = false;
        if (js != null) {
            try {
                JSONArray a = new JSONObject(js).optJSONArray("albums");
                for (int i = 0; a != null && i < a.length(); i++) {
                    JSONObject o = a.getJSONObject(i);
                    String id = o.optString("id", "");
                    if (RemotePaths.validId(id)) m.put(id, new AutoTree.Album(id, o.optString("title", ""), o.optString("artist", ""), o.optString("artistId", ""), o.optString("genre", "")));
                }
                fromServer = true;
            } catch (Exception e) {
                Diag.record("auto library: " + e);
            }
        }
        for (AutoTree.Album a : downloaded(c)) if (!m.containsKey(a.id)) m.put(a.id, a);
        if (fromServer) { library = m; libraryAt = now; }
        return m;
    }

    /** True when the library in memory came from the server (not just the downloaded albums). */
    private static synchronized boolean libraryLive() { return library != null; }

    private static SharedPreferences cache(Context c) { return c.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE); }

    /** The ids of /api/history (album of each entry), /api/later or /api/favorites: from the server, else the last ones seen; null when neither. */
    private static List<String> ids(Context c, String path, boolean[] live) {
        String js = get(c, path);
        List<String> out = parseIds(js);
        live[0] = out != null;
        if (out != null) cache(c).edit().putString(path, js).apply();
        else out = parseIds(cache(c).getString(path, null));
        if (out != null && "/api/favorites".equals(path)) { synchronized (FAVS) { FAVS.clear(); FAVS.addAll(out); } }
        return out;
    }

    private static final Set<String> FAVS = new HashSet<>();      // album ids hearted, as last seen (the now-playing heart reads it without any I/O)

    static boolean isFavorite(String album) { synchronized (FAVS) { return FAVS.contains(album); } }

    /** Loads the hearts in the background (the car is connecting). */
    static void warm(final Context c) {
        new Thread(() -> { try { if (paired(c)) ids(c, "/api/favorites", new boolean[1]); } catch (Throwable e) { Diag.record("auto warm: " + e); } }, "auto-warm").start();
    }

    /** The heart of the car's now-playing screen: toggles it for the album, through the same queue as the page (sent later without a network). Returns the new state. */
    static boolean toggleFavorite(Context c, String album) {
        boolean on;
        synchronized (FAVS) { on = !FAVS.contains(album); if (on) FAVS.add(album); else FAVS.remove(album); }
        FavoriteLog.FAVORITES.add(c, album, on);
        return on;
    }

    // ---------------------------------------------------------------- smart lists

    private static final String SMART_PATH = "/api/smart";

    /** The household's smart lists (GET /api/smart through the proxy's copy when the server is down); empty when none was ever seen. */
    static List<AutoTree.SmartList> smartLists(Context c, boolean[] live) {
        String js = paired(c) ? get(c, SMART_PATH) : null;
        List<AutoTree.SmartList> out = parseSmart(c, js);
        live[0] = out != null;
        if (out != null) cache(c).edit().putString(SMART_PATH, js).apply();
        else out = parseSmart(c, cache(c).getString(SMART_PATH, null));
        return out == null ? new ArrayList<AutoTree.SmartList>() : out;
    }

    static List<AutoTree.SmartList> parseSmart(Context c, String js) {
        if (js == null) return null;
        try {
            JSONArray a = new JSONObject(js).getJSONArray("lists");
            List<AutoTree.SmartList> out = new ArrayList<>();
            for (int i = 0; i < a.length() && i < 50; i++) {
                JSONObject o = a.getJSONObject(i);
                String id = o.optString("id", "");
                if (!RemotePaths.validId(id)) continue;
                List<String> albums = new ArrayList<>();
                JSONArray ids = o.optJSONArray("ids");
                for (int k = 0; ids != null && k < ids.length(); k++) if (RemotePaths.validId(ids.optString(k, ""))) albums.add(ids.getString(k));
                List<Boolean> phone = new ArrayList<>();
                JSONArray rules = o.optJSONArray("rules");
                for (int k = 0; rules != null && k < rules.length(); k++) {
                    JSONObject r = rules.optJSONObject(k);
                    if (r != null && "dl".equals(r.optString("f"))) phone.add("yes".equals(r.optString("op")));
                }
                out.add(new AutoTree.SmartList(id, smartName(c, o.optString("name", ""), o.optString("preset", "")), albums, o.optBoolean("phone", false), "any".equals(o.optString("match")), phone));
            }
            return out;
        } catch (Exception e) {
            return null;
        }
    }

    /** The name of a list: its own, else the ready-made list's, in the phone's language. */
    private static String smartName(Context c, String name, String preset) {
        if (!name.isEmpty() || !preset.matches("^[a-z0-9]{1,12}$")) return name;
        int res = c.getResources().getIdentifier("auto_sl_" + preset, "string", R.class.getPackage().getName());
        return res == 0 ? preset : c.getString(res);
    }

    /** The albums of one list, in its order, capped as the other lists are by the tree. Nothing for a list that is gone. */
    static List<AutoTree.Album> smartAlbums(Context c, String listId) {
        boolean[] live = new boolean[1];
        Map<String, AutoTree.Album> known = library(c);
        for (AutoTree.SmartList l : smartLists(c, live)) {
            if (!l.id.equals(listId)) continue;
            return AutoTree.resolve(AutoTree.smartMembers(l, heldIds(c), live[0]), known);
        }
        return new ArrayList<AutoTree.Album>();
    }

    static List<AutoTree.Artist> artists(Context c) { return AutoTree.artists(new ArrayList<>(library(c).values())); }

    static List<AutoTree.Genre> genres(Context c) { return AutoTree.genres(new ArrayList<>(library(c).values())); }

    static List<AutoTree.Album> ofArtist(Context c, String artistId) { return AutoTree.ofArtist(new ArrayList<>(library(c).values()), artistId); }

    static List<AutoTree.Album> ofGenre(Context c, String slug) { return AutoTree.ofGenre(new ArrayList<>(library(c).values()), slug); }

    /** An album id to start the endless radio from: the one played last (the server's history, else the phone's), else any album. Null when there is none. */
    static String endlessSeed(Context c) {
        List<AutoTree.Album> recent = albums(c, AutoTree.RECENT).albums;
        if (!recent.isEmpty()) return recent.get(0).id;
        Map<String, AutoTree.Album> lib = library(c);
        return lib.isEmpty() ? null : lib.keySet().iterator().next();
    }

    private static List<String> parseIds(String js) {
        if (js == null) return null;
        try {
            JSONArray a = new JSONArray(js);
            List<String> out = new ArrayList<>();
            for (int i = 0; i < a.length(); i++) {
                Object o = a.get(i);
                String id = o instanceof JSONObject ? ((JSONObject) o).optString("album", "") : String.valueOf(o);
                if (RemotePaths.validId(id)) out.add(id);
            }
            return out;
        } catch (Exception e) {
            return null;
        }
    }

    /** Result of a list: what to show, and whether the server's answer (or a remembered one) was behind it. */
    static final class Listing {
        final List<AutoTree.Album> albums;
        final boolean reachable;
        Listing(List<AutoTree.Album> albums, boolean reachable) { this.albums = albums; this.reachable = reachable; }
    }

    static Listing albums(Context c, String list) {
        if (AutoTree.DOWNLOADED.equals(list)) return new Listing(AutoTree.sorted(downloaded(c)), true);
        if (AutoTree.LIB_ALBUMS.equals(list)) {
            Map<String, AutoTree.Album> all = library(c);
            boolean live = paired(c) && libraryLive();
            List<AutoTree.Album> l = new ArrayList<>(all.values());
            return new Listing(AutoTree.sorted(live ? l : AutoTree.held(l, heldIds(c))), live || !paired(c));
        }
        String path = AutoTree.RECENT.equals(list) ? "/api/history" : AutoTree.LATER.equals(list) ? "/api/later" : "/api/favorites";
        Set<String> held = heldIds(c);
        boolean[] live = new boolean[1];
        List<String> ids = paired(c) ? ids(c, path, live) : null;
        if (ids == null) {
            if (AutoTree.RECENT.equals(list)) {                    // no server: the albums played on the phone, newest first
                List<AutoTree.Album> out = new ArrayList<>();
                Map<String, Long> played = OfflineStore.lastPlayed(c);
                Map<String, AutoTree.Album> known = new LinkedHashMap<>();
                for (AutoTree.Album a : downloaded(c)) known.put(a.id, a);
                List<String> order = new ArrayList<>(played.keySet());
                java.util.Collections.sort(order, (x, y) -> Long.compare(played.get(y), played.get(x)));
                return new Listing(AutoTree.resolve(order, known), false);
            }
            return new Listing(new ArrayList<AutoTree.Album>(), !paired(c));
        }
        Map<String, AutoTree.Album> known = library(c);
        List<AutoTree.Album> all = AutoTree.resolve(ids, known);
        return new Listing(live[0] ? all : AutoTree.held(all, held), live[0]);
    }

    // ---------------------------------------------------------------- stations

    private static String ensureStation(Context c, JSONObject st) throws org.json.JSONException {
        String id = st.optString("id", "");
        String url = st.optString("url", "");
        if (!RadioQueue.validStationId(id) || !RadioQueue.validStationUrl(url)) return null;
        String sub = join(st.optString("label", ""), st.optString("country", ""));
        String logo = st.isNull("logo") ? "" : st.optString("logo", "");
        JSONObject item = new JSONObject().put("url", url).put("sid", id).put("codec", st.optString("codec", "")).put("bitrate", st.optInt("bitrate", 0))
                .put("relay", st.optBoolean("relay", false)).put("title", st.optString("name", id)).put("artist", sub).put("albumTitle", "")
                .put("cover", logo).put("mode", "radio");
        if (STATIONS.size() > 600) STATIONS.clear();
        STATIONS.put(id, item.toString());
        return id;
    }

    private static String join(String a, String b) { return a.isEmpty() ? b : b.isEmpty() ? a : a + " · " + b; }

    private static List<AutoTree.Station> parseStations(Context c, JSONArray a) {
        List<AutoTree.Station> out = new ArrayList<>();
        for (int i = 0; a != null && i < a.length(); i++) {
            try {
                JSONObject st = a.getJSONObject(i);
                String id = ensureStation(c, st);
                if (id != null) out.add(new AutoTree.Station(id, st.optString("name", id), join(st.optString("label", ""), st.optString("country", "")), st.isNull("logo") ? "" : st.optString("logo", "")));
            } catch (Exception ignored) { /* a bad entry */ }
        }
        return out;
    }

    static List<AutoTree.Station> favoriteStations(Context c) {
        String js = get(c, "/r/v1/radio/stations?list=favorites");
        try { return js == null ? new ArrayList<AutoTree.Station>() : parseStations(c, new JSONObject(js).optJSONArray("stations")); }
        catch (Exception e) { return new ArrayList<AutoTree.Station>(); }
    }

    private static JSONObject home(Context c) {
        String cc = Locale.getDefault().getCountry();
        String q = "/r/v1/radio/stations?list=home&lang=" + ("fr".equals(Locale.getDefault().getLanguage()) ? "fr" : "en") + (cc != null && cc.matches("^[A-Za-z]{2}$") ? "&country=" + cc.toUpperCase(Locale.ROOT) : "");
        String js = get(c, q);
        try { JSONObject o = js == null ? null : new JSONObject(js).optJSONObject("sections"); return o; } catch (Exception e) { return null; }
    }

    /** The featured sections the server offers (keys), in its order, without the favourites. */
    static List<String> featuredSections(Context c) {
        List<String> out = new ArrayList<>();
        JSONObject s = home(c);
        if (s == null) return out;
        java.util.Iterator<String> it = s.keys();
        while (it.hasNext()) {
            String k = AutoTree.sectionKey(it.next());
            if (!k.isEmpty() && s.optJSONArray(k) != null && s.optJSONArray(k).length() > 0) out.add(k);
        }
        return out;
    }

    static List<AutoTree.Station> sectionStations(Context c, String key) {
        JSONObject s = home(c);
        return s == null ? new ArrayList<AutoTree.Station>() : parseStations(c, s.optJSONArray(key));
    }

    /** The queue item of a station seen in a list, else looked up again in the favourites and the featured lists. Null when unknown. */
    static String stationItem(Context c, String id) {
        String js = STATIONS.get(id);
        if (js == null) { favoriteStations(c); js = STATIONS.get(id); }
        if (js == null) { JSONObject s = home(c); if (s != null) { java.util.Iterator<String> it = s.keys(); while (it.hasNext()) parseStations(c, s.optJSONArray(it.next())); } js = STATIONS.get(id); }
        return js;
    }

    // ---------------------------------------------------------------- queues

    /** {"items":[...],"index":n} for a station. */
    static String stationQueue(Context c, String id) {
        String item = stationItem(c, id);
        return item == null ? null : "{\"items\":[" + item + "],\"index\":0}";
    }

    private static final class Parsed {
        final List<AutoQueue.Track> tracks = new ArrayList<>();
        final Map<String, JSONObject> raw = new LinkedHashMap<>();
        String title = "", artist = "";
    }

    private static void addTracks(Parsed p, JSONArray ts) throws org.json.JSONException {
        for (int i = 0; ts != null && i < ts.length(); i++) {
            JSONObject t = ts.getJSONObject(i);
            String key = t.optString("key", "");
            if (key.isEmpty() || p.raw.containsKey(key)) continue;
            p.raw.put(key, t);
            p.tracks.add(new AutoQueue.Track(key, t.optString("title", ""), t.optString("artist", ""), t.optDouble("duration", 0), t.optBoolean("remotePlayable", false)));
        }
    }

    private static Parsed parse(String json) {
        if (json == null) return null;
        try {
            JSONObject a = new JSONObject(json);
            Parsed p = new Parsed();
            p.title = a.optString("title", "");
            p.artist = a.optString("artist", "");
            JSONArray discs = a.optJSONArray("discs");
            for (int i = 0; discs != null && i < discs.length(); i++) addTracks(p, discs.getJSONObject(i).optJSONArray("tracks"));
            addTracks(p, a.optJSONArray("tracks"));
            return p;
        } catch (Exception e) {
            Diag.record("auto album: " + e);
            return null;
        }
    }

    /** Tracks of an album page, playable ones, as the album's own list for the browse tree. */
    static List<AutoTree.Row> trackRows(Context c, String album) {
        List<AutoTree.Row> out = new ArrayList<>();
        Parsed p = parse(albumPage(c, album));
        if (p == null) return out;
        List<AutoQueue.Track> pl = AutoQueue.playable(p.tracks);
        for (int i = 0; i < pl.size(); i++) {
            AutoQueue.Track t = pl.get(i);
            out.add(AutoTree.trackRow(album, t.key, t.title.isEmpty() ? String.format(Locale.ROOT, c.getString(R.string.media_track), "" + (i + 1)) : t.title, t.artist.isEmpty() ? p.artist : t.artist, i + 1));
        }
        return out;
    }

    /** The album page: the downloaded copy when the whole album is on the phone (no server needed), else the server's, else the downloaded one. */
    private static String albumPage(Context c, String album) {
        String own = OfflineStore.albumJsonOffline(c, album);
        Parsed ownP = parse(own);
        if (ownP != null) {
            int total = ownP.tracks.size(), held = 0;
            for (AutoQueue.Track t : ownP.tracks) if (OfflineStore.find(c, album, t.key) != null) held++;
            if (AutoQueue.useOwnFilesOnly(held, total)) return own;
        }
        String server = get(c, "/api/album/" + album);
        return server != null && parse(server) != null ? server : own;
    }

    /** {"items":[...],"index":n} to play an album from the track with this key (or its first). Null when nothing of it can be played. */
    static String albumQueue(Context c, String album, String startKey) {
        String page = albumPage(c, album);
        Parsed p = parse(page);
        if (p == null) return null;
        List<AutoQueue.Track> pl = AutoQueue.playable(p.tracks);
        if (pl.isEmpty()) return null;
        // the page of the phone's own copy marks only the held tracks playable; the server's marks all of them: either way, as the page does
        try {
            JSONArray items = new JSONArray();
            int n = 0;
            for (AutoQueue.Track t : pl) {
                n++;
                JSONObject src = p.raw.get(t.key);
                JSONObject o = new JSONObject().put("album", album).put("key", t.key)
                        .put("title", t.title.isEmpty() ? String.format(Locale.ROOT, c.getString(R.string.media_track), "" + n) : t.title)
                        .put("artist", t.artist.isEmpty() ? p.artist : t.artist).put("albumTitle", p.title)
                        .put("cover", "/api/cover/" + album + "?s=600").put("duration", t.seconds).put("mode", src.optString("remoteMode", "orig"));
                JSONObject s = src.optJSONObject("source");
                if (s != null) o.put("source", s);
                items.put(o);
            }
            return new JSONObject().put("items", items).put("index", AutoQueue.startIndex(pl, startKey)).toString();
        } catch (Exception e) {
            Diag.record("auto queue: " + e);
            return null;
        }
    }

    /** The downloaded tracks shuffled (the radio's offline picks), as a queue; null with nothing downloaded. */
    static String shuffleQueue(Context c) {
        List<LocalPlayer.Item> picks = RadioFeed.offline(c, "", 50, new ArrayList<String>());
        if (picks.isEmpty()) return null;
        try {
            JSONArray items = new JSONArray();
            for (LocalPlayer.Item it : picks) items.put(it.json());
            return new JSONObject().put("items", items).put("index", 0).toString();
        } catch (Exception e) {
            return null;
        }
    }
}
