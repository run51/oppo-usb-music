package fr.cinema.oppo.usbmusic;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The rules of the offline store, with no Android classes (checked by android/test): what fits in the storage limit, the
 * budget smart downloads get, and which smart albums go and which come. Manual downloads are never evicted by anything here.
 */
final class OfflinePolicy {
    private OfflinePolicy() {}

    static final String MANUAL = "manual", SMART = "smart";
    static final long PROTECT_MS = 7L * 86400_000L;         // an album played within a week is never evicted

    static class Track {
        String album, key, level, origin = MANUAL, sha = "";
        long bytes, addedAt;
        Track(String album, String key, String level, String origin, long bytes, long addedAt) {
            this.album = album; this.key = key; this.level = level; this.origin = origin; this.bytes = bytes; this.addedAt = addedAt;
        }
        boolean smart() { return SMART.equals(origin); }
    }

    /** One album of the server's smart list: what it costs at the download level. */
    static final class Wanted {
        final String album;
        final long bytes;
        Wanted(String album, long bytes) { this.album = album; this.bytes = bytes; }
    }

    static long total(List<Track> t) { long n = 0; for (Track x : t) n += x.bytes; return n; }

    static long totalOf(List<Track> t, boolean smart) { long n = 0; for (Track x : t) if (x.smart() == smart) n += x.bytes; return n; }

    /** Does `add` more bytes fit under the limit (a limit of 0 or less: nothing fits)? */
    static boolean fits(long limit, long used, long add) { return limit > 0 && used >= 0 && add >= 0 && used + add <= limit; }

    /** The storage limit's default: 8 GB, or a quarter of the free space when that is less. */
    static long defaultLimit(long freeBytes) { return Math.max(256L << 20, Math.min(8L << 30, freeBytes / 4)); }

    /** What smart downloads may use: the limit minus the manual downloads, or the user's own smart limit when it is lower. */
    static long smartBudget(long limit, long manualBytes, long smartLimit) {
        long b = Math.max(0, limit - manualBytes);
        return smartLimit > 0 ? Math.min(b, smartLimit) : b;
    }

    static final class Plan {
        final List<String> evict = new ArrayList<>();        // albums whose smart tracks go
        final List<String> download = new ArrayList<>();     // albums to fetch, in order
        long downloadBytes, keptSmartBytes;
    }

    /**
     * What a smart run does. `wanted`: the server's list in order. `tracks`: everything held. `lastPlayed`: album -> time (ms).
     * 1. smart albums that left the list go, oldest first, unless played within PROTECT_MS;
     * 2. when the smart albums left still exceed the budget (manual downloads grew), the oldest go too, still not the protected;
     * 3. the list's albums not held at all are fetched in order while they fit in the budget and in `freeBytes` (minus `reserve`).
     */
    static Plan plan(List<Wanted> wanted, List<Track> tracks, Map<String, Long> lastPlayed, long now, long budget, long freeBytes, long reserve) {
        Plan p = new Plan();
        Map<String, long[]> smart = new LinkedHashMap<>();       // album -> {bytes, oldest addedAt}
        Map<String, Boolean> held = new HashMap<>();
        for (Track t : tracks) {
            held.put(t.album, true);
            if (!t.smart()) continue;
            long[] e = smart.get(t.album);
            if (e == null) smart.put(t.album, e = new long[] { 0, Long.MAX_VALUE });
            e[0] += t.bytes;
            e[1] = Math.min(e[1], t.addedAt);
        }
        Set<String> want = new java.util.HashSet<>();
        for (Wanted w : wanted) want.add(w.album);
        List<String> order = new ArrayList<>(smart.keySet());
        final Map<String, long[]> sm = smart;
        Collections.sort(order, new Comparator<String>() { public int compare(String a, String b) { return Long.compare(sm.get(a)[1], sm.get(b)[1]); } });
        long kept = 0;
        for (long[] e : smart.values()) kept += e[0];
        for (String a : order) {
            if (want.contains(a) || protectedAlbum(lastPlayed, a, now)) continue;
            p.evict.add(a);
            kept -= smart.get(a)[0];
        }
        for (String a : order) {
            if (kept <= budget) break;
            if (p.evict.contains(a) || protectedAlbum(lastPlayed, a, now)) continue;
            p.evict.add(a);
            kept -= smart.get(a)[0];
        }
        p.keptSmartBytes = kept;
        long room = Math.max(0, budget - kept), space = Math.max(0, freeBytes - reserve);
        for (Wanted w : wanted) {
            if (held.containsKey(w.album) && !p.evict.contains(w.album)) continue;      // already here (manual or smart)
            if (p.download.contains(w.album) || w.bytes <= 0) continue;
            if (w.bytes > room || w.bytes > space) continue;
            p.download.add(w.album);
            p.downloadBytes += w.bytes;
            room -= w.bytes;
            space -= w.bytes;
        }
        return p;
    }

    /**
     * A manual download of `need` bytes that does not fit under `limit`: the smart albums to evict first, oldest first (the
     * order of plan()), never one played within PROTECT_MS and never `except` (the album being downloaded). Empty when it
     * already fits, or when evicting everything allowed would still not make it fit (nothing is lost for nothing).
     */
    static List<String> evictFor(List<Track> tracks, Map<String, Long> lastPlayed, long now, long limit, long need, String except) {
        List<String> out = new ArrayList<>();
        long used = total(tracks);
        if (fits(limit, used, need)) return out;
        Map<String, long[]> smart = new LinkedHashMap<>();       // album -> {bytes, oldest addedAt}
        for (Track t : tracks) {
            if (!t.smart()) continue;
            long[] e = smart.get(t.album);
            if (e == null) smart.put(t.album, e = new long[] { 0, Long.MAX_VALUE });
            e[0] += t.bytes;
            e[1] = Math.min(e[1], t.addedAt);
        }
        List<String> order = new ArrayList<>(smart.keySet());
        final Map<String, long[]> sm = smart;
        Collections.sort(order, new Comparator<String>() { public int compare(String a, String b) { return Long.compare(sm.get(a)[1], sm.get(b)[1]); } });
        for (String a : order) {
            if (a.equals(except) || protectedAlbum(lastPlayed, a, now)) continue;
            out.add(a);
            used -= smart.get(a)[0];
            if (fits(limit, used, need)) return out;
        }
        out.clear();
        return out;
    }

    static boolean protectedAlbum(Map<String, Long> lastPlayed, String album, long now) {
        Long t = lastPlayed == null ? null : lastPlayed.get(album);
        return t != null && now - t < PROTECT_MS;
    }

    /** The tracks that an eviction of these albums removes: their smart tracks only. */
    static List<Track> evicted(List<Track> tracks, List<String> albums) {
        List<Track> out = new ArrayList<>();
        for (Track t : tracks) if (t.smart() && albums.contains(t.album)) out.add(t);
        return out;
    }

    /** "Keep": the smart tracks of an album become manual downloads (nothing is fetched again). Returns how many changed. */
    static int keep(List<Track> tracks, String album) {
        int n = 0;
        for (Track t : tracks) if (t.smart() && t.album.equals(album)) { t.origin = MANUAL; n++; }
        return n;
    }

    /** Is a manual request for this track already satisfied (held at all, any origin)? A smart copy becomes manual instead of being fetched again. */
    static Track find(List<Track> tracks, String album, String key) {
        for (Track t : tracks) if (t.album.equals(album) && t.key.equals(key)) return t;
        return null;
    }
}
