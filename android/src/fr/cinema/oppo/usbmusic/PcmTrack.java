package fr.cinema.oppo.usbmusic;

import android.media.AudioFormat;
import android.media.MediaCodec;
import android.media.MediaCodecList;
import android.media.MediaDataSource;
import android.media.MediaExtractor;
import android.media.MediaFormat;
import android.os.Build;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.concurrent.locks.ReentrantLock;

/**
 * One track decoded by the gapless engine: MediaExtractor over the track's StreamSource, MediaCodec, and the trimming of the
 * encoder delay and padding (GaplessInfo, PcmTrim). Opened on a pool thread, then used by the engine thread only (pump, seek);
 * dispose() may come from any thread and waits for a pump in progress after closing the source (so a read stuck on the network ends).
 * The decoder is told there is no pre-skip and no encoder delay (the headers are patched in the format it gets), so its output is
 * the raw stream and the trimming here is the only trimming; the diagnostic notes it when a decoder gave a different frame count anyway.
 */
final class PcmTrack {
    /** The engine cannot play this track and MediaPlayer should (not a fault: no decoder, no gapless information, a format it does not take). */
    static final class Unsupported extends IOException {
        Unsupported(String why) { super(why); }
    }

    /** The data source failed while the track was being read (the network), as opposed to a decoder failure. */
    static final class SourceError extends IOException {
        SourceError(String why) { super(why); }
    }

    static final int WORK = 0, IDLE = 1, CHUNK = 2, END = 3;

    /** The StreamSource as the extractor sees it: the extractor's close() must not close the source (a fallback may still use it), and a failed read must be known (the extractor turns it into an end of file). */
    private static final class Feed extends MediaDataSource {
        final StreamSource src;
        volatile IOException error;
        Feed(StreamSource src) { this.src = src; }
        @Override public int readAt(long position, byte[] buffer, int offset, int size) throws IOException {
            try { return src.readAt(position, buffer, offset, size); } catch (IOException e) { error = e; throw e; }
        }
        @Override public long getSize() throws IOException { return src.getSize(); }
        @Override public void close() { /* the owner closes the source */ }
    }

    Object tag;
    final StreamSource src;
    final String label;
    final GaplessInfo.Plan plan;
    final String mime;
    final int rate, channels;
    final long durationUs;
    final boolean exact;                   // the trimming rests on the file's headers (a skip or an exact length)

    // output of the decoder, known after its first output format
    int outRate, outChannels, outEncoding, frameBytes;
    // the last chunk pump() gave
    ByteBuffer pcm;
    int frames;
    long firstFrame;
    boolean eos;
    boolean logged;                        // the engine wrote its diagnostic line for this track

    private final Feed feed;
    private final ReentrantLock lock = new ReentrantLock();
    private MediaExtractor ex;
    private MediaCodec codec;
    private volatile boolean cancelled;
    private PcmTrim trim;
    private boolean inputDone, afterSeek, noted, ended, seeked;
    private long seekTargetFrames;
    private final MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
    private final int[] keep = new int[2];

    private PcmTrack(StreamSource src, String label, GaplessInfo.Plan plan, String mime, int rate, int channels, long durationUs, Feed feed, MediaExtractor ex, MediaCodec codec) {
        this.src = src; this.label = label; this.plan = plan; this.mime = mime; this.rate = rate; this.channels = channels;
        this.durationUs = durationUs; this.feed = feed; this.ex = ex; this.codec = codec;
        this.exact = plan != null && plan.trims();
        this.trim = new PcmTrim(plan == null ? 0 : plan.skip, plan == null ? -1 : plan.valid);
    }

    /** Opens the track: reads its headers, picks the decoder, starts it. Blocking (network). Throws Unsupported, SourceError or another IOException. */
    static PcmTrack open(StreamSource src, String label) throws IOException {
        Feed feed = new Feed(src);
        MediaExtractor ex = new MediaExtractor();
        MediaCodec codec = null;
        try {
            ex.setDataSource(feed);
            int track = -1;
            MediaFormat f = null;
            for (int i = 0; i < ex.getTrackCount() && track < 0; i++) {
                MediaFormat tf = ex.getTrackFormat(i);
                String m = tf.getString(MediaFormat.KEY_MIME);
                if (m != null && m.startsWith("audio/")) { track = i; f = tf; }
            }
            if (track < 0) throw new Unsupported("no audio track");
            String mime = f.getString(MediaFormat.KEY_MIME);
            if (!EnginePlan.engineMime(mime)) throw new Unsupported("format " + mime);
            ex.selectTrack(track);
            int rate = f.containsKey(MediaFormat.KEY_SAMPLE_RATE) ? f.getInteger(MediaFormat.KEY_SAMPLE_RATE) : 0;
            int ch = f.containsKey(MediaFormat.KEY_CHANNEL_COUNT) ? f.getInteger(MediaFormat.KEY_CHANNEL_COUNT) : 0;
            if (ch < 1 || ch > 2) throw new Unsupported(ch + " channels");
            long dur = f.containsKey(MediaFormat.KEY_DURATION) ? f.getLong(MediaFormat.KEY_DURATION) : 0;

            byte[] head = src.head(64 * 1024);
            GaplessInfo.Plan plan;
            if ("audio/flac".equals(mime)) plan = GaplessInfo.flac(head, head.length);
            else if ("audio/opus".equals(mime)) {
                byte[] tail = src.seekable() ? src.tail(64 * 1024) : null;
                plan = GaplessInfo.opus(head, head.length, tail, tail == null ? 0 : tail.length);
            } else plan = GaplessInfo.mp3(head, head.length);
            if (plan == null) throw new Unsupported("no " + mime + " header");
            if ("audio/mpeg".equals(mime) && !plan.trims()) throw new Unsupported("mp3 without encoder delay");
            if (plan.rate > 0 && rate > 0 && plan.rate != rate) throw new Unsupported("rate " + rate + " vs header " + plan.rate);

            if ("audio/opus".equals(mime)) patchOpus(f);
            if (!"audio/flac".equals(mime)) { f.setInteger("encoder-delay", 0); f.setInteger("encoder-padding", 0); }
            if (plan.bits > 16 && Build.VERSION.SDK_INT >= 24) f.setInteger(MediaFormat.KEY_PCM_ENCODING, AudioFormat.ENCODING_PCM_FLOAT);

            String name = new MediaCodecList(MediaCodecList.REGULAR_CODECS).findDecoderForFormat(f);
            if (name == null && f.containsKey(MediaFormat.KEY_PCM_ENCODING)) {         // no decoder that does float: 16 bit then
                f.setInteger(MediaFormat.KEY_PCM_ENCODING, AudioFormat.ENCODING_PCM_16BIT);
                name = new MediaCodecList(MediaCodecList.REGULAR_CODECS).findDecoderForFormat(f);
            }
            if (name == null) throw new Unsupported("no " + mime + " decoder");
            codec = MediaCodec.createByCodecName(name);
            codec.configure(f, null, null, 0);
            codec.start();
            return new PcmTrack(src, label, plan, mime, rate > 0 ? rate : plan.rate, ch, dur, feed, ex, codec);
        } catch (IOException e) {
            quietly(ex, codec);
            if (feed.error != null && !(e instanceof Unsupported)) throw new SourceError(String.valueOf(feed.error.getMessage()));
            throw e;
        } catch (RuntimeException e) {                  // IllegalArgument, IllegalState, CodecException: the platform could not take it
            quietly(ex, codec);
            if (feed.error != null) throw new SourceError(String.valueOf(feed.error.getMessage()));
            throw new Unsupported(e.getClass().getSimpleName() + ": " + e.getMessage());
        }
    }

    /** The decoder gets an OpusHead with a pre-skip of 0 and a codec delay of 0: it plays the raw stream, GaplessInfo's pre-skip is applied here. */
    private static void patchOpus(MediaFormat f) throws Unsupported {
        ByteBuffer c0 = f.getByteBuffer("csd-0");
        if (c0 == null) throw new Unsupported("no csd-0");
        byte[] h = new byte[c0.remaining()];
        c0.duplicate().get(h);
        if (h.length < 19 || h[0] != 'O' || h[1] != 'p' || h[2] != 'u' || h[3] != 's') throw new Unsupported("csd-0 is not an OpusHead");
        h[10] = 0; h[11] = 0;
        f.setByteBuffer("csd-0", ByteBuffer.wrap(h));
        f.setByteBuffer("csd-1", ByteBuffer.allocate(8));
    }

    private static void quietly(MediaExtractor ex, MediaCodec codec) {
        try { if (codec != null) { codec.stop(); codec.release(); } } catch (Throwable ignored) { /* released */ }
        try { if (ex != null) ex.release(); } catch (Throwable ignored) { /* released */ }
    }

    boolean cancelled() { return cancelled; }

    /** Closes the source, then (once a pump in progress has returned) the decoder and the extractor. Any thread; may wait a little, so not the main thread. */
    void dispose() {
        cancelled = true;
        src.close();
        lock.lock();
        try {
            MediaExtractor e = ex; MediaCodec c = codec;
            ex = null; codec = null;
            quietly(e, c);
        } finally { lock.unlock(); }
    }

    /** From a position of the track: ms &lt; 20 is the start (the pre-skip applies), else the frames before the target are dropped. Engine thread. */
    void seek(long ms) throws IOException {
        lock.lock();
        try {
            if (cancelled || ex == null) throw new IOException("cancelled");
            ex.seekTo(Math.max(0, ms) * 1000, MediaExtractor.SEEK_TO_PREVIOUS_SYNC);
            codec.flush();
            inputDone = false; eos = false; ended = false; frames = 0;
            if (EnginePlan.seekIsStart(ms)) {
                trim = new PcmTrim(plan.skip, plan.valid);
                afterSeek = false;
            } else {
                trim = new PcmTrim(0, plan.valid);
                afterSeek = true;
                seeked = true;
                seekTargetFrames = ms * (outRate > 0 ? outRate : rate) / 1000;
            }
        } catch (RuntimeException e) {
            throw new IOException(e.getClass().getSimpleName() + ": " + e.getMessage());
        } finally { lock.unlock(); }
    }

    private void outputFormat(MediaFormat f) throws Unsupported {
        outRate = f.containsKey(MediaFormat.KEY_SAMPLE_RATE) ? f.getInteger(MediaFormat.KEY_SAMPLE_RATE) : rate;
        outChannels = f.containsKey(MediaFormat.KEY_CHANNEL_COUNT) ? f.getInteger(MediaFormat.KEY_CHANNEL_COUNT) : channels;
        outEncoding = f.containsKey(MediaFormat.KEY_PCM_ENCODING) ? f.getInteger(MediaFormat.KEY_PCM_ENCODING) : AudioFormat.ENCODING_PCM_16BIT;
        int b = EnginePlan.bytesPerSample(outEncoding);
        if (b == 0 || outChannels < 1 || outChannels > 2 || outRate < 8000) throw new Unsupported("decoder output " + outRate + " Hz " + outChannels + " ch encoding " + outEncoding);
        frameBytes = outChannels * b;
    }

    /**
     * One round of decoding: feeds the decoder, takes its output. WORK: something happened, call again; IDLE: nothing ready (the engine
     * may wait a moment); CHUNK: pcm/frames/firstFrame/eos hold trimmed sound to write; END: the track is over.
     */
    int pump() throws IOException {
        lock.lock();
        try {
            if (cancelled || codec == null) throw new IOException("cancelled");
            if (ended) return END;
            boolean fed = false;
            if (!inputDone) {
                int ii = codec.dequeueInputBuffer(0);
                if (ii >= 0) {
                    ByteBuffer ib = codec.getInputBuffer(ii);
                    int n = ex.readSampleData(ib, 0);
                    if (n < 0) {
                        if (feed.error != null && !cancelled) throw new SourceError(String.valueOf(feed.error.getMessage()));
                        codec.queueInputBuffer(ii, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM);
                        inputDone = true;
                    } else {
                        codec.queueInputBuffer(ii, 0, n, Math.max(0, ex.getSampleTime()), 0);
                        ex.advance();
                    }
                    fed = true;
                }
            }
            int oi = codec.dequeueOutputBuffer(info, fed ? 0 : 5000);
            if (oi == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) { outputFormat(codec.getOutputFormat()); return WORK; }
            if (oi == MediaCodec.INFO_TRY_AGAIN_LATER) return fed ? WORK : IDLE;
            if (oi < 0) return WORK;
            frames = 0;
            boolean last = (info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0;
            try {
                if (frameBytes == 0) outputFormat(codec.getOutputFormat());
                if (info.size > 0) {
                    ByteBuffer ob = codec.getOutputBuffer(oi);
                    int n = info.size / frameBytes;
                    if (afterSeek) {
                        trim.jump(Math.round(info.presentationTimeUs * (double) outRate / 1e6));
                        trim.floor(seekTargetFrames);
                        afterSeek = false;
                    }
                    trim.take(n, keep);
                    if (keep[1] > 0) {
                        int bytes = keep[1] * frameBytes;
                        if (pcm == null || pcm.capacity() < bytes) pcm = ByteBuffer.allocateDirect(Math.max(bytes, 32768)).order(ByteOrder.nativeOrder());
                        pcm.clear();
                        ob.position(info.offset + keep[0] * frameBytes);
                        ob.limit(info.offset + keep[0] * frameBytes + bytes);
                        pcm.put(ob);
                        pcm.flip();
                        frames = keep[1];
                        firstFrame = trim.lastFirst();
                    }
                }
            } finally {
                codec.releaseOutputBuffer(oi, false);
            }
            eos = last || trim.finished();
            if (eos) { ended = true; note(last); }
            if (frames > 0) return CHUNK;
            return eos ? END : WORK;
        } catch (IllegalStateException e) {
            if (cancelled) throw new IOException("cancelled");
            if (feed.error != null) throw new SourceError(String.valueOf(feed.error.getMessage()));
            throw new IOException("decoder: " + e.getMessage());
        } finally { lock.unlock(); }
    }

    /** At the end of the track: what the decoder gave, against what the header promised (once per track; the line is what to read when a join is not clean). */
    private void note(boolean natural) {
        if (noted || seeked) return;
        noted = true;
        long raw = trim.cursor() + (plan == null ? 0 : plan.skip);
        long want = plan.valid >= 0 ? plan.skip + plan.valid : -1;
        if (natural && want >= 0 && raw != want && (raw < want || raw - want > 4608)) {
            Diag.record("gapless: " + label + " " + mime + " decoded " + raw + " frames, the header says " + want + " (" + plan + ")");
        }
    }

    /** One line about how the track is played, for the diagnostic. */
    String describe() {
        return mime + " " + outRate + " Hz " + outChannels + " ch " + (outEncoding == AudioFormat.ENCODING_PCM_FLOAT ? "float" : EnginePlan.bytesPerSample(outEncoding) * 8 + " bit")
                + " trim " + plan + (exact ? "" : " (no header trim)");
    }
}
