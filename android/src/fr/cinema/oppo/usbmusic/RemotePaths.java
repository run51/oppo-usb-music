package fr.cinema.oppo.usbmusic;

import java.util.Locale;
import java.util.regex.Pattern;

/**
 * The remote port's paths, as the server (RemoteHandler) knows them, and the offset arithmetic of a converted stream.
 * No Android classes: checked by android/test/LogicTest.java on a plain JVM.
 */
final class RemotePaths {
    private RemotePaths() {}

    static final Pattern ID = Pattern.compile("^[0-9a-f]{12}$");
    static final Pattern KEY = Pattern.compile("^(?:f|d\\d{1,2}):\\d{1,3}$");
    private static final Pattern PAGE_GET = Pattern.compile("^(?:/|/index\\.html|/manifest\\.webmanifest|/icon\\.png|/fonts/[A-Za-z0-9_.-]+\\.woff2"
            + "|/api/(?:library|tracks|favorites|later|smart|history|folders|playlists|lyrics)|/api/album/[0-9a-f]{12}(?:/info)?"
            + "|/api/artist/[0-9a-f]{12}(?:/image|/appears-on)?|/api/cover/[0-9a-f]{12}"
            + "|/r/v1/size/[0-9a-f]{12}|/r/v1/radio/stations|/r/v1/radio/logo/[A-Za-z0-9_-]{1,64})$");
    private static final Pattern LONG_LIVED = Pattern.compile("^(?:/icon\\.png|/fonts/.+|/api/cover/[0-9a-f]{12}|/api/artist/[0-9a-f]{12}/image|/r/v1/radio/logo/.+)$");
    private static final Pattern ART = Pattern.compile("^/api/cover/[0-9a-f]{12}\\?s=\\d{3,4}$");

    static boolean validId(String s) { return s != null && ID.matcher(s).matches(); }

    static boolean validKey(String s) { return s != null && KEY.matcher(s).matches(); }

    /** The paths a page may ask for through the WebView proxy (GET only): the server's own list, nothing else. */
    static boolean allowedGet(String path) { return path != null && PAGE_GET.matcher(path).matches(); }

    /** Pictures and fonts: served from the cache for an hour without asking the server again. */
    static boolean longLived(String path) { return path != null && LONG_LIVED.matcher(path).matches(); }

    /** A cover path the notification may fetch (what the page sends: /api/cover/<id>?s=600). */
    static boolean artPath(String pathQuery) { return pathQuery != null && (ART.matcher(pathQuery).matches() || RadioQueue.stationLogo(pathQuery)); }

    /** "/r/v1/stream/<album>/<key>?q=orig[&t=12.500]": the key keeps its colon (the server takes it literally or as %3A). */
    static String stream(String album, String key, long startMs) { return stream(album, key, startMs, "orig"); }

    /** The same at a playback level (orig, hires96, cd, balanced, bandwidth). */
    static String stream(String album, String key, long startMs, String level) {
        if (!validId(album) || !validKey(key) || !PlaybackLevels.valid(level)) throw new IllegalArgumentException("bad_item");
        return "/r/v1/stream/" + album + "/" + key + "?q=" + level + (startMs > 0 ? "&t=" + startParam(startMs) : "");
    }

    /** The body of POST /r/v1/prepare for the items at a level (the server takes four at most). */
    static String prepareBody(String[] albums, String[] keys, String level) {
        StringBuilder b = new StringBuilder("{\"items\":[");
        int n = 0;
        for (int i = 0; i < albums.length && i < keys.length && n < 4; i++) {
            if (!validId(albums[i]) || !validKey(keys[i]) || !PlaybackLevels.valid(level)) continue;
            if (n++ > 0) b.append(',');
            b.append("{\"album\":\"").append(albums[i]).append("\",\"key\":\"").append(keys[i]).append("\",\"q\":\"").append(level).append("\"}");
        }
        return b.append("]}").toString();
    }

    /** The body of POST /r/v1/favorite. */
    static String favoriteBody(String album, boolean on) { return queueBody("album", album, on); }

    /** The body of a queued choice: {"album"|"list": id, "on": bool} (the heart and Listen later name an album, "Show on the home page" a smart list). */
    static String queueBody(String key, String id, boolean on) {
        if (!validId(id) || !("album".equals(key) || "list".equals(key))) throw new IllegalArgumentException("bad_item");
        return "{\"" + key + "\":\"" + id + "\",\"on\":" + on + "}";
    }

    /** The smart lists kept downloaded on this phone, "id,id" with `id` added or taken off (no duplicates, valid ids only, at most `max`, the newest kept). */
    static String keptListsSet(String csv, String id, boolean on, int max) {
        java.util.ArrayList<String> out = new java.util.ArrayList<>(keptLists(csv));
        out.remove(id);
        if (on && validId(id)) out.add(id);
        while (out.size() > Math.max(1, max)) out.remove(0);
        return String.join(",", out);
    }

    /** The valid list ids of a "id,id" string, in order, without duplicates. */
    static java.util.List<String> keptLists(String csv) {
        java.util.ArrayList<String> out = new java.util.ArrayList<>();
        if (csv != null) for (String e : csv.split(",")) if (validId(e) && !out.contains(e)) out.add(e);
        return out;
    }

    /** GET /r/v1/smart: the albums the phone should keep. `sources` as the server takes them ("favorite,recent,later,discovery,lists"), `lists` the kept smart lists. */
    static String smartPath(long budget, String level, String sources, String lists, String skip) {
        StringBuilder src = new StringBuilder(sources == null ? "" : sources);
        java.util.List<String> kept = keptLists(lists);
        if (!kept.isEmpty() && !java.util.Arrays.asList(src.toString().split(",")).contains("lists")) src.append(src.length() > 0 ? "," : "").append("lists");
        return "/r/v1/smart?budget=" + budget + "&q=" + level + (src.length() > 0 ? "&sources=" + src : "") + (kept.isEmpty() ? "" : "&lists=" + String.join(",", kept))
                + (skip == null || skip.isEmpty() ? "" : "&skip=" + skip);
    }

    /**
     * The favourites waiting to be sent, as "album:1,album:0" (1 = add, 0 = remove), oldest first. A new choice for an album
     * replaces the one waiting for it (only the last state matters, the server call is idempotent); at most `max` are kept.
     */
    static String favoriteQueueAdd(String queue, String album, boolean on, int max) {
        if (!validId(album)) return queue == null ? "" : queue;
        java.util.ArrayList<String> out = new java.util.ArrayList<>();
        for (String e : favoriteQueue(queue)) if (!e.startsWith(album + ":")) out.add(e);
        out.add(album + ":" + (on ? "1" : "0"));
        while (out.size() > Math.max(1, max)) out.remove(0);
        return String.join(",", out);
    }

    /** The valid entries of a favourites queue, in order. */
    static java.util.List<String> favoriteQueue(String queue) {
        java.util.ArrayList<String> out = new java.util.ArrayList<>();
        if (queue != null) for (String e : queue.split(",")) if (e.matches("^[0-9a-f]{12}:[01]$")) out.add(e);
        return out;
    }

    /** The queue without its first entry. */
    static String favoriteQueueDrop(String queue) {
        java.util.List<String> q = favoriteQueue(queue);
        return q.isEmpty() ? "" : String.join(",", q.subList(1, q.size()));
    }

    /** What is waiting as JSON for the page ({"<album>":true|false}): the choices the server has not taken yet. */
    static String favoritePendingJson(String queue) {
        StringBuilder b = new StringBuilder("{");
        for (String e : favoriteQueue(queue)) {
            if (b.length() > 1) b.append(',');
            b.append('"').append(e, 0, 12).append("\":").append(e.endsWith("1"));
        }
        return b.append('}').toString();
    }

    /** Seconds with milliseconds, as the server wants them (^\d{1,6}(\.\d{1,3})?$), never above 999999. */
    static String startParam(long ms) {
        double s = Math.min(999999.0, Math.max(0, ms) / 1000.0);
        return String.format(Locale.ROOT, "%.3f", s);
    }

    /** A converted stream (progressive FLAC) cannot be seeked by the player: a seek is a new request. */
    static boolean restartOnSeek(String mode) { return !"orig".equals(mode); }

    /** The position to report: what the player says plus where this request started (0 for an original), within the track. */
    static long position(long offsetMs, long playerMs, long durationMs) {
        long p = Math.max(0, offsetMs) + Math.max(0, playerMs);
        return durationMs > 0 ? Math.min(p, durationMs) : p;
    }

    /** A seek target kept inside the track (a little before its end, so that the last request still has audio). */
    static long clampSeek(long targetMs, long durationMs) {
        long t = Math.max(0, targetMs);
        return durationMs > 1000 ? Math.min(t, durationMs - 500) : t;
    }
}
