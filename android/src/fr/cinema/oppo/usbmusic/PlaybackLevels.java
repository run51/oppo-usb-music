package fr.cinema.oppo.usbmusic;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Playback quality levels (Roon ARC's) and the Automatic mode, without any Android class (checked by LogicTest on a plain JVM).
 * Levels, best first: orig (Original), hires96 (optional, "more levels"), cd (CD quality, FLAC 16-bit), balanced (Opus 320 kbit/s),
 * bandwidth (Opus 96 kbit/s). The setting for the current network gives the ceiling; with Automatic on, the level steps down one
 * level when the measured throughput stays under 1.3 x the level's bitrate for 10 s (or the player ran dry), and back up after three
 * tracks with ample margin, never above the ceiling. A change applies from the next track.
 */
final class PlaybackLevels {
    private PlaybackLevels() {}

    /** Best first. The Automatic ladder walks this list, skipping what the server does not offer. */
    static final String[] ORDER = { "orig", "hires96", "cd", "balanced", "bandwidth" };
    static final String DEFAULT_WIFI = "orig", DEFAULT_MOBILE = "balanced";
    static final long LOW_MS = 10000;                // throughput under the margin for this long: step down
    static final double MARGIN = 1.3;                // throughput must stay above this times the bitrate
    static final double UP_MARGIN = 2.0;             // "ample": this times the bitrate of the level above
    static final int UP_TRACKS = 3;

    static boolean valid(String level) { return rank(level) >= 0; }

    static int rank(String level) { return Arrays.asList(ORDER).indexOf(level); }

    /** The ids in the order of ORDER, among those given (what a hello lists), or all when none were. */
    static List<String> available(List<String> offered) {
        List<String> out = new ArrayList<>();
        for (String l : ORDER) if (offered == null || offered.isEmpty() || offered.contains(l)) out.add(l);
        if (out.isEmpty()) out.add("orig");
        return out;
    }

    /** The level itself when offered, else the best one below it that is, else the best one the server has. */
    static String clamp(String level, List<String> offered) {
        List<String> av = available(offered);
        int r = Math.max(0, rank(level));
        for (int i = r; i < ORDER.length; i++) if (av.contains(ORDER[i])) return ORDER[i];
        return av.get(av.size() - 1);
    }

    /** The next level down (lower quality) that is offered, or the same one at the bottom. */
    static String lower(String level, List<String> offered) {
        List<String> av = available(offered);
        for (int i = Math.max(0, rank(level)) + 1; i < ORDER.length; i++) if (av.contains(ORDER[i])) return ORDER[i];
        return level;
    }

    /** The next level up that is offered, or the same one at the top. */
    static String higher(String level, List<String> offered) {
        List<String> av = available(offered);
        for (int i = Math.min(ORDER.length - 1, rank(level)) - 1; i >= 0; i--) if (av.contains(ORDER[i])) return ORDER[i];
        return level;
    }

    /** The setting that applies: a metered network (mobile data, a phone's hotspot as a Wi-Fi) takes the mobile one. */
    static String ceiling(boolean metered, String wifi, String mobile) {
        String l = metered ? mobile : wifi;
        return valid(l) ? l : metered ? DEFAULT_MOBILE : DEFAULT_WIFI;
    }

    /**
     * About how many bits a second a level takes. Opus: its bitrate. FLAC: the CD's 16 bit, 44.1 kHz, stereo at about 60 % (what
     * the server also assumes), hires96 at 24/96; Original: the track's own format when known (a FLAC of rate x bits x
     * channels at 60 %), else 2 Mbit/s.
     */
    static double bitrate(String level, int rate, int bits, int channels) { return bitrate(level, rate, bits, channels, ""); }

    /** Formats whose files are lossy: their own bitrate is a few hundred kbit/s at most, whatever rate x bits x channels says. */
    static boolean lossy(String format, int bits) {
        String f = format == null ? "" : format.toUpperCase(java.util.Locale.ROOT);
        return f.equals("MP3") || f.equals("AAC") || f.equals("OGG") || f.equals("OPUS") || f.equals("WMA") || f.equals("MPC")
                || (f.equals("M4A") && bits <= 0);                          // an M4A with a bit depth is ALAC
    }

    /** As above, knowing the track's format: an Original lossy file is read at its own rate, 320 kbit/s at the very most. */
    static double bitrate(String level, int rate, int bits, int channels, String format) {
        switch (level) {
            case "bandwidth": return 96000;
            case "balanced": return 320000;
            case "cd": return 44100.0 * 16 * 2 * 0.6;
            case "hires96": return 96000.0 * 24 * 2 * 0.6;
            default: {
                if (lossy(format, bits)) return 320000;
                if (rate > 400000) return 2500000;                           // DSD: the server makes 24-bit PCM at 88.2 kHz of it
                if (rate <= 0) return 2000000;                               // unknown
                int ch = channels > 0 ? Math.min(2, channels) : 2;
                int b = bits > 0 && bits <= 32 ? bits : 24;
                return rate * (double) b * ch * 0.6;
            }
        }
    }

    /**
     * Whether a throughput reading says something about the network. A converted stream that is still being made ("X-Cache: live")
     * from DST or DSD arrives as fast as the server's decoder produces it, which can be slower than the network: such a reading
     * would step Automatic down for nothing.
     */
    static boolean measurable(String cache, boolean dst, int sourceRate) {
        return !("live".equals(cache) && (dst || sourceRate > 400000));
    }

    /** What the player measures: bytes received over the time the network was actually being waited on, over a short window. */
    static final class Gauge {
        private final long windowMs;
        private final long[] at = new long[64], ms = new long[64], bytes = new long[64];
        private int n, head;

        Gauge(long windowMs) { this.windowMs = windowMs; }

        synchronized void record(long nowMs, long byteCount, long busyMs) {
            if (byteCount <= 0 || busyMs <= 0) return;
            int i = (head + n) % at.length;
            if (n == at.length) { head = (head + 1) % at.length; n--; }
            at[i] = nowMs; ms[i] = busyMs; bytes[i] = byteCount;
            n++;
        }

        /** Bits a second over the samples of the window, 0 when there are none. */
        synchronized double bps(long nowMs) {
            long b = 0, t = 0;
            for (int k = 0; k < n; k++) {
                int i = (head + k) % at.length;
                if (nowMs - at[i] <= windowMs) { b += bytes[i]; t += ms[i]; }
            }
            return t <= 0 ? 0 : b * 8000.0 / t;
        }
    }

    /** The Automatic mode's memory: how many levels below the ceiling, and what it has seen. */
    static final class Auto {
        private int steps;                 // levels below the ceiling in force
        private long lowSince = -1;
        private boolean wantDown;
        private int ample;
        private String reason = "";
        private double lastBps;

        /** The level for the next track. */
        synchronized String pick(String ceiling, boolean auto, List<String> offered) {
            String lv = clamp(ceiling, offered);
            if (!auto) return lv;
            for (int i = 0; i < steps; i++) lv = lower(lv, offered);
            return lv;
        }

        synchronized int steps() { return steps; }

        synchronized String reason() { return reason; }

        private boolean wasMetered;
        private boolean networkKnown;

        /** The network type the readings belong to: a change (Wi-Fi to mobile, back) starts the ladder afresh. */
        synchronized void network(boolean metered) {
            if (networkKnown && metered != wasMetered) reset();
            networkKnown = true;
            wasMetered = metered;
        }

        synchronized void reset() { steps = 0; lowSince = -1; wantDown = false; ample = 0; reason = ""; lastBps = 0; }

        /** One throughput reading while `level` plays; levelBps its bitrate. 0: no measure, nothing changes. */
        synchronized void sample(long nowMs, double bps, double levelBps) {
            if (bps <= 0 || levelBps <= 0) return;
            lastBps = bps;
            if (bps >= MARGIN * levelBps) { lowSince = -1; return; }
            if (lowSince < 0) lowSince = nowMs;
            if (nowMs - lowSince >= LOW_MS && !wantDown) {
                wantDown = true;
                reason = "bps:" + Math.round(bps);
            }
        }

        /** The player ran dry (buffering while playing): the level is too much for the network. */
        synchronized void underrun(double bps) {
            if (!wantDown) { wantDown = true; reason = "underrun" + (bps > 0 ? ":" + Math.round(bps) : ""); }
        }

        /** A track ended (or was left; `listened`: it played long enough to tell): the step down asked for during it applies now, else a good track counts towards a step up. */
        synchronized void trackEnded(String ceiling, boolean auto, List<String> offered, boolean listened, int rate, int bits, int channels) {
            trackEnded(ceiling, auto, offered, listened, rate, bits, channels, "");
        }

        synchronized void trackEnded(String ceiling, boolean auto, List<String> offered, boolean listened, int rate, int bits, int channels, String format) {
            if (!auto) return;
            String now = pick(ceiling, true, offered);
            if (wantDown) {
                if (!now.equals(lower(now, offered))) steps++;
                wantDown = false; lowSince = -1; ample = 0;
                return;
            }
            if (steps == 0 || !listened) { if (steps == 0) ample = 0; return; }
            String up = higher(now, offered);
            if (!up.equals(now) && lastBps >= UP_MARGIN * bitrate(up, rate, bits, channels, format)) {
                if (++ample >= UP_TRACKS) { steps--; ample = 0; reason = ""; }
            } else ample = 0;
        }
    }
}
