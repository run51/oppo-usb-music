package fr.cinema.oppo.usbmusic;

/**
 * What a track's own headers say about where its sound starts and ends, in frames of the decoder's output (plain Java, no
 * Android class; checked against real ffmpeg files by android/test). Three containers are read here:
 * - FLAC: STREAMINFO (rate, channels, depth, total samples). Lossless: nothing to trim, the total only caps the end.
 * - Opus in Ogg: OpusHead (pre-skip) and the granule position of the last Ogg page (what the encoder cut off the last packet).
 * - MP3: the Xing/Info header with its LAME tag (encoder delay and padding, total frames).
 * Anything the headers do not say stays unknown (-1): the caller then trims nothing rather than guessing.
 */
final class GaplessInfo {
    private GaplessInfo() {}

    /** Decoder-side delay of an MPEG audio decoder (the synthesis filter bank): the LAME tag counts the encoder's delay only. */
    static final int MP3_DECODER_DELAY = 529;

    /** The result of reading a header. skip: frames to drop from the start of the decoded output; valid: frames to keep after that (-1 unknown). */
    static final class Plan {
        final String codec;                 // "flac", "opus" or "mp3"
        final int rate, channels, bits;     // the decoder's output rate (Opus: always 48000), channels, container bit depth (0 unknown)
        final long skip;
        final long valid;
        Plan(String codec, int rate, int channels, int bits, long skip, long valid) {
            this.codec = codec; this.rate = rate; this.channels = channels; this.bits = bits; this.skip = skip; this.valid = valid;
        }
        /** True when the headers gave something to trim by (a start skip or an exact length). */
        boolean trims() { return skip > 0 || valid >= 0; }
        @Override public String toString() { return codec + " " + rate + "/" + channels + "ch skip=" + skip + " valid=" + valid; }
    }

    private static int u(byte[] b, int i) { return b[i] & 255; }
    private static long le32(byte[] b, int i) { return u(b, i) | (u(b, i + 1) << 8) | (u(b, i + 2) << 16) | ((long) u(b, i + 3) << 24); }
    private static int le16(byte[] b, int i) { return u(b, i) | (u(b, i + 1) << 8); }
    private static long le64(byte[] b, int i) { return le32(b, i) | (le32(b, i + 4) << 32); }
    private static long be32(byte[] b, int i) { return ((long) u(b, i) << 24) | (u(b, i + 1) << 16) | (u(b, i + 2) << 8) | u(b, i + 3); }

    /** Bytes taken by an ID3v2 tag at the start (0 when there is none or it is cut). */
    static int id3Length(byte[] b, int len) {
        if (len < 10 || b[0] != 'I' || b[1] != 'D' || b[2] != '3') return 0;
        for (int i = 6; i < 10; i++) if ((b[i] & 0x80) != 0) return 0;
        int size = (u(b, 6) << 21) | (u(b, 7) << 14) | (u(b, 8) << 7) | u(b, 9);
        return 10 + size + ((b[5] & 0x10) != 0 ? 10 : 0);
    }

    // ---------------------------------------------------------------- FLAC

    /** STREAMINFO of a FLAC file (an ID3v2 tag in front is skipped); null when the bytes do not show one. valid is -1 when the total is unknown (0). */
    static Plan flac(byte[] b, int len) {
        int o = id3Length(b, len);
        if (o + 4 + 4 + 34 > len || b[o] != 'f' || b[o + 1] != 'L' || b[o + 2] != 'a' || b[o + 3] != 'C') return null;
        int h = o + 4;
        if ((b[h] & 0x7f) != 0 || u(b, h + 1) != 0 || u(b, h + 2) != 0 || u(b, h + 3) != 34) return null;      // the first block is STREAMINFO, 34 bytes
        int d = h + 4;
        int rate = (u(b, d + 10) << 12) | (u(b, d + 11) << 4) | (u(b, d + 12) >> 4);
        int channels = ((u(b, d + 12) >> 1) & 7) + 1;
        int bits = (((u(b, d + 12) & 1) << 4) | (u(b, d + 13) >> 4)) + 1;
        long total = ((long) (u(b, d + 13) & 15) << 32) | be32(b, d + 14);
        if (rate <= 0) return null;
        return new Plan("flac", rate, channels, bits, 0, total > 0 ? total : -1);
    }

    // ---------------------------------------------------------------- Opus in Ogg

    /** OpusHead in the first page: channels and pre-skip. valid stays unknown until the last granule is known (see opus(head, tail)). */
    static Plan opusHead(byte[] b, int len) {
        int lim = Math.min(len, 1024) - 19;
        for (int i = 0; i <= lim; i++) {
            if (b[i] == 'O' && b[i + 1] == 'p' && b[i + 2] == 'u' && b[i + 3] == 's' && b[i + 4] == 'H' && b[i + 5] == 'e' && b[i + 6] == 'a' && b[i + 7] == 'd') {
                int ch = u(b, i + 9);
                if ((u(b, i + 8) & 0xf0) != 0 || ch < 1) return null;           // the version's major part is 0
                return new Plan("opus", 48000, ch, 16, le16(b, i + 10), -1);
            }
        }
        return null;
    }

    /**
     * The granule position of the last Ogg page of a file, from its final bytes: the page must end exactly where the bytes end
     * (so a stray "OggS" inside audio data is never taken for a page). -1 when none is found or the position is "no packet ends here".
     */
    static long oggLastGranule(byte[] t, int len) {
        for (int p = len - 27; p >= 0; p--) {
            if (t[p] != 'O' || t[p + 1] != 'g' || t[p + 2] != 'g' || t[p + 3] != 'S' || t[p + 4] != 0) continue;
            int segs = u(t, p + 26);
            int hdr = 27 + segs;
            if (p + hdr > len) continue;
            int payload = 0;
            for (int i = 0; i < segs; i++) payload += u(t, p + 27 + i);
            if (p + hdr + payload != len) continue;
            long g = le64(t, p + 6);
            return g < 0 ? -1 : g;
        }
        return -1;
    }

    /** The Opus plan: skip = pre-skip, valid = last granule - pre-skip (-1 when the tail gave no granule). */
    static Plan opus(byte[] head, int headLen, byte[] tail, int tailLen) {
        Plan h = opusHead(head, headLen);
        if (h == null) return null;
        long g = tail == null ? -1 : oggLastGranule(tail, tailLen);
        long valid = g > h.skip ? g - h.skip : -1;
        return new Plan("opus", 48000, h.channels, 16, h.skip, valid);
    }

    // ---------------------------------------------------------------- MP3

    private static final int[][] MP3_RATES = { { 11025, 12000, 8000 }, { 0, 0, 0 }, { 22050, 24000, 16000 }, { 44100, 48000, 32000 } };       // by version id: 0 = MPEG 2.5, 2 = MPEG 2, 3 = MPEG 1

    /**
     * The first MPEG audio frame (after an ID3v2 tag), and its Xing/Info header with a LAME tag when there is one. Without that
     * tag nothing is known about the encoder delay: the plan has no skip and no length (valid -1), so there is nothing to trim by.
     * With it: skip = encoder delay + the decoder's own 529, valid = frames x samples per frame - delay - padding.
     * Returns null when no layer III frame is found in the first bytes.
     */
    static Plan mp3(byte[] b, int len) {
        int o = id3Length(b, len);
        int lim = Math.min(len - 4, o + 8192);
        for (int p = o; p < lim; p++) {
            if (u(b, p) != 0xff || (u(b, p + 1) & 0xe0) != 0xe0) continue;
            int ver = (u(b, p + 1) >> 3) & 3, layer = (u(b, p + 1) >> 1) & 3;
            int rateIdx = (u(b, p + 2) >> 2) & 3, brIdx = (u(b, p + 2) >> 4) & 15;
            if (ver == 1 || layer != 1 || rateIdx == 3 || brIdx == 0 || brIdx == 15) continue;      // not a layer III frame header: keep looking
            int rate = MP3_RATES[ver][rateIdx];
            boolean mono = ((u(b, p + 3) >> 6) & 3) == 3;
            int spf = ver == 3 ? 1152 : 576;
            int side = ver == 3 ? (mono ? 17 : 32) : (mono ? 9 : 17);
            int x = p + 4 + ((u(b, p + 1) & 1) == 0 ? 2 : 0) + side;                // after the header, the CRC when there is one, the side information
            if (x + 8 > len || !(tag(b, x, "Xing") || tag(b, x, "Info"))) return new Plan("mp3", rate, mono ? 1 : 2, 16, 0, -1);
            int flags = (int) be32(b, x + 4);
            int q = x + 8;
            long frames = -1;
            if ((flags & 1) != 0) { if (q + 4 > len) return new Plan("mp3", rate, mono ? 1 : 2, 16, 0, -1); frames = be32(b, q); q += 4; }
            if ((flags & 2) != 0) q += 4;
            if ((flags & 4) != 0) q += 100;
            if ((flags & 8) != 0) q += 4;
            int lame = q;                                                           // the LAME tag: 9 bytes of encoder name, 12 more, then delay and padding in 3 bytes
            if (frames <= 0 || lame + 24 > len || !(tag(b, lame, "LAME") || tag(b, lame, "Lavf") || tag(b, lame, "Lavc") || tag(b, lame, "GOGO"))) {
                return new Plan("mp3", rate, mono ? 1 : 2, 16, 0, -1);
            }
            int delay = (u(b, lame + 21) << 4) | (u(b, lame + 22) >> 4);
            int padding = ((u(b, lame + 22) & 15) << 8) | u(b, lame + 23);
            long total = frames * spf;
            long valid = total - delay - padding;
            if (valid <= 0 || delay > 2880 || padding > 4608) return new Plan("mp3", rate, mono ? 1 : 2, 16, 0, -1);        // nonsense: trust nothing
            return new Plan("mp3", rate, mono ? 1 : 2, 16, delay + MP3_DECODER_DELAY, valid);
        }
        return null;
    }

    private static boolean tag(byte[] b, int at, String s) {
        if (at + s.length() > b.length) return false;
        for (int i = 0; i < s.length(); i++) if (b[at + i] != s.charAt(i)) return false;
        return true;
    }
}
