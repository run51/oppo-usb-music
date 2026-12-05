package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.os.Environment;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * The offline index: which tracks of which albums are on the phone, as one JSON file (the platform's org.json, no database
 * library), next to the audio files in the app's own storage (getExternalFilesDir(Music), else the internal files folder:
 * private to the app, removed with it). Per album it also keeps the page's own album JSON and cover, so that the page can show
 * a downloaded album with no server. Works with no server and no pairing. All methods are synchronized on the class.
 */
final class OfflineStore {
    private OfflineStore() {}

    /** A held track: the policy's fields plus what playback and the screens need. */
    static final class Entry extends OfflinePolicy.Track {
        String file = "", source = "", delivered = "", title = "";
        double duration;
        Entry(String album, String key, String level, String origin, long bytes, long addedAt) { super(album, key, level, origin, bytes, addedAt); }
    }

    private static List<Entry> tracks;
    private static final Map<String, Long> played = new HashMap<>();
    private static File root;

    static synchronized File root(Context c) {
        if (root == null) {
            File base = null;
            try { base = c.getApplicationContext().getExternalFilesDir(Environment.DIRECTORY_MUSIC); } catch (RuntimeException ignored) { /* none */ }
            if (base == null) base = c.getApplicationContext().getFilesDir();
            root = new File(base, "offline");
            root.mkdirs();
        }
        return root;
    }

    static File files(Context c) { File d = new File(root(c), "files"); d.mkdirs(); return d; }

    private static File albums(Context c) { File d = new File(root(c), "albums"); d.mkdirs(); return d; }

    /** For a test or a changed storage: forgets what was read. */
    static synchronized void reset() { tracks = null; played.clear(); root = null; }

    private static void load(Context c) {
        if (tracks != null) return;
        tracks = new ArrayList<>();
        try {
            File f = new File(root(c), "index.json");
            if (!f.isFile()) return;
            JSONObject o = new JSONObject(new String(read(f), StandardCharsets.UTF_8));
            JSONArray a = o.optJSONArray("tracks");
            for (int i = 0; a != null && i < a.length(); i++) {
                JSONObject t = a.getJSONObject(i);
                Entry e = new Entry(t.getString("album"), t.getString("key"), t.optString("level", "cd"), t.optString("origin", OfflinePolicy.MANUAL),
                        t.optLong("bytes"), t.optLong("addedAt"));
                e.file = t.optString("file"); e.sha = t.optString("sha"); e.source = t.optString("source"); e.delivered = t.optString("delivered");
                e.title = t.optString("title"); e.duration = t.optDouble("duration", 0);
                if (!e.file.isEmpty() && new File(files(c), e.file).isFile()) tracks.add(e);       // a file that is gone is forgotten
            }
            JSONObject p = o.optJSONObject("played");
            if (p != null) for (java.util.Iterator<String> it = p.keys(); it.hasNext();) { String k = it.next(); played.put(k, p.optLong(k)); }
        } catch (Exception e) {
            Diag.record("offline index: " + e);
        }
    }

    private static void save(Context c) {
        try {
            JSONArray a = new JSONArray();
            for (Entry e : tracks) {
                a.put(new JSONObject().put("album", e.album).put("key", e.key).put("level", e.level).put("origin", e.origin).put("bytes", e.bytes)
                        .put("addedAt", e.addedAt).put("file", e.file).put("sha", e.sha).put("source", e.source).put("delivered", e.delivered)
                        .put("title", e.title).put("duration", e.duration));
            }
            JSONObject p = new JSONObject();
            for (Map.Entry<String, Long> x : played.entrySet()) p.put(x.getKey(), x.getValue());
            File tmp = new File(root(c), "index.json.tmp"), f = new File(root(c), "index.json");
            try (FileOutputStream o = new FileOutputStream(tmp)) { o.write(new JSONObject().put("tracks", a).put("played", p).toString().getBytes(StandardCharsets.UTF_8)); }
            if (!tmp.renameTo(f)) { f.delete(); tmp.renameTo(f); }
        } catch (Exception e) {
            Diag.record("offline index save: " + e);
        }
    }

    static synchronized List<Entry> all(Context c) { load(c); return new ArrayList<>(tracks); }

    static synchronized Entry find(Context c, String album, String key) {
        load(c);
        for (Entry e : tracks) if (e.album.equals(album) && e.key.equals(key)) return e;
        return null;
    }

    /** The audio file of a downloaded track (any level: playback settings do not apply), or null. */
    static synchronized File file(Context c, String album, String key) {
        Entry e = find(c, album, key);
        if (e == null) return null;
        File f = new File(files(c), e.file);
        return f.isFile() ? f : null;
    }

    static synchronized void put(Context c, Entry e) {
        load(c);
        for (int i = 0; i < tracks.size(); i++) if (tracks.get(i).album.equals(e.album) && tracks.get(i).key.equals(e.key)) { tracks.remove(i); break; }
        tracks.add(e);
        save(c);
    }

    static synchronized long used(Context c) { load(c); return OfflinePolicy.total(new ArrayList<OfflinePolicy.Track>(tracks)); }

    static synchronized long usedBy(Context c, boolean smart) { load(c); return OfflinePolicy.totalOf(new ArrayList<OfflinePolicy.Track>(tracks), smart); }

    static synchronized boolean hasAlbum(Context c, String album) {
        load(c);
        for (Entry e : tracks) if (e.album.equals(album)) return true;
        return false;
    }

    static synchronized void markPlayed(Context c, String album) {
        load(c);
        if (!hasAlbum(c, album)) return;
        played.put(album, System.currentTimeMillis());
        save(c);
    }

    static synchronized Map<String, Long> lastPlayed(Context c) { load(c); return new HashMap<>(played); }

    /** The smart tracks of these albums (smartOnly), or every track of them, are removed with their files; an album with nothing left loses its page and cover too. Returns bytes freed. */
    static synchronized long remove(Context c, List<String> albumIds, boolean smartOnly) {
        load(c);
        long freed = 0;
        for (java.util.Iterator<Entry> it = tracks.iterator(); it.hasNext();) {
            Entry e = it.next();
            if (!albumIds.contains(e.album) || (smartOnly && !e.smart())) continue;
            if (new File(files(c), e.file).delete() || !new File(files(c), e.file).exists()) { freed += e.bytes; it.remove(); }
        }
        if (!smartOnly) for (String id : albumIds) cleanPartials(c, id);
        for (String id : albumIds) if (!hasAlbum(c, id)) { new File(albums(c), id + ".json").delete(); new File(albums(c), id + ".cover").delete(); played.remove(id); }
        save(c);
        return freed;
    }

    /** The leftovers of unfinished downloads of an album (".part", ".part.v"): their names start with the album's id and "_". */
    static synchronized void cleanPartials(Context c, String album) {
        File[] fs = files(c).listFiles();
        if (fs == null) return;
        for (File f : fs) {
            String n = f.getName();
            if (n.startsWith(album + "_") && (n.endsWith(".part") || n.endsWith(".part.v"))) f.delete();
        }
    }

    /** One track and its file; the album's page and cover go with its last track. */
    static synchronized void removeTrack(Context c, String album, String key) {
        load(c);
        for (java.util.Iterator<Entry> it = tracks.iterator(); it.hasNext();) {
            Entry e = it.next();
            if (e.album.equals(album) && e.key.equals(key)) { new File(files(c), e.file).delete(); it.remove(); break; }
        }
        File[] fs = files(c).listFiles();                    // and the unfinished copy of this track, if any
        String stem = album + "_" + key.replace(':', '_') + "_";
        if (fs != null) for (File f : fs) if (f.getName().startsWith(stem) && (f.getName().endsWith(".part") || f.getName().endsWith(".part.v"))) f.delete();
        if (!hasAlbum(c, album)) { new File(albums(c), album + ".json").delete(); new File(albums(c), album + ".cover").delete(); played.remove(album); }
        save(c);
    }

    static synchronized long removeAll(Context c) {
        load(c);
        List<String> ids = new ArrayList<>();
        for (Entry e : tracks) if (!ids.contains(e.album)) ids.add(e.album);
        return remove(c, ids, false);
    }

    static synchronized long removeSmart(Context c) {
        load(c);
        List<String> ids = new ArrayList<>();
        for (Entry e : tracks) if (e.smart() && !ids.contains(e.album)) ids.add(e.album);
        return remove(c, ids, true);
    }

    static synchronized int keep(Context c, String album) {
        load(c);
        int n = OfflinePolicy.keep(new ArrayList<OfflinePolicy.Track>(tracks), album);
        if (n > 0) save(c);
        return n;
    }

    // ---- the pages kept for the offline page

    static synchronized void saveAlbum(Context c, String id, String json, byte[] cover) {
        try {
            if (json != null) write(new File(albums(c), id + ".json"), json.getBytes(StandardCharsets.UTF_8));
            if (cover != null && cover.length > 0) write(new File(albums(c), id + ".cover"), cover);
        } catch (IOException e) {
            Diag.record("offline album " + id + ": " + e);
        }
    }

    private static void write(File f, byte[] b) throws IOException {
        File tmp = new File(f.getPath() + ".tmp");
        try (FileOutputStream o = new FileOutputStream(tmp)) { o.write(b); }
        if (!tmp.renameTo(f)) { f.delete(); tmp.renameTo(f); }
    }

    private static byte[] read(File f) {
        if (!f.isFile()) return null;
        try (java.io.FileInputStream in = new java.io.FileInputStream(f)) {
            byte[] b = new byte[(int) f.length()];
            int n = 0, r;
            while (n < b.length && (r = in.read(b, n, b.length - n)) > 0) n += r;
            return b;
        } catch (IOException e) { return null; }
    }

    static synchronized String albumJson(Context c, String id) {
        byte[] b = read(new File(albums(c), id + ".json"));
        return b == null ? null : new String(b, StandardCharsets.UTF_8);
    }

    /** The album page as the offline page shows it: only the downloaded tracks can be played. */
    static synchronized String albumJsonOffline(Context c, String id) {
        String js = albumJson(c, id);
        if (js == null) return null;
        try {
            load(c);
            JSONObject a = new JSONObject(js);
            JSONArray discs = a.optJSONArray("discs");
            for (int i = 0; discs != null && i < discs.length(); i++) mark(c, id, discs.getJSONObject(i).optJSONArray("tracks"));
            mark(c, id, a.optJSONArray("tracks"));
            return a.toString();
        } catch (Exception e) {
            return js;
        }
    }

    private static void mark(Context c, String id, JSONArray ts) throws org.json.JSONException {
        for (int i = 0; ts != null && i < ts.length(); i++) {
            JSONObject t = ts.getJSONObject(i);
            boolean has = find(c, id, t.optString("key")) != null;
            t.put("remotePlayable", has && t.optBoolean("remotePlayable", true)).put("offline", has);
        }
    }

    /** The queue to play an album from the phone's own files: {"items":[...],"index":0} in the page's order, held tracks only; null when none. */
    static synchronized String queueJson(Context c, String id) {
        String js = albumJson(c, id);
        if (js == null) return null;
        try {
            load(c);
            JSONObject a = new JSONObject(js);
            JSONArray items = new JSONArray();
            JSONArray discs = a.optJSONArray("discs");
            for (int i = 0; discs != null && i < discs.length(); i++) addItems(c, id, a, discs.getJSONObject(i).optJSONArray("tracks"), items);
            addItems(c, id, a, a.optJSONArray("tracks"), items);
            return items.length() == 0 ? null : new JSONObject().put("items", items).put("index", 0).toString();
        } catch (Exception e) {
            return null;
        }
    }

    private static void addItems(Context c, String id, JSONObject a, JSONArray ts, JSONArray out) throws org.json.JSONException {
        for (int i = 0; ts != null && i < ts.length(); i++) {
            JSONObject t = ts.getJSONObject(i);
            Entry e = find(c, id, t.optString("key"));
            if (e == null) continue;
            JSONObject o = new JSONObject().put("album", id).put("key", e.key).put("title", t.optString("title", e.title)).put("artist", a.optString("artist"))
                    .put("albumTitle", a.optString("title")).put("cover", "/api/cover/" + id + "?s=600").put("duration", t.optDouble("duration", e.duration)).put("mode", "orig");
            JSONObject s = t.optJSONObject("source");
            if (s != null) o.put("source", s);
            out.put(o);
        }
    }

    static synchronized byte[] cover(Context c, String id) { return read(new File(albums(c), id + ".cover")); }

    /** The albums held, in order of first download: id -> {origin: manual|smart|mixed, n, bytes}. */
    static synchronized JSONObject summary(Context c) {
        load(c);
        JSONObject out = new JSONObject();
        try {
            for (Entry e : tracks) {
                JSONObject a = out.optJSONObject(e.album);
                if (a == null) { a = new JSONObject().put("origin", e.origin).put("n", 0).put("bytes", 0L); out.put(e.album, a); }
                if (!a.optString("origin").equals(e.origin)) a.put("origin", "mixed");
                a.put("n", a.optInt("n") + 1).put("bytes", a.optLong("bytes") + e.bytes);
            }
        } catch (org.json.JSONException ignored) { /* kept as far as it went */ }
        return out;
    }

    /** What the page needs to badge albums and tracks, in one call: {"albums": {id: {origin, n, bytes}}, "keys": {id: ["f:1", "d0:2"]}}. */
    static synchronized JSONObject downloadedMap(Context c) {
        load(c);
        JSONObject out = new JSONObject();
        try {
            JSONObject keys = new JSONObject();
            for (Entry e : tracks) {
                JSONArray k = keys.optJSONArray(e.album);
                if (k == null) { k = new JSONArray(); keys.put(e.album, k); }
                k.put(e.key);
            }
            out.put("albums", summary(c)).put("keys", keys);
        } catch (org.json.JSONException ignored) { /* as far as it went */ }
        return out;
    }

    /** The downloaded albums as library entries (the fields the page's tiles use), in order of first download: the page shows
     *  these when its library does not know an album it holds (renamed or removed on the server, library not loaded). */
    static synchronized String albumsInfo(Context c) {
        load(c);
        JSONArray out = new JSONArray();
        try {
            List<String> seen = new ArrayList<>();
            for (Entry e : tracks) {
                if (seen.contains(e.album)) continue;
                seen.add(e.album);
                String js = albumJson(c, e.album);
                if (js == null) continue;
                JSONObject a = new JSONObject(js), s = new JSONObject();
                for (String k : new String[] { "id", "artist", "artistId", "title", "year", "tags", "format", "channels", "layouts", "added", "genre", "hires", "dr", "composers", "cover", "n" })
                    if (a.has(k)) s.put(k, a.get(k));
                s.put("inFolder", true).put("count", a.optInt("n"));
                out.put(s);
            }
        } catch (Exception ignored) { /* as far as it went */ }
        return out.toString();
    }

    /** The library the page shows when the server cannot be reached and no copy of it exists: the downloaded albums only. */
    static synchronized String syntheticLibrary(Context c) {
        load(c);
        try {
            JSONArray albumsOut = new JSONArray();
            Map<String, JSONObject> artists = new java.util.LinkedHashMap<>();
            List<String> seen = new ArrayList<>();
            for (Entry e : tracks) {
                if (seen.contains(e.album)) continue;
                seen.add(e.album);
                String js = albumJson(c, e.album);
                if (js == null) continue;
                JSONObject a = new JSONObject(js);
                JSONObject s = new JSONObject();
                for (String k : new String[] { "id", "artist", "artistId", "title", "year", "tags", "format", "channels", "layouts", "added", "genre", "hires", "dr", "composers", "cover", "n" })
                    if (a.has(k)) s.put(k, a.get(k));
                s.put("inFolder", true).put("count", a.optInt("n"));
                albumsOut.put(s);
                String aid = a.optString("artistId", "");
                if (!aid.isEmpty()) {
                    JSONObject ar = artists.get(aid);
                    if (ar == null) { ar = new JSONObject().put("id", aid).put("name", a.optString("artist")).put("cover", JSONObject.NULL).put("albums", new JSONArray()).put("photo", false); artists.put(aid, ar); }
                    ar.getJSONArray("albums").put(e.album);
                }
            }
            return new JSONObject().put("artists", new JSONArray(new ArrayList<>(artists.values()))).put("composers", new JSONArray()).put("albums", albumsOut)
                    .put("scannedAt", 0).put("scanning", false).put("error", JSONObject.NULL).put("audioFiles", 0).put("configured", false)
                    .put("queueStreams", true).put("denon", false).put("pi", false).put("remote", true).put("offline", true).toString();
        } catch (Exception e) {
            return "{\"albums\":[],\"artists\":[],\"composers\":[],\"remote\":true,\"offline\":true}";
        }
    }
}
