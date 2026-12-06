package fr.cinema.oppo.usbmusic;

import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Set;

/**
 * The car's voice and text search: matches a spoken query against album titles, artists and station names, with no server route
 * (the server has no search for the phone: the app matches the library it already has, or the downloaded albums when there is none).
 * No Android classes: checked by android/test/LogicTest.java.
 */
final class AutoSearch {
    private AutoSearch() {}

    static final int MAX_HITS = 20;

    /** The text to look for: the spoken query, or when it is empty what the assistant sent as focus (artist, album, title). */
    static String text(String query, String artist, String album, String title) {
        if (query != null && !query.trim().isEmpty()) return query.trim();
        StringBuilder b = new StringBuilder();
        for (String s : new String[] { artist, album, title }) if (s != null && !s.trim().isEmpty()) b.append(b.length() > 0 ? " " : "").append(s.trim());
        return b.toString();
    }

    private static final class Scored<T> {
        final T item; final int score; final int order;
        Scored(T item, int score, int order) { this.item = item; this.score = score; this.order = order; }
    }

    /** Words of the query all found in artist + title, best first (title or artist equal to the query, then starting with it, then the rest; downloaded ones a little ahead). */
    static List<AutoTree.Album> albums(String query, List<AutoTree.Album> all, Set<String> heldIds) {
        final String q = AutoTree.fold(query);
        List<AutoTree.Album> out = new ArrayList<>();
        if (q.isEmpty()) return out;
        String[] words = q.split(" ");
        List<Scored<AutoTree.Album>> hits = new ArrayList<>();
        int n = 0;
        for (AutoTree.Album a : all) {
            String t = AutoTree.fold(a.title), r = AutoTree.fold(a.artist), hay = " " + r + " " + t + " ";
            boolean every = true;
            for (String w : words) if (!hay.contains(w)) { every = false; break; }
            if (!every) { n++; continue; }
            int s = 10;
            if (t.equals(q)) s += 100;
            if (r.equals(q)) s += 80;
            if ((r + " " + t).equals(q) || (t + " " + r).equals(q)) s += 120;
            if (t.startsWith(q)) s += 50;
            if (r.startsWith(q)) s += 40;
            for (String w : words) if (hay.contains(" " + w + " ")) s += 5;
            if (heldIds != null && heldIds.contains(a.id)) s += 5;
            hits.add(new Scored<>(a, s, n++));
        }
        Collections.sort(hits, new Comparator<Scored<AutoTree.Album>>() {
            @Override public int compare(Scored<AutoTree.Album> x, Scored<AutoTree.Album> y) { return x.score != y.score ? y.score - x.score : x.order - y.order; }
        });
        for (Scored<AutoTree.Album> h : hits) if (out.size() < MAX_HITS) out.add(h.item);
        return out;
    }

    /** Stations whose name holds every word of the query, equal names first. */
    static List<AutoTree.Station> stations(String query, List<AutoTree.Station> all) {
        final String q = AutoTree.fold(query);
        List<AutoTree.Station> out = new ArrayList<>();
        if (q.isEmpty()) return out;
        String[] words = q.split(" ");
        List<AutoTree.Station> exact = new ArrayList<>(), rest = new ArrayList<>();
        for (AutoTree.Station s : all) {
            String name = AutoTree.fold(s.name), hay = " " + name + " ";
            boolean every = true;
            for (String w : words) if (!hay.contains(w)) { every = false; break; }
            if (!every) continue;
            (name.equals(q) ? exact : rest).add(s);
        }
        out.addAll(exact);
        out.addAll(rest);
        return out.size() > MAX_HITS ? new ArrayList<>(out.subList(0, MAX_HITS)) : out;
    }

    /** Hits whose artist is exactly what was asked for ("play Miles Davis"), at most max, in hit order; just the top hit when the query names no artist. */
    static List<AutoTree.Album> artistGroup(String query, List<AutoTree.Album> hits, int max) {
        String q = AutoTree.fold(query);
        List<AutoTree.Album> out = new ArrayList<>();
        for (AutoTree.Album a : hits) if (out.size() < max && AutoTree.fold(a.artist).equals(q)) out.add(a);
        if (out.isEmpty() && !hits.isEmpty()) out.add(hits.get(0));
        return out;
    }
}
