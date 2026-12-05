package fr.cinema.oppo.usbmusic;

import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;

/** A ring of short event lines (non-fatal player errors, stream failures) and the assembly of a report within the server's size limit. No Android classes. */
final class DiagLog {
    static final int MAX_BYTES = 16 * 1024;
    private static final int MAX_LINE = 300;

    private final ArrayDeque<String> lines = new ArrayDeque<>();
    private final int capacity;

    DiagLog(int capacity) { this.capacity = Math.max(1, capacity); }

    synchronized void add(String line) {
        if (line == null) return;
        line = line.replaceAll("[\\p{Cntrl}&&[^\t]]", " ").trim();
        if (line.isEmpty()) return;
        if (line.length() > MAX_LINE) line = line.substring(0, MAX_LINE);
        lines.addLast(line);
        while (lines.size() > capacity) lines.removeFirst();
    }

    synchronized List<String> lines() { return new ArrayList<>(lines); }

    synchronized void load(String text) {
        lines.clear();
        if (text == null) return;
        for (String l : text.split("\n")) add(l);
    }

    synchronized String dump() {
        StringBuilder b = new StringBuilder();
        for (String l : lines) b.append(l).append('\n');
        return b.toString();
    }

    static int bytes(String s) { return s.getBytes(StandardCharsets.UTF_8).length; }

    /** The start of s within maxBytes of UTF-8, never cutting a character. */
    static String clipHead(String s, int maxBytes) {
        if (bytes(s) <= maxBytes) return s;
        int lo = 0, hi = s.length();
        while (lo < hi) {
            int mid = (lo + hi + 1) >>> 1;
            if (bytes(s.substring(0, mid)) <= maxBytes) lo = mid; else hi = mid - 1;
        }
        int end = lo;
        if (end > 0 && Character.isHighSurrogate(s.charAt(end - 1))) end--;
        return s.substring(0, end);
    }

    /**
     * header, then the trace (cut to half of the room), then as many of the newest events as fit: always within maxBytes.
     * The server refuses more than 16 KB; a report is not worth losing for being long.
     */
    static String compose(String header, String trace, List<String> events, int maxBytes) {
        String h = clipHead(header == null ? "" : header, maxBytes / 4);
        StringBuilder out = new StringBuilder(h);
        if (!h.endsWith("\n")) out.append('\n');
        if (trace != null && !trace.isEmpty()) {
            int room = (maxBytes - bytes(out.toString())) / 2;
            out.append(clipHead(trace, Math.max(0, room)));
            if (out.charAt(out.length() - 1) != '\n') out.append('\n');
        }
        List<String> keep = new ArrayList<>();
        int left = maxBytes - bytes(out.toString()) - 32;
        for (int i = events.size() - 1; i >= 0; i--) {
            int n = bytes(events.get(i)) + 1;
            if (n > left) break;
            keep.add(0, events.get(i));
            left -= n;
        }
        if (!keep.isEmpty()) {
            out.append("-- recent events --\n");
            for (String e : keep) out.append(e).append('\n');
        }
        return clipHead(out.toString(), maxBytes);
    }
}
