package fr.cinema.oppo.usbmusic;

import java.util.List;
import java.util.regex.Pattern;

/**
 * The endless radio's queue arithmetic and the radio paths, away from home. No Android classes: checked by android/test/LogicTest.java.
 * The phone asks the server for more tracks (GET /r/v1/radio/next) when fewer than LOW remain after the one playing.
 */
final class RadioQueue {
    private RadioQueue() {}

    /** Tracks that must remain after the current one before more are asked for. */
    static final int LOW = 3;
    /** Tracks asked for at a time (the server takes 20 at most). */
    static final int BATCH = 10;
    /** The recent queue entries sent as "already played" (the server takes 200 at most; the request line is short). */
    static final int EXCLUDE = 60;
    /** No more is asked for beyond this many queue entries (about a day of listening). */
    static final int MAX_QUEUE = 480;

    private static final Pattern SEED = Pattern.compile("^(?:[0-9a-f]{12}(?::(?:f|d\\d{1,2}):\\d{1,3})?|artist:[0-9a-f]{12})$");
    private static final Pattern STATION_URL = Pattern.compile("^https?://[^\\s]{1,2000}$");
    private static final Pattern STATION_LOGO = Pattern.compile("^/r/v1/radio/logo/[A-Za-z0-9_-]{1,64}$");

    /** "album", "album:key" or "artist:id", as the server takes a seed. */
    static boolean validSeed(String s) { return s != null && SEED.matcher(s).matches(); }

    /** A station's stream address: http or https, nothing else (no file:, content:, intent:). */
    static boolean validStationUrl(String u) { return u != null && STATION_URL.matcher(u).matches(); }

    private static final Pattern STATION_ID = Pattern.compile("^[A-Za-z0-9_-]{1,64}$");
    /** Direct attempts that fail before the phone asks the server to relay a station. */
    static final int DIRECT_TRIES = 2;
    private static final java.util.Set<String> DIRECT_OK = new java.util.HashSet<>(java.util.Arrays.asList("mp3", "aac", "hls", "ogg"));

    /** The id a station has on the server (what GET /r/v1/radio/stream/<id> takes). */
    static boolean validStationId(String id) { return id != null && STATION_ID.matcher(id).matches(); }

    /**
     * Does a station go through the server's relay? The platform player plays MP3, AAC and HLS live (a live Ogg is not reliable: its extractor wants to seek); it does not play
     * FLAC, FLAC in Ogg, or an unknown lossless stream live. So: the relay from the start for what the directory says is FLAC (codec
     * "flac", or the server's relay hint), and for any station after `failures` direct attempts that failed; a direct start for the
     * rest. Without a station id (a station the server never listed) there is nothing to relay: direct. The relay itself is level
     * aware (MP3 at the Balanced and Bandwidth levels: a 1.5 Mbit/s FLAC is not what "Balanced" means on mobile data).
     */
    static boolean useRelay(String stationId, String codec, boolean relayHint, int failures) {
        if (!validStationId(stationId)) return false;
        if (failures >= DIRECT_TRIES) return true;
        String c = codec == null ? "" : codec.toLowerCase(java.util.Locale.ROOT);
        if (c.equals("flac")) return true;
        if (DIRECT_OK.contains(c)) return false;
        return relayHint;
    }

    /** The relay's path: "/r/v1/radio/stream/<id>?q=<level>". */
    static String relayPath(String stationId, String level) { return relayPath(stationId, level, LIVE_FLAC); }

    /** Live formats the phone asks a lossless level for, in order: the server's own first choice (FLAC), then "wav" (16/24-bit PCM), then "lossy" (MP3 320). */
    static final String LIVE_FLAC = "", LIVE_WAV = "wav", LIVE_LOSSY = "lossy";

    /** live: "" (FLAC at a lossless level, MP3 at Balanced / Bandwidth), "wav" or "lossy": "&live=wav" / "&live=lossy". */
    static String relayPath(String stationId, String level, String live) {
        if (!validStationId(stationId)) throw new IllegalArgumentException("bad_station");
        String l = LIVE_WAV.equals(live) || LIVE_LOSSY.equals(live) ? "&live=" + live : "";
        return "/r/v1/radio/stream/" + stationId + "?q=" + (PlaybackLevels.valid(level) ? level : "balanced") + l;
    }

    /** The relayed live format gave no sound after this long: the next attempt asks for the next format. */
    static final long FLAC_FALLBACK_MS = 8000;

    /** The format a station starts with at a level, from what this phone is known not to play (prefs liveFlac / liveWav = false). Balanced and
     * Bandwidth are MP3 whatever happens (nothing to fall back to); a lossless level starts at the first working one of FLAC, WAV, MP3 320. */
    static String liveStart(String level, boolean flacOk, boolean wavOk) {
        if (lossyLevel(level)) return LIVE_FLAC;
        return flacOk ? LIVE_FLAC : wavOk ? LIVE_WAV : LIVE_LOSSY;
    }

    /** The format after `live` when it gave no sound, null when there is none (MP3 is the last; a lossy level has only its MP3). */
    static String liveNext(String level, String live) {
        if (lossyLevel(level) || LIVE_LOSSY.equals(live)) return null;
        return LIVE_WAV.equals(live) ? LIVE_LOSSY : LIVE_WAV;
    }

    /** What the server delivers for (level, live): "mp3", "flac" or "wav". */
    static String liveFormat(String level, String live) {
        if (lossyLevel(level) || LIVE_LOSSY.equals(live)) return "mp3";
        return LIVE_WAV.equals(live) ? "wav" : "flac";
    }

    /** The formats given up on before `live` (remembered from earlier stations, or tried just now), for the signal path's note: "", "flac", "flac,wav". */
    static String liveFailed(String level, String live) {
        if (lossyLevel(level)) return "";
        return LIVE_WAV.equals(live) ? "flac" : LIVE_LOSSY.equals(live) ? "flac,wav" : "";
    }

    /** After FLAC_FALLBACK_MS with no sound on a relay that has a next format: switch to it. */
    static boolean liveFallbackDue(boolean relay, boolean hasNext, boolean sounded, long sinceMs, long nowMs) {
        return relay && hasNext && !sounded && nowMs - sinceMs >= FLAC_FALLBACK_MS;
    }

    /** What failed when a station would not play: "format" (the platform cannot decode it: unsupported or malformed) or "network". */
    static String errorKind(int what, int extra) {
        return extra == -1010 || extra == -1007 ? "format" : "network";
    }

    /** The "error" member of a small JSON body ("" when there is none or it is not JSON): no org.json, so that the JVM tests run it. */
    static String errorOf(String body) {
        if (body == null) return "";
        java.util.regex.Matcher m = Pattern.compile("\"error\"\\s*:\\s*\"([A-Za-z0-9_]{1,40})\"").matcher(body);
        return m.find() ? m.group(1) : "";
    }

    /** The "alt" member (a label such as "AAC 320"), "" when there is none: printable characters only, clipped. */
    static String altOf(String body) {
        if (body == null) return "";
        java.util.regex.Matcher m = Pattern.compile("\"alt\"\\s*:\\s*\"([^\"\\\\\\x00-\\x1f]{1,40})\"").matcher(body);
        return m.find() ? m.group(1) : "";
    }

    static boolean lossyLevel(String level) { return "balanced".equals(level) || "bandwidth".equals(level); }

    /** Refusals of a station by the relay that are tried again: after the 1st, 15 s; after the 2nd, 30 s; after the 3rd, never (3 tries in all). */
    static final long[] REFUSED_WAIT_MS = { 15000, 30000 };

    /** The wait before the next try after `refusals` refusals so far (1-based), or -1 to stop and say so. */
    static long refusedWait(int refusals) {
        return refusals >= 1 && refusals <= REFUSED_WAIT_MS.length ? REFUSED_WAIT_MS[refusals - 1] : -1;
    }

    /** "Buffering" with no sound for this long is an error with a Retry, not a spinner for ever. */
    static final long BUFFER_TIMEOUT_MS = 20000;

    static boolean bufferingTimedOut(boolean buffering, long sinceMs, long nowMs) {
        return buffering && nowMs - sinceMs >= BUFFER_TIMEOUT_MS;
    }

    /** The error id the page words for a refusal of the relay (415: not a sound; 404: the server does not list it), else "". */
    static String relayError(int status) {
        return status == 415 ? "station_format" : status == 404 ? "station_unknown" : "";
    }

    /** A station logo path of the remote port (for the notification's picture). */
    static boolean stationLogo(String p) { return p != null && STATION_LOGO.matcher(p).matches(); }

    /** More tracks are due: the queue is running low after the current one, and is not at its limit. */
    static boolean needsMore(int index, int size) { return size > 0 && size - index - 1 < LOW && size < MAX_QUEUE; }

    /** The request for more: "/r/v1/radio/next?seed=..&n=..&exclude=a:f:1,b:f:2" (the last EXCLUDE ids of `recent`, oldest first). */
    static String nextPath(String seed, int n, List<String> recent) {
        if (!validSeed(seed)) throw new IllegalArgumentException("bad_seed");
        StringBuilder b = new StringBuilder("/r/v1/radio/next?seed=").append(seed).append("&n=").append(Math.max(1, Math.min(20, n)));
        int from = Math.max(0, recent.size() - EXCLUDE), added = 0;
        for (int i = from; i < recent.size(); i++) {
            String id = recent.get(i);
            if (id == null || !id.matches("^[0-9a-f]{12}:(?:f|d\\d{1,2}):\\d{1,3}$")) continue;
            b.append(added++ == 0 ? "&exclude=" : ",").append(id);
        }
        return b.toString();
    }

    /** The seed for the next request: the last library track of the queue (the radio drifts as the Pi's does), else the first seed. */
    static String nextSeed(String firstSeed, List<String> queueIds) {
        for (int i = queueIds.size() - 1; i >= 0; i--) if (validSeed(queueIds.get(i))) return queueIds.get(i);
        return firstSeed;
    }

    /** Seconds to wait before asking again after a failure or an empty answer (grows to a minute). */
    static long retryDelayMs(int failures) { return Math.min(60000L, 5000L << Math.min(Math.max(failures, 0), 4)); }
}
