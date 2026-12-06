package fr.cinema.oppo.usbmusic;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.Random;

import static fr.cinema.oppo.usbmusic.LogicTest.check;

/**
 * Checks of the gapless engine's pure logic: header parsing against real files made by ffmpeg (FLAC, Opus in Ogg, MP3, with their known
 * sample counts), the trim arithmetic over a decoded stream cut into chunks, the join of two tracks, the frame ledger, the engine's decisions.
 * The ffmpeg part runs when FFMPEG_FOR_TESTS names a binary.
 */
final class GaplessTests {
    private GaplessTests() {}

    private static String ff;

    private static byte[] run(String... args) throws Exception {
        String[] cmd = concat(new String[] { ff, "-nostdin", "-loglevel", "error", "-y" }, args);
        Process p = new ProcessBuilder(cmd).redirectErrorStream(false).start();
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        InputStream in = p.getInputStream();
        byte[] b = new byte[65536];
        int n;
        while ((n = in.read(b)) > 0) o.write(b, 0, n);
        p.waitFor();
        return o.toByteArray();
    }

    private static String[] concat(String[] a, String[] b) {
        String[] r = Arrays.copyOf(a, a.length + b.length);
        System.arraycopy(b, 0, r, a.length, b.length);
        return r;
    }

    private static byte[] sine(File dir, String name, int rate, int ch, double secs, String... codec) throws Exception {
        File f = new File(dir, name);
        run(concat(new String[] { "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=" + rate + ":duration=" + secs, "-ac", "" + ch }, concat(codec, new String[] { f.getPath() })));
        return Files.readAllBytes(f.toPath());
    }

    /** Frames the decoder of ffmpeg gives for a file (it applies the file's own skip and padding): the reference for "valid". */
    private static long decodedFrames(File dir, String name, int ch, int rate) throws Exception {
        byte[] pcm = run("-i", new File(dir, name).getPath(), "-f", "s16le", "-ar", "" + rate, "-ac", "" + ch, "pipe:1");
        return pcm.length / (2 * ch);
    }

    static void run() throws Exception {
        synthetic();
        ff = System.getenv("FFMPEG_FOR_TESTS");
        if (ff == null || !new File(ff).canExecute()) { System.out.println("skipped: gapless headers against ffmpeg files (no FFMPEG_FOR_TESTS)"); return; }
        File dir = Files.createTempDirectory("gapless").toFile();
        try {
            flacFiles(dir);
            opusFiles(dir);
            mp3Files(dir);
            joinSimulation(dir);
        } finally {
            File[] fs = dir.listFiles();
            if (fs != null) for (File f : fs) f.delete();
            dir.delete();
        }
    }

    // ---------------------------------------------------------------- real files

    private static void flacFiles(File dir) throws Exception {
        byte[] b = sine(dir, "a.flac", 44100, 2, 3.0, "-c:a", "flac");
        GaplessInfo.Plan p = GaplessInfo.flac(b, b.length);
        check(p != null && p.codec.equals("flac") && p.rate == 44100 && p.channels == 2 && p.bits == 16, "flac: STREAMINFO rate, channels, bits of a real file");
        check(p != null && p.valid == 132300 && p.skip == 0, "flac: total samples = 3 s x 44100");
        check(p != null && p.valid == decodedFrames(dir, "a.flac", 2, 44100), "flac: total matches what ffmpeg decodes");
        b = sine(dir, "b.flac", 96000, 1, 1.25, "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24");
        p = GaplessInfo.flac(b, b.length);
        check(p != null && p.rate == 96000 && p.channels == 1 && p.bits == 24 && p.valid == 120000, "flac: 24-bit 96 kHz mono (the engine asks for float output from bits > 16)");
        byte[] piped = run("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2", "-ac", "2", "-c:a", "flac", "-flush_packets", "1", "-f", "flac", "pipe:1");
        p = GaplessInfo.flac(piped, piped.length);
        check(p != null && p.rate == 44100 && p.valid == -1, "flac: a conversion in progress (pipe) has no total: unknown, not 0");
        byte[] id3 = new byte[10 + 100 + b.length];
        System.arraycopy(new byte[] { 'I', 'D', '3', 3, 0, 0, 0, 0, 0, 100 }, 0, id3, 0, 10);
        System.arraycopy(b, 0, id3, 110, b.length);
        p = GaplessInfo.flac(id3, id3.length);
        check(p != null && p.valid == 120000, "flac: an ID3v2 tag in front is skipped");
        check(GaplessInfo.flac(Arrays.copyOf(b, 30), 30) == null && GaplessInfo.flac(new byte[100], 100) == null, "flac: too short or not FLAC gives null");
    }

    private static void opusFiles(File dir) throws Exception {
        double[] lengths = { 3.33, 0.5, 10.07, 1.0 };
        for (double secs : lengths) {
            String name = "o" + secs + ".ogg";
            byte[] b = sine(dir, name, 44100, 2, secs, "-c:a", "libopus", "-b:a", "96k", "-vbr", "on", "-ar", "48000", "-page_duration", "100000", "-f", "ogg");
            int tailLen = Math.min(b.length, 64 * 1024);
            byte[] tail = Arrays.copyOfRange(b, b.length - tailLen, b.length);
            GaplessInfo.Plan p = GaplessInfo.opus(b, Math.min(b.length, 64 * 1024), tail, tail.length);
            long frames = decodedFrames(dir, name, 2, 48000);
            check(p != null && p.codec.equals("opus") && p.rate == 48000 && p.channels == 2, "opus " + secs + " s: head parsed");
            check(p != null && p.skip > 0 && p.skip < 3840, "opus " + secs + " s: pre-skip is the encoder lookahead (" + (p == null ? -1 : p.skip) + ")");
            check(p != null && p.valid == frames, "opus " + secs + " s: valid = last granule - pre-skip = ffmpeg's decoded frames (" + (p == null ? -1 : p.valid) + " vs " + frames + ")");
            check(p != null && Math.abs(p.valid - Math.round(secs * 48000)) <= 960, "opus " + secs + " s: about the length asked for");
            byte[] cut = Arrays.copyOf(tail, tail.length - 7);
            check(GaplessInfo.oggLastGranule(cut, cut.length) == -1, "opus " + secs + " s: a tail cut inside the last page gives no granule, never a wrong one");
        }
        // as the server makes it on the fly (a pipe) and a larger file seen through a small tail window
        byte[] piped = run("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=20", "-ac", "2", "-c:a", "libopus", "-b:a", "320k", "-ar", "48000", "-flush_packets", "1", "-page_duration", "100000", "-f", "ogg", "pipe:1");
        byte[] tail = Arrays.copyOfRange(piped, piped.length - 65536, piped.length);
        GaplessInfo.Plan p = GaplessInfo.opus(piped, 65536, tail, tail.length);
        check(p != null && p.valid > 0 && Math.abs(p.valid - 20 * 48000) <= 960, "opus: the server's own command line (320 kbit/s, 100 ms pages): length from a 64 KB tail of " + piped.length + " bytes");
        check(GaplessInfo.opus(piped, 65536, null, 0).valid == -1, "opus: no tail (a stream that cannot be read from the end) leaves the length unknown, the skip stays");
        check(GaplessInfo.opusHead(new byte[200], 200) == null, "opus: no OpusHead gives null");
    }

    private static void mp3Files(File dir) throws Exception {
        int[][] cases = { { 44100, 2 }, { 48000, 2 }, { 44100, 1 }, { 32000, 2 }, { 22050, 2 } };
        for (int[] c : cases) {
            String name = "m" + c[0] + "_" + c[1] + ".mp3";
            byte[] b = sine(dir, name, c[0], c[1], 3.1, "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "" + c[0]);
            GaplessInfo.Plan p = GaplessInfo.mp3(b, Math.min(b.length, 64 * 1024));
            long frames = decodedFrames(dir, name, c[1], c[0]);
            check(p != null && p.rate == c[0] && p.channels == c[1], "mp3 " + c[0] + "/" + c[1] + ": rate and channels from the first frame");
            check(p != null && p.skip > GaplessInfo.MP3_DECODER_DELAY && p.skip < 2000, "mp3 " + c[0] + "/" + c[1] + ": skip = encoder delay + 529 (" + (p == null ? -1 : p.skip) + ")");
            check(p != null && p.valid == frames, "mp3 " + c[0] + "/" + c[1] + ": valid frames = what ffmpeg decodes (" + (p == null ? -1 : p.valid) + " vs " + frames + ")");
        }
        byte[] noXing = sine(dir, "nx.mp3", 44100, 2, 2.0, "-c:a", "libmp3lame", "-b:a", "192k", "-write_xing", "0", "-id3v2_version", "0");
        GaplessInfo.Plan p = GaplessInfo.mp3(noXing, noXing.length);
        check(p != null && p.rate == 44100 && !p.trims() && p.valid == -1, "mp3: no Xing/LAME header: nothing known, nothing to trim by (the engine leaves such a file to MediaPlayer)");
        byte[] withId3 = sine(dir, "id3.mp3", 44100, 2, 2.0, "-c:a", "libmp3lame", "-b:a", "192k", "-id3v2_version", "3", "-metadata", "title=Test");
        check(withId3[0] == 'I' && withId3[1] == 'D' && withId3[2] == '3', "test file starts with an ID3v2 tag");
        p = GaplessInfo.mp3(withId3, Math.min(withId3.length, 64 * 1024));
        check(p != null && p.trims() && p.valid > 0, "mp3: ID3v2 tag in front, then the Xing/LAME frame");
        check(GaplessInfo.mp3(new byte[3000], 3000) == null, "mp3: no frame in the bytes gives null");
    }

    /** The trimming over a real decode: pre-skip zeros and padding garbage around ffmpeg's own output, in random chunks, must give exactly that output back. */
    private static void joinSimulation(File dir) throws Exception {
        byte[] ogg = Files.readAllBytes(new File(dir, "o3.33.ogg").toPath());
        byte[] pcmA = run("-i", new File(dir, "o3.33.ogg").getPath(), "-f", "s16le", "-ar", "48000", "-ac", "2", "pipe:1");
        byte[] pcmB = run("-i", new File(dir, "o1.0.ogg").getPath(), "-f", "s16le", "-ar", "48000", "-ac", "2", "pipe:1");
        GaplessInfo.Plan pa = GaplessInfo.opus(ogg, Math.min(ogg.length, 65536), Arrays.copyOfRange(ogg, Math.max(0, ogg.length - 65536), ogg.length), Math.min(ogg.length, 65536));
        byte[] ob = Files.readAllBytes(new File(dir, "o1.0.ogg").toPath());
        GaplessInfo.Plan pb = GaplessInfo.opus(ob, Math.min(ob.length, 65536), Arrays.copyOfRange(ob, Math.max(0, ob.length - 65536), ob.length), Math.min(ob.length, 65536));
        Random r = new Random(7);
        byte[] rawA = raw(pcmA, (int) pa.skip, 700, r), rawB = raw(pcmB, (int) pb.skip, 1300, r);
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        feed(new PcmTrim(pa.skip, pa.valid), rawA, 4, out, r);
        int boundary = out.size();
        feed(new PcmTrim(pb.skip, pb.valid), rawB, 4, out, r);
        byte[] expect = new byte[pcmA.length + pcmB.length];
        System.arraycopy(pcmA, 0, expect, 0, pcmA.length);
        System.arraycopy(pcmB, 0, expect, pcmA.length, pcmB.length);
        check(boundary == pcmA.length, "join: the first track gives exactly its own " + pcmA.length / 4 + " frames");
        check(Arrays.equals(out.toByteArray(), expect), "join: two tracks cut in random chunks come out as the two decodes back to back, sample for sample");
        // a seek: the chunk after the flush starts at frame 50000 of the track, the target is 50100
        PcmTrim t = new PcmTrim(0, pa.valid);
        t.jump(50000);
        t.floor(50100);
        int[] k = new int[2];
        t.take(960, k);
        check(k[0] == 100 && k[1] == 860 && t.lastFirst() == 50100, "seek: frames before the target are dropped, the first one kept is the target");
        t.take(960, k);
        check(k[0] == 0 && k[1] == 960 && t.lastFirst() == 50960, "seek: the next chunk is kept whole");
        t = new PcmTrim(0, 1000);
        t.jump(900);
        t.take(960, k);
        check(k[0] == 0 && k[1] == 100 && t.finished(), "seek near the end: only the frames before the length are kept, then finished");
    }

    private static byte[] raw(byte[] pcm, int skip, int padding, Random r) {
        byte[] b = new byte[pcm.length + (skip + padding) * 4];
        r.nextBytes(b);
        System.arraycopy(pcm, 0, b, skip * 4, pcm.length);
        return b;
    }

    private static void feed(PcmTrim t, byte[] raw, int frameBytes, ByteArrayOutputStream out, Random r) {
        int frames = raw.length / frameBytes, at = 0;
        int[] k = new int[2];
        while (at < frames && !t.finished()) {
            int n = Math.min(frames - at, 1 + r.nextInt(5000));
            t.take(n, k);
            if (k[1] > 0) out.write(raw, (at + k[0]) * frameBytes, k[1] * frameBytes);
            at += n;
        }
    }

    // ---------------------------------------------------------------- logic without files

    private static void put32(byte[] b, int at, long v) { b[at] = (byte) (v >> 24); b[at + 1] = (byte) (v >> 16); b[at + 2] = (byte) (v >> 8); b[at + 3] = (byte) v; }

    /** A hand-made MPEG-1 layer III stereo frame header with a Xing + LAME tag. */
    private static byte[] mp3Header(int frames, int delay, int padding, String enc) {
        byte[] b = new byte[600];
        b[0] = (byte) 0xff; b[1] = (byte) 0xfb; b[2] = (byte) 0x90; b[3] = 0x00;           // MPEG-1, layer III, no CRC, 128 kbit/s, 44.1 kHz, stereo
        int x = 4 + 32;
        System.arraycopy("Xing".getBytes(), 0, b, x, 4);
        put32(b, x + 4, 1 | 2 | 4 | 8);
        put32(b, x + 8, frames);
        put32(b, x + 12, 123456);
        int lame = x + 8 + 4 + 4 + 100 + 4;
        System.arraycopy(enc.getBytes(), 0, b, lame, Math.min(9, enc.length()));
        b[lame + 21] = (byte) (delay >> 4);
        b[lame + 22] = (byte) (((delay & 15) << 4) | (padding >> 8));
        b[lame + 23] = (byte) padding;
        return b;
    }

    private static void synthetic() {
        GaplessInfo.Plan p = GaplessInfo.mp3(mp3Header(1000, 576, 1500, "LAME3.100"), 600);
        check(p != null && p.skip == 576 + 529 && p.valid == 1000 * 1152 - 576 - 1500 && p.rate == 44100 && p.channels == 2, "mp3 tag: skip 1105, valid = frames x 1152 - delay - padding");
        p = GaplessInfo.mp3(mp3Header(1000, 576, 1500, "Lavf58.76"), 600);
        check(p != null && p.trims(), "mp3 tag: ffmpeg's own encoder name is accepted");
        p = GaplessInfo.mp3(mp3Header(1000, 576, 1500, "XXXXXXXXX"), 600);
        check(p != null && !p.trims(), "mp3 tag: an unknown encoder name is not trusted");
        p = GaplessInfo.mp3(mp3Header(1000, 3000, 1500, "LAME3.100"), 600);
        check(p != null && !p.trims(), "mp3 tag: a delay beyond any encoder's is nonsense, nothing is trimmed");
        p = GaplessInfo.mp3(mp3Header(0, 576, 1500, "LAME3.100"), 600);
        check(p != null && !p.trims(), "mp3 tag: no frame count, no trimming");
        byte[] cut = Arrays.copyOf(mp3Header(1000, 576, 1500, "LAME3.100"), 100);
        check(GaplessInfo.mp3(cut, 100) != null && !GaplessInfo.mp3(cut, 100).trims(), "mp3 tag: bytes cut before the LAME tag give a plan with nothing to trim by");
        // an MPEG-2 (22.05 kHz) frame has 576 samples
        byte[] m2 = mp3Header(2000, 1105 - 529, 900, "LAME3.99r");
        m2[1] = (byte) 0xf3; m2[2] = (byte) 0x90;                                                    // MPEG-2, layer III
        System.arraycopy(m2, 36, m2, 21, 564);                                                       // the tag moves: 17 bytes of side information, not 32
        p = GaplessInfo.mp3(m2, 600);
        check(p != null && p.rate == 22050 && p.valid == 2000 * 576 - 576 - 900, "mp3 tag: MPEG-2 has 576 samples a frame and its own side-information size");
        // Ogg: a page of OggS inside audio data is not taken for the last page
        byte[] page = new byte[27 + 2 + 300];
        System.arraycopy("OggS".getBytes(), 0, page, 0, 4);
        page[26] = 2; page[27] = (byte) 255; page[28] = 45;                                          // 2 segments: 300 bytes of payload
        for (int i = 0; i < 8; i++) page[6 + i] = (byte) (i == 0 ? 0x40 : 0);                        // granule 64
        byte[] fake = new byte[page.length + 200];
        System.arraycopy(page, 0, fake, 0, page.length);
        System.arraycopy("OggS".getBytes(), 0, fake, page.length + 50, 4);                           // a stray marker after the page, not a page
        check(GaplessInfo.oggLastGranule(fake, fake.length) == -1, "ogg: a stray OggS that does not make a page ending at the end is ignored");
        check(GaplessInfo.oggLastGranule(page, page.length) == 64, "ogg: a page that ends where the bytes end gives its granule");
        for (int i = 0; i < 8; i++) page[6 + i] = (byte) 0xff;
        check(GaplessInfo.oggLastGranule(page, page.length) == -1, "ogg: granule -1 (no packet ends on the page) is no length");

        // trim arithmetic
        int[] k = new int[2];
        PcmTrim t = new PcmTrim(312, 1000);
        t.take(300, k);
        check(k[1] == 0 && !t.finished(), "trim: inside the skip nothing is kept");
        t.take(500, k);
        check(k[0] == 12 && k[1] == 488 && t.lastFirst() == 0, "trim: the skip ends inside a chunk");
        t.take(1000, k);
        check(k[0] == 0 && k[1] == 512 && t.finished(), "trim: the end cuts the last chunk");
        t.take(100, k);
        check(k[1] == 0, "trim: nothing after the length");
        t = new PcmTrim(0, -1);
        t.take(4096, k);
        check(k[0] == 0 && k[1] == 4096 && !t.finished(), "trim: unknown length keeps everything");
        t = new PcmTrim(10, 0);
        check(t.finished(), "trim: a length of 0 is finished at once");

        // ledger: frames played from a wrapping 32-bit head, tracks as stretches
        PlayLedger l = new PlayLedger();
        l.reset(0);
        l.begin("A", 0);
        l.wrote(1000);
        l.begin("B", 0);
        l.wrote(500);
        check("A".equals(l.audibleTag(0)) && l.audibleFrame(999) == 999 && "A".equals(l.audibleTag(999)), "ledger: inside the first track");
        check("B".equals(l.audibleTag(1000)) && l.audibleFrame(1000) == 0 && l.audibleFrame(1200) == 200, "ledger: the frame after the last of A is the first of B, to the sample");
        check(l.queued(300) == 1200 && l.queued(5000) == 0, "ledger: queued = written - played, never negative");
        l.prune(1200);
        check("B".equals(l.audibleTag(1200)) && l.audibleFrame(1200) == 200, "ledger: pruning keeps what plays");
        l.reset(0);
        l.begin("S", 44100);                                                                         // after a seek: the first written frame is frame 44100 of the track
        l.wrote(100);
        check(l.audibleFrame(0) == 44100 && l.audibleFrame(50) == 44150, "ledger: a seek's origin is the track position of the first frame written");
        l.reset(0xfffffff0);                                                                         // a head that does not restart at 0 after a flush is rebased
        check(l.head(0xfffffff0) == 0 && l.head(0xfffffff8) == 8, "ledger: head rebased at the reset value");
        check(l.head(10) == 26, "ledger: the 32-bit head wraps without the position going back");
        check(l.head(0x7fffffff) > 2000000000L && l.head(0xf0000000) > 3900000000L && l.head(5) > 4290000000L, "ledger: the wrap is counted once, far from the first one too");
        l.reset(500);                                                                                 // a counter that goes back to 0 after the reset is rebased, not negative
        check(l.head(500) == 0 && l.head(0) == 0 && l.head(100) == 100, "ledger: an output whose head restarts at 0 on play after a flush");
        check(new PlayLedger().audibleTag(0) == null && new PlayLedger().audibleFrame(0) == -1, "ledger: nothing written, nothing audible");

        // decisions
        check(EnginePlan.engineMime("audio/flac") && EnginePlan.engineMime("audio/opus") && EnginePlan.engineMime("audio/mpeg") && !EnginePlan.engineMime("audio/mp4a-latm") && !EnginePlan.engineMime("audio/raw") && !EnginePlan.engineMime("audio/vorbis"), "engine: takes FLAC, Opus and MP3 only");
        check(EnginePlan.bytesPerSample(2) == 2 && EnginePlan.bytesPerSample(4) == 4 && EnginePlan.bytesPerSample(21) == 3 && EnginePlan.bytesPerSample(3) == 0 && EnginePlan.bytesPerSample(0) == 0, "engine: sample sizes");
        check(EnginePlan.sameOutput(44100, 2, 2, 44100, 2, 2) && !EnginePlan.sameOutput(44100, 2, 2, 48000, 2, 2) && !EnginePlan.sameOutput(44100, 2, 2, 44100, 1, 2) && !EnginePlan.sameOutput(44100, 2, 2, 44100, 2, 4), "engine: a change of rate, channels or sample type needs a new output");
        check(EnginePlan.bufferFrames(48000) == 72000 && EnginePlan.primed(14400, 48000, false) && !EnginePlan.primed(14399, 48000, false) && EnginePlan.primed(10, 48000, true), "engine: buffer 1.5 s, ready at 300 ms or at the end of a short track");
        check(EnginePlan.writerWaitMs(72000, 48000, 72000, false) == 100 && EnginePlan.writerWaitMs(37000, 48000, 72000, false) == 20 && EnginePlan.writerWaitMs(100, 48000, 72000, false) == 5 && EnginePlan.writerWaitMs(72000, 48000, 72000, true) == 5, "engine: the writer sleeps until about half the buffer has played (5-100 ms, 5 while a new output waits)");
        check(EnginePlan.drained(1000, 1000, 44100, 0) && !EnginePlan.drained(1000, 900, 44100, 0) && EnginePlan.drained(1000, 900, 44100, 1300) && !EnginePlan.drained(100000, 90000, 44100, 5000), "engine: drained at the last frame, or a head stuck a hair short for 1.2 s");
        check(EnginePlan.starved(true, true, 0) && !EnginePlan.starved(false, true, 0) && !EnginePlan.starved(true, false, 0) && !EnginePlan.starved(true, true, 5) && EnginePlan.recovered(11025, 44100) && !EnginePlan.recovered(11024, 44100), "engine: starving = playing, more to come, nothing queued; recovered at 250 ms");
        check(EnginePlan.nextDue(false, 200000, 180000) && !EnginePlan.nextDue(false, 200000, 100000) && !EnginePlan.nextDue(true, 200000, 199000) && EnginePlan.nextDue(false, 20000, 0) && !EnginePlan.nextDue(false, 0, 0), "engine: the next track is opened in the last 25 s (at once for a short one)");
        check(EnginePlan.seekIsStart(0) && EnginePlan.seekIsStart(19) && !EnginePlan.seekIsStart(20), "engine: a seek to the very start applies the pre-skip again");
        EnginePlan.Memo m = new EnginePlan.Memo();
        check(m.allow("a") && EnginePlan.refusal(true, false, true, 30).isEmpty(), "memo: allowed at first");
        m.unsupported("a");
        check(!m.allow("a") && m.allow("b") && !m.off(), "memo: an unsupported track goes to MediaPlayer, without counting as a failure");
        m.failed("b", false);
        check(m.allow("b"), "memo: a network failure does not blame the engine");
        m.failed("b", true); m.failed("c", true);
        check(!m.allow("b") && !m.off(), "memo: blamed tracks are remembered");
        m.worked();
        m.failed("d", true); m.failed("e", true);
        check(!m.off(), "memo: a success starts the count again");
        m.failed("f", true);
        check(m.off() && !m.allow("zzz"), "memo: three blamed failures in a row switch the engine off for the session");
        check(EnginePlan.refusal(false, false, true, 30).equals("disabled") && EnginePlan.refusal(true, true, true, 30).equals("station") && EnginePlan.refusal(true, false, true, 23).startsWith("android") && EnginePlan.refusal(true, false, false, 30).equals("failed before"), "engine: the reasons for taking MediaPlayer");
    }
}
