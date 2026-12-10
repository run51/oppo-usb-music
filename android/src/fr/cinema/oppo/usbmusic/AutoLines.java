package fr.cinema.oppo.usbmusic;

import java.util.Locale;

/** The text lines the car's now-playing page shows (Android-free, so it is checked on a plain JVM). */
final class AutoLines {
    private AutoLines() { }

    /** "Artist — Album": both when both are known, else the one that is. */
    static String subtitle(String artist, String album) {
        String a = artist == null ? "" : artist.trim(), b = album == null ? "" : album.trim();
        if (!a.isEmpty() && !b.isEmpty()) return a.equalsIgnoreCase(b) ? a : a + " — " + b;
        return a.isEmpty() ? b : a;
    }

    /** The file's own quality: "FLAC 24/96", "FLAC 16/44.1", "MP3"; empty when the format is unknown. */
    static String quality(String format, int bits, int rate) {
        if (format == null || format.trim().isEmpty()) return "";
        String f = format.trim().toUpperCase(Locale.ROOT);
        if (bits <= 0 || rate <= 0) return f;
        return f + " " + bits + "/" + (rate % 1000 == 0 ? "" + rate / 1000 : String.format(Locale.ROOT, "%.1f", rate / 1000.0));
    }

    /** The line under the artist: the file's quality first, then where the sound comes from. */
    static String detail(String quality, String source) {
        String q = quality == null ? "" : quality, s = source == null ? "" : source;
        return q.isEmpty() ? s : s.isEmpty() ? q : q + " · " + s;
    }

    /** The subtitle line with the quality at its end: "Artist \u2014 Album \u00b7 FLAC 24/96". */
    static String withQuality(String line, String quality) {
        String l = line == null ? "" : line, q = quality == null ? "" : quality;
        return q.isEmpty() ? l : l.isEmpty() ? q : l + " \u00b7 " + q;
    }
}
