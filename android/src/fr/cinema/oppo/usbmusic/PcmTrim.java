package fr.cinema.oppo.usbmusic;

/**
 * Which frames of a decoder's output to keep: drops the first `skip` frames (encoder delay, pre-skip), keeps at most `valid`
 * frames after them (the encoder's padding at the end is never played), and after a seek drops what lies before the place asked for.
 * Frames are counted from the first valid frame of the track (index 0); the raw decoded stream starts at index -skip.
 * Plain Java (checked by android/test).
 */
final class PcmTrim {
    private final long valid;
    private long cursor;
    private long floor;
    private long lastFirst;

    PcmTrim(long skip, long valid) {
        this.valid = valid;
        this.cursor = -Math.max(0, skip);
    }

    /** After a seek and a codec flush: the next raw frame is this frame of the track. */
    void jump(long frame) { cursor = frame; }

    /** Frames before this one are dropped (a seek lands a little before its target). */
    void floor(long frame) { floor = Math.max(0, frame); }

    /** Index (in the track) of the next raw frame. */
    long cursor() { return cursor; }

    /** Index of the first frame returned by the last take() with a non-empty result. */
    long lastFirst() { return lastFirst; }

    /** True once every frame up to `valid` has gone by (never when the length is unknown). */
    boolean finished() { return valid >= 0 && (valid == 0 || cursor >= valid); }

    /** A chunk of `frames` raw frames: out[0] = first frame to keep (offset in the chunk), out[1] = how many; both 0 when none. */
    void take(int frames, int[] out) {
        long start = cursor, end = cursor + frames;
        cursor = end;
        long from = Math.max(start, floor);
        long to = valid >= 0 ? Math.min(end, valid) : end;
        if (to <= from) { out[0] = 0; out[1] = 0; return; }
        out[0] = (int) (from - start);
        out[1] = (int) (to - from);
        lastFirst = from;
    }
}
