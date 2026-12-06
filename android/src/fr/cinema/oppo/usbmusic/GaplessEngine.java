package fr.cinema.oppo.usbmusic;

import android.media.AudioAttributes;
import android.media.AudioDeviceInfo;
import android.media.AudioFormat;
import android.media.AudioTrack;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.os.SystemClock;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.ArrayDeque;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The gapless engine: one thread decodes the tracks it is given (PcmTrack) one after the other and writes their trimmed sound to a
 * single AudioTrack, so the join between two tracks of the same output format is just the next frame. When the format changes
 * (rate, channels, sample type) a new AudioTrack is made and filled while the old one plays out, and takes over the moment the old one
 * has played its last frame (a pause of a few milliseconds). The position of what plays is the frames the AudioTrack has played,
 * kept by a PlayLedger, never a clock.
 *
 * Calls from the main thread are commands handed to the engine thread (start, setNext, seek, drop, shutdown); pause() and the volume act
 * at once. Events come back on the main thread. Nothing here chooses between engines or retries: a failed track is reported
 * (onFailed) and LocalPlayer sends it to MediaPlayer.
 */
final class GaplessEngine {
    interface Events {
        /** The first sound of the track from start() is queued: the track can be played (resume). */
        void onReady(Object tag);
        /** The sound after a seek is queued. */
        void onSeeked(Object tag);
        /** What plays has moved on to this track (the chained one). */
        void onAdvance(Object tag);
        /** Everything written has played and no track was chained. */
        void onEnded(Object tag);
        /** This track could not be decoded or written. blame: a decoder or output fault (not the network, not a stale request). */
        void onFailed(Object tag, String why, boolean blame);
        /** The output ran dry while the decoder was still working (the network), or recovered. */
        void onBuffering(Object tag, boolean on);
    }

    private static final class Sink {
        final AudioTrack track;
        final int rate, channels, encoding, frameBytes, capacityFrames;
        final PlayLedger ledger = new PlayLedger();
        Object curTag;                       // the track whose frames are being written
        long lastHead = -1, stallSince;
        Sink(AudioTrack t, int rate, int channels, int encoding, int frameBytes, int capacityFrames) {
            this.track = t; this.rate = rate; this.channels = channels; this.encoding = encoding; this.frameBytes = frameBytes; this.capacityFrames = capacityFrames;
        }
        boolean matches(int r, int c, int e) { return EnginePlan.sameOutput(rate, channels, encoding, r, c, e); }
        int rawHead() { try { return track.getPlaybackHeadPosition(); } catch (IllegalStateException e) { return 0; } }
    }

    private static final ExecutorService DISPOSER = Executors.newCachedThreadPool();

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Events ev;
    private final Object lock = new Object();
    private final ArrayDeque<Runnable> cmds = new ArrayDeque<>();
    private Thread thread;
    private volatile boolean quit;

    private volatile boolean wantPlay;
    private volatile float volume = 1f;
    private volatile Sink sinkRef;

    // engine thread only
    private PcmTrack cur, nxt, heldTrack;
    private Sink sink, pending;
    private ByteBuffer held;
    private int heldFrames;
    private long heldFirst;
    private boolean heldLast, draining, readyPosted, starving, readyIsSeek;
    private Object lastAudible, readyTag;
    private long idleMs = 20;

    GaplessEngine(Events ev) { this.ev = ev; }

    // ---------------------------------------------------------------- main thread API

    private void post(Runnable r) {
        synchronized (lock) {
            if (quit) return;
            if (thread == null) {
                thread = new Thread(this::run, "oum-gapless");
                thread.setDaemon(true);
                thread.start();
            }
            cmds.add(r);
            lock.notifyAll();
        }
    }

    private void wake() { synchronized (lock) { lock.notifyAll(); } }

    /** Begins with this track at atMs (0: the start), dropping whatever was playing. Paused until resume(), which comes after onReady. */
    void start(final PcmTrack t, final Object tag, final long atMs) {
        wantPlay = false;
        post(() -> doStart(t, tag, atMs));
    }

    /** The track to continue with when the current one has been decoded (null: none). */
    void setNext(final PcmTrack t, final Object tag) { post(() -> doSetNext(t, tag)); }

    /** Seeks the track being decoded; if it is not that one any more the answer is onFailed(blame false). */
    void seek(final PcmTrack t, final long ms) { post(() -> doSeek(t, ms)); }

    /**
     * This track is released by its owner: if it is the one chained, it is forgotten; if it is the one being decoded, decoding stops and
     * what was already written still plays (use silence() to cut the sound).
     */
    void drop(final PcmTrack t) { post(() -> doDrop(t)); }

    /** Stops the sound now: flushes the output and forgets every track (a new track is about to be started, or the session ends). */
    void silence() { wantPlay = false; post(() -> clearPlayback(null)); }

    void pause() {
        wantPlay = false;
        Sink s = sinkRef;
        if (s != null) { try { s.track.pause(); } catch (IllegalStateException ignored) { /* released */ } }
        wake();
    }

    void resume() { wantPlay = true; wake(); }

    void setVolume(float v) {
        volume = v;
        Sink s = sinkRef;
        if (s != null) { try { s.track.setVolume(v); } catch (IllegalStateException ignored) { /* released */ } }
    }

    void shutdown() {
        synchronized (lock) {
            if (quit) return;
            cmds.add(() -> quit = true);
            lock.notifyAll();
        }
    }

    /**
     * Where the track `tag` is, in ms from its start: -1 when nothing of it is known (nothing written yet), Long.MAX_VALUE when
     * the output has moved on to a later track (this one has ended).
     */
    long positionMs(Object tag) {
        Sink s = sinkRef;
        if (s == null) return -1;
        try {
            long head = s.ledger.head(s.rawHead());
            Object a = s.ledger.audibleTag(head);
            if (a == null) return -1;
            if (a != tag) return Long.MAX_VALUE;
            return s.ledger.audibleFrame(head) * 1000 / s.rate;
        } catch (RuntimeException e) { return -1; }
    }

    AudioDeviceInfo routedDevice() {
        Sink s = sinkRef;
        if (s == null || Build.VERSION.SDK_INT < 24) return null;
        try { return s.track.getRoutedDevice(); } catch (RuntimeException e) { return null; }
    }

    /** "48000 Hz float" - what the AudioTrack was made with, "" before there is one. */
    String output() {
        Sink s = sinkRef;
        if (s == null) return "";
        return s.rate + " Hz " + s.channels + " ch " + (s.encoding == AudioFormat.ENCODING_PCM_FLOAT ? "float" : EnginePlan.bytesPerSample(s.encoding) * 8 + " bit");
    }

    // ---------------------------------------------------------------- events (to the main thread)

    private void ready(final Object tag, final boolean seek) { main.post(() -> { try { if (seek) ev.onSeeked(tag); else ev.onReady(tag); } catch (Throwable e) { Diag.error("gapless event", e); } }); }
    private void advance(final Object tag) { main.post(() -> { try { ev.onAdvance(tag); } catch (Throwable e) { Diag.error("gapless event", e); } }); }
    private void ended(final Object tag) { main.post(() -> { try { ev.onEnded(tag); } catch (Throwable e) { Diag.error("gapless event", e); } }); }
    private void failed(final Object tag, final String why, final boolean blame) { main.post(() -> { try { ev.onFailed(tag, why, blame); } catch (Throwable e) { Diag.error("gapless event", e); } }); }
    private void buffering(final Object tag, final boolean on) { main.post(() -> { try { ev.onBuffering(tag, on); } catch (Throwable e) { Diag.error("gapless event", e); } }); }

    // ---------------------------------------------------------------- the engine thread

    private void run() {
        try { Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO); } catch (RuntimeException ignored) { /* normal priority */ }
        try {
            while (true) {
                Runnable c;
                synchronized (lock) { c = cmds.poll(); }
                if (c != null) {
                    try { c.run(); } catch (Throwable t) { Diag.error("gapless command", t); }
                    if (quit) break;
                    continue;
                }
                boolean busy = false;
                try { busy = step(); } catch (Throwable t) {
                    Diag.error("gapless step", t);
                    if (cur != null) trackFailed(cur, t instanceof IOException ? (IOException) t : new IOException(String.valueOf(t)));
                }
                if (!busy) {
                    synchronized (lock) {
                        if (cmds.isEmpty() && !quit) { try { lock.wait(Math.max(1, idleMs)); } catch (InterruptedException e) { break; } }
                    }
                }
            }
        } finally {
            synchronized (lock) { quit = true; cmds.clear(); }
            try { if (cur != null) dispose(cur); if (nxt != null) dispose(nxt); } catch (Throwable ignored) { /* ending */ }
            if (pending != null) releaseSink(pending);
            if (sink != null) releaseSink(sink);
            sinkRef = null;
        }
    }

    private static void dispose(final PcmTrack t) {
        try { DISPOSER.execute(t::dispose); } catch (RuntimeException e) { t.dispose(); }
    }

    private void releaseSink(Sink s) {
        try {
            if (Build.VERSION.SDK_INT >= 24) { int u = s.track.getUnderrunCount(); if (u > 0) Diag.record("gapless: " + u + " underrun(s) on a " + s.rate + " Hz output"); }
        } catch (RuntimeException ignored) { /* released */ }
        try { s.track.pause(); } catch (RuntimeException ignored) { /* released */ }
        try { s.track.flush(); } catch (RuntimeException ignored) { /* released */ }
        try { s.track.release(); } catch (RuntimeException ignored) { /* released */ }
    }

    private Sink newSink(int rate, int ch, int enc) throws IOException {
        int bps = EnginePlan.bytesPerSample(enc);
        int mask = ch == 1 ? AudioFormat.CHANNEL_OUT_MONO : ch == 2 ? AudioFormat.CHANNEL_OUT_STEREO : 0;
        if (bps == 0 || mask == 0) throw new IOException("output " + rate + " Hz " + ch + " ch encoding " + enc);
        int frameBytes = ch * bps;
        try {
            int min = AudioTrack.getMinBufferSize(rate, mask, enc);
            if (min <= 0) throw new IOException("AudioTrack does not take " + rate + " Hz encoding " + enc);
            int bytes = Math.max(min * 2, EnginePlan.bufferFrames(rate) * frameBytes);
            bytes -= bytes % frameBytes;
            AudioTrack t = new AudioTrack.Builder()
                    .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                    .setAudioFormat(new AudioFormat.Builder().setEncoding(enc).setSampleRate(rate).setChannelMask(mask).build())
                    .setBufferSizeInBytes(bytes).setTransferMode(AudioTrack.MODE_STREAM).build();
            if (t.getState() != AudioTrack.STATE_INITIALIZED) { t.release(); throw new IOException("AudioTrack not initialized"); }
            t.setVolume(volume);
            Sink s = new Sink(t, rate, ch, enc, frameBytes, bytes / frameBytes);
            s.ledger.reset(s.rawHead());
            return s;
        } catch (UnsupportedOperationException | IllegalArgumentException e) {
            throw new IOException("AudioTrack: " + e.getMessage());
        }
    }

    private void setSink(Sink s) { sink = s; sinkRef = s; }

    /** The sink a chunk of this format goes to now, or null when it has to wait (a new sink is filling and the old one has not finished). */
    private Sink targetFor(int rate, int ch, int enc) throws IOException {
        if (pending != null) return pending.matches(rate, ch, enc) ? pending : null;
        if (sink == null) { setSink(newSink(rate, ch, enc)); return sink; }
        if (sink.matches(rate, ch, enc)) return sink;
        long head = sink.ledger.head(sink.rawHead());
        if (sink.ledger.written() == 0 || head >= sink.ledger.written()) {         // nothing queued: the new one replaces it at once
            Sink old = sink;
            setSink(newSink(rate, ch, enc));
            releaseSink(old);
            return sink;
        }
        Diag.record("gapless: output changes from " + sink.rate + " Hz " + sink.channels + " ch to " + rate + " Hz " + ch + " ch: a new output is prepared while the old one plays out");
        pending = newSink(rate, ch, enc);
        return pending;
    }

    private long stalledMs(Sink s, long head) {
        long now = SystemClock.elapsedRealtime();
        if (head != s.lastHead || !wantPlay) { s.lastHead = head; s.stallSince = now; return 0; }
        return now - s.stallSince;
    }

    private void sync() {
        Sink s = sink;
        if (s == null || !readyPosted) return;
        try {
            boolean should = wantPlay;
            int st = s.track.getPlayState();
            if (should && st != AudioTrack.PLAYSTATE_PLAYING) s.track.play();
            else if (!should && st == AudioTrack.PLAYSTATE_PLAYING) s.track.pause();
        } catch (IllegalStateException e) { Diag.record("gapless: play state: " + e.getMessage()); }
    }

    private void pollAudible() {
        Sink s = sink;
        if (s == null) return;
        long head = s.ledger.head(s.rawHead());
        Object a = s.ledger.audibleTag(head);
        if (a != null && a != lastAudible) {
            boolean first = lastAudible == null;
            lastAudible = a;
            if (!first) advance(a);
        }
        s.ledger.prune(head);
    }

    private boolean switchIfDrained() {
        Sink old = sink;
        if (old == null) { setSink(pending); pending = null; return true; }
        long head = old.ledger.head(old.rawHead());
        if (!EnginePlan.drained(old.ledger.written(), head, old.rate, stalledMs(old, head))) { idleMs = 5; return false; }
        setSink(pending);
        pending = null;
        releaseSink(old);
        return true;
    }

    private void updateStarve() {
        Sink s = sink;
        if (s == null || !readyPosted) return;
        if (!wantPlay) { if (starving) { starving = false; buffering(lastAudible, false); } return; }
        long q = s.ledger.queued(s.rawHead());
        if (!starving && EnginePlan.starved(s.track.getPlayState() == AudioTrack.PLAYSTATE_PLAYING, cur != null, q)) { starving = true; buffering(lastAudible, true); }
        else if (starving && EnginePlan.recovered(q, s.rate)) { starving = false; buffering(lastAudible, false); }
    }

    private void maybeReady() {
        Sink s = sink;
        if (readyPosted || s == null || readyTag == null) return;
        if (!EnginePlan.primed(s.ledger.queued(s.rawHead()), s.rate, cur == null)) return;
        readyPosted = true;
        ready(readyTag, readyIsSeek);
    }

    private boolean step() throws IOException {
        sync();
        pollAudible();
        if (pending != null && sink != null && switchIfDrained()) return true;
        if (pending != null && sink == null) { setSink(pending); pending = null; }
        updateStarve();
        maybeReady();
        if (heldFrames > 0) return writeHeld();
        if (cur == null) return idleStep();
        PcmTrack t = cur;
        int r;
        try { r = t.pump(); } catch (IOException e) { trackFailed(t, e); return true; }
        switch (r) {
            case PcmTrack.CHUNK:
                if (!t.logged) { t.logged = true; Diag.record("gapless: " + t.label + " " + t.describe()); }
                heldTrack = t; held = t.pcm; heldFrames = t.frames; heldFirst = t.firstFrame; heldLast = t.eos;
                return true;
            case PcmTrack.END:
                finishDecode(t);
                return true;
            case PcmTrack.IDLE:
                idleMs = 2;
                return false;
            default:
                return true;
        }
    }

    private boolean writeHeld() {
        PcmTrack t = heldTrack;
        try {
            Sink tg = targetFor(t.outRate, t.outChannels, t.outEncoding);
            if (tg == null) { idleMs = 5; return false; }
            if (tg.curTag != t.tag) { tg.ledger.begin(t.tag, heldFirst); tg.curTag = t.tag; }
            int before = held.position();
            int n = tg.track.write(held, held.remaining(), AudioTrack.WRITE_NON_BLOCKING);
            if (n < 0) throw new IOException("AudioTrack.write " + n);
            if (n > 0 && held.position() == before) held.position(before + n);
            tg.ledger.wrote(n / tg.frameBytes);
            if (held.hasRemaining()) {
                idleMs = EnginePlan.writerWaitMs(tg.ledger.queued(tg.rawHead()), tg.rate, tg.capacityFrames, pending != null);
                return n > 0;
            }
            heldFrames = 0;
            if (heldLast) finishDecode(t);
            return true;
        } catch (IOException | RuntimeException e) {
            heldFrames = 0;
            trackFailed(t, e instanceof IOException ? (IOException) e : new IOException(e.getClass().getSimpleName() + ": " + e.getMessage()));
            return true;
        }
    }

    private void finishDecode(PcmTrack t) {
        if (cur == t) cur = null;
        draining = true;
        dispose(t);
    }

    private boolean idleStep() {
        if (draining && nxt != null) {
            cur = nxt;
            nxt = null;
            draining = false;
            return true;
        }
        if (draining) {
            Sink s = sink;
            if (s == null) { draining = false; return true; }
            long head = s.ledger.head(s.rawHead());
            if (EnginePlan.drained(s.ledger.written(), head, s.rate, stalledMs(s, head))) {
                draining = false;
                Object a = s.ledger.audibleTag(head);
                if (a != null) ended(a);
                return true;
            }
            idleMs = Math.max(5, Math.min(100, EnginePlan.writerWaitMs(s.ledger.queued(s.rawHead()), s.rate, s.capacityFrames, false)));
            return false;
        }
        idleMs = 200;
        return false;
    }

    private void trackFailed(PcmTrack t, IOException e) {
        if (t.cancelled()) { if (cur == t) cur = null; if (nxt == t) nxt = null; return; }
        boolean blame = !(e instanceof PcmTrack.SourceError);          // a decoder, output or format fault: MediaPlayer takes the track for good
        Diag.record("gapless: " + t.label + " failed: " + e.getMessage());
        if (cur == t) { cur = null; heldFrames = 0; draining = true; }
        if (nxt == t) nxt = null;
        failed(t.tag, String.valueOf(e.getMessage()), blame);
        dispose(t);
    }

    // ---------------------------------------------------------------- commands (engine thread)

    private void clearPlayback(PcmTrack keep) {
        if (cur != null && cur != keep) dispose(cur);
        if (nxt != null && nxt != keep) dispose(nxt);
        cur = null; nxt = null;
        heldFrames = 0; heldLast = false; draining = false; starving = false; readyPosted = false; lastAudible = null;
        if (pending != null) { releaseSink(pending); pending = null; }
        flushSink();
    }

    private void flushSink() {
        Sink s = sink;
        if (s == null) return;
        try { s.track.pause(); } catch (RuntimeException ignored) { /* released */ }
        try { s.track.flush(); } catch (RuntimeException ignored) { /* released */ }
        s.ledger.reset(s.rawHead());
        s.curTag = null;
        s.lastHead = -1;
    }

    private void doStart(PcmTrack t, Object tag, long atMs) {
        clearPlayback(t);
        t.tag = tag;
        cur = t;
        readyTag = tag; readyIsSeek = false;
        lastAudible = tag;
        if (atMs > 0) {
            try { t.seek(atMs); } catch (IOException e) { trackFailed(t, e); }
        }
    }

    private void doSetNext(PcmTrack t, Object tag) {
        if (nxt != null && nxt != t) dispose(nxt);
        nxt = t;
        if (t != null) t.tag = tag;
    }

    private void doSeek(PcmTrack t, long ms) {
        if (cur != t || t.cancelled()) { failed(t.tag, "seek: not the track being decoded", false); return; }
        heldFrames = 0; heldLast = false; draining = false; starving = false; readyPosted = false;
        if (pending != null) { releaseSink(pending); pending = null; }
        flushSink();
        readyTag = t.tag; readyIsSeek = true;
        lastAudible = t.tag;
        try { t.seek(ms); } catch (IOException e) { trackFailed(t, e); }
    }

    private void doDrop(PcmTrack t) {
        if (t == nxt) nxt = null;
        else if (t == cur) { cur = null; heldFrames = 0; heldLast = false; draining = true; }
    }
}
