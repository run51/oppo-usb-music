package fr.cinema.oppo.usbmusic;

import java.util.ArrayList;
import java.util.List;

/**
 * The frame accounting of one AudioTrack: how many frames were written, which track each stretch of them belongs to, and from the
 * track's playback head (a 32-bit counter that wraps) which track is audible and where in it. The position of what plays is
 * the frames played, never a clock. Thread safe; plain Java (checked by android/test).
 */
final class PlayLedger {
    private static final class Seg {
        final Object tag;
        final long startWritten;       // frames written to the sink before this track's first one
        final long origin;             // index in the track of its first written frame
        Seg(Object tag, long startWritten, long origin) { this.tag = tag; this.startWritten = startWritten; this.origin = origin; }
    }

    private final List<Seg> segs = new ArrayList<>();
    private long written;
    private long baseU;                // the raw head right after a reset (0 on a track that really restarts at 0)
    private long lastU;
    private long wraps;

    /** After a flush or a new sink: nothing written, nothing remembered; rawHead is what the track reports now. */
    synchronized void reset(int rawHead) {
        segs.clear();
        written = 0;
        baseU = rawHead & 0xffffffffL;
        lastU = baseU;
        wraps = 0;
    }

    /** The frames written from now on belong to this track, whose first written frame is index `origin` of it. */
    synchronized void begin(Object tag, long origin) { segs.add(new Seg(tag, written, origin)); }

    synchronized void wrote(long frames) { written += frames; }

    synchronized long written() { return written; }

    /** Frames played since the reset, from the raw 32-bit head (unwrapped: call it at least once in every few hours of sound). */
    synchronized long head(int raw) {
        long u = raw & 0xffffffffL;
        if (u < lastU && lastU - u > (1L << 31)) wraps++;
        else if (wraps == 0 && u < baseU) baseU = u;                  // an output that restarts its counter at 0 when it plays again after a flush
        lastU = u;
        return (wraps << 32) + u - baseU;
    }

    /** Frames written and not yet played. */
    synchronized long queued(int raw) { return Math.max(0, written - head(raw)); }

    private Seg audible(long head) {
        Seg a = null;
        for (Seg s : segs) { if (s.startWritten <= head) a = s; else break; }
        return a != null ? a : segs.isEmpty() ? null : segs.get(0);
    }

    /** The track whose frames are being played at this head position (null before anything was written). */
    synchronized Object audibleTag(long head) {
        Seg s = audible(head);
        return s == null ? null : s.tag;
    }

    /** Index in its track of the frame being played at this head position (-1 when nothing was written). */
    synchronized long audibleFrame(long head) {
        Seg s = audible(head);
        return s == null ? -1 : s.origin + Math.max(0, head - s.startWritten);
    }

    /** Forgets the stretches wholly before the one being played (keeps the list short in a long queue). */
    synchronized void prune(long head) {
        Seg a = audible(head);
        while (segs.size() > 1 && segs.get(0) != a) segs.remove(0);
    }
}
