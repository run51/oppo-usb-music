package fr.cinema.oppo.usbmusic;

import java.util.HashSet;
import java.util.Set;

/**
 * The decisions of the gapless engine that need no Android class: which tracks it takes, when the output must be rebuilt, how long the
 * writer sleeps, when a sink counts as drained, and the memory of what failed (so a track the engine cannot play goes to MediaPlayer
 * for good, and an engine that keeps failing is switched off for the session). Checked by android/test.
 */
final class EnginePlan {
    private EnginePlan() {}

    /** The engine buffers this much sound in the AudioTrack: the writer wakes a few times a second, and the next track has this long to arrive. */
    static final int BUFFER_MS = 1500;
    /** Sound queued before the engine says "ready" (the rest of the buffer fills while it plays). */
    static final int PRIME_MS = 300;
    /** The next track is opened this long before the current one ends (or at once for a shorter one). */
    static final long NEXT_LEAD_MS = 25000;
    /** After this many failures in a row with no success between, the engine is off until the process restarts. */
    static final int MAX_FAILS = 3;

    /** The codecs the engine takes: FLAC and Opus exactly, MP3 when its tag gives the encoder delay (see GaplessInfo). Everything else stays on MediaPlayer. */
    static boolean engineMime(String mime) {
        return "audio/flac".equals(mime) || "audio/opus".equals(mime) || "audio/mpeg".equals(mime);
    }

    /** Bytes of one sample of a PCM encoding (AudioFormat.ENCODING_*: 2 = 16 bit, 3 = 8 bit, 4 = float, 21 = 24 bit packed, 22 = 32 bit), 0 when the engine does not play it. */
    static int bytesPerSample(int encoding) {
        switch (encoding) {
            case 2: return 2;
            case 4: return 4;
            case 21: return 3;
            case 22: return 4;
            default: return 0;
        }
    }

    /** The two outputs are the same AudioTrack format: the join needs no new track. */
    static boolean sameOutput(int rateA, int chA, int encA, int rateB, int chB, int encB) {
        return rateA == rateB && chA == chB && encA == encB;
    }

    /** Frames of the AudioTrack buffer for a rate. */
    static int bufferFrames(int rate) { return (int) ((long) rate * BUFFER_MS / 1000); }

    static boolean primed(long queuedFrames, int rate, boolean decodeEnded) {
        return decodeEnded || queuedFrames >= (long) rate * PRIME_MS / 1000;
    }

    /** How long the writer sleeps when the buffer is full: until about half of it has played (5 ms while a new sink waits to take over, 100 ms at most so the engine stays responsive). */
    static long writerWaitMs(long queuedFrames, int rate, int capacityFrames, boolean switching) {
        if (switching) return 5;
        long over = queuedFrames - capacityFrames / 2;
        long ms = rate > 0 ? over * 1000 / rate : 20;
        return Math.max(5, Math.min(100, ms));
    }

    /** The sink has played everything written. A head that stops a hair short of the end for 1.2 s (some outputs do) counts too. */
    static boolean drained(long written, long head, int rate, long stalledMs) {
        if (head >= written) return true;
        return stalledMs >= 1200 && written - head < Math.max(1, rate / 5);
    }

    /** Starving: playing, the decoder has more to give, and what was written has all been played. */
    static boolean starved(boolean playing, boolean moreToCome, long queuedFrames) { return playing && moreToCome && queuedFrames <= 0; }

    /** Recovered from starving once this much is queued again. */
    static boolean recovered(long queuedFrames, int rate) { return queuedFrames >= (long) rate * 250 / 1000; }

    /** Whether the next track is opened now: playing, the end is near (or the track is short), and none is held yet. */
    static boolean nextDue(boolean haveNext, long durationMs, long positionMs) {
        if (haveNext || durationMs <= 0) return false;
        return durationMs - positionMs < NEXT_LEAD_MS;
    }

    /** What a seek to targetMs does to the trimming: a seek to the very start is a start (the pre-skip applies again). */
    static boolean seekIsStart(long targetMs) { return targetMs < 20; }

    /** Memory of the engine's failures. Not thread safe: used on the main thread. */
    static final class Memo {
        private final Set<String> bad = new HashSet<>();
        private int fails;
        private boolean off;

        /** May the engine try this track? */
        boolean allow(String key) { return !off && !bad.contains(key); }

        boolean off() { return off; }

        /** The engine could not play this track. blame: a fault of the engine or the device (not the network, not a stale request): the track is left to MediaPlayer, and repeated blame switches the engine off. */
        void failed(String key, boolean blame) {
            if (!blame) return;
            bad.add(key);
            if (++fails >= MAX_FAILS) off = true;
        }

        /** The engine cannot take this track for a reason that is not a fault (no decoder for its format, no gapless information): MediaPlayer plays it, the failure count is untouched. */
        void unsupported(String key) { bad.add(key); }

        /** A track played through the engine to its end or for a good while: the failure count starts again. */
        void worked() { fails = 0; }
    }

    /** The reason, for the diagnostic, when the engine is not taken for this track ("" when it is). */
    static String refusal(boolean enabled, boolean station, boolean memoAllows, int sdk) {
        if (!enabled) return "disabled";
        if (station) return "station";
        if (sdk < 24) return "android " + sdk;
        if (!memoAllows) return "failed before";
        return "";
    }
}
