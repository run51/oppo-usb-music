package fr.cinema.oppo.usbmusic;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Random;

/** The phone queue's edits (play next, add, remove, move, shuffle) and the repeat modes, on any list: plain JVM, checked by android/test. */
final class QueueOps {
    private QueueOps() {}

    static final int OFF = 0, ALL = 1, ONE = 2;

    static int repeatFrom(String s) { return "all".equals(s) ? ALL : "one".equals(s) ? ONE : OFF; }

    static String repeatName(int r) { return r == ALL ? "all" : r == ONE ? "one" : "off"; }

    /** Inserts after the playing item (an empty queue: at the start); returns the index of the playing item (unchanged). */
    static <T> int insertNext(List<T> q, int index, List<T> items) {
        int at = q.isEmpty() ? 0 : Math.min(q.size(), index + 1);
        q.addAll(at, items);
        return q.isEmpty() ? 0 : index;
    }

    static <T> int append(List<T> q, int index, List<T> items) {
        q.addAll(items);
        return index;
    }

    /** Removes the item at pos; returns the new index of the playing item, or -1 when the playing item itself went. */
    static <T> int remove(List<T> q, int index, int pos) {
        if (pos < 0 || pos >= q.size()) return index;
        q.remove(pos);
        if (pos == index) return -1;
        return pos < index ? index - 1 : index;
    }

    /** Moves the item at `from` to `to`; returns the playing item's new index. */
    static <T> int move(List<T> q, int index, int from, int to) {
        if (from < 0 || from >= q.size() || to < 0 || to >= q.size() || from == to) return index;
        T x = q.remove(from);
        q.add(to, x);
        if (index == from) return to;
        if (from < index && to >= index) return index - 1;
        if (from > index && to <= index) return index + 1;
        return index;
    }

    /** Shuffles what comes after the playing item. */
    static <T> void shuffleRest(List<T> q, int index, Random rnd) {
        if (index + 1 >= q.size()) return;
        List<T> rest = new ArrayList<>(q.subList(index + 1, q.size()));
        Collections.shuffle(rest, rnd);
        for (int i = 0; i < rest.size(); i++) q.set(index + 1 + i, rest.get(i));
    }

    /**
     * The index to play after the current one ended (or "next" was pressed): -1 for the end of the queue.
     * ONE repeats the current one when it ended by itself (auto); a press of "next" still moves on.
     */
    static int next(int size, int index, int repeat, boolean auto) {
        if (size <= 0) return -1;
        if (repeat == ONE && auto) return index;
        if (index + 1 < size) return index + 1;
        return repeat == OFF ? -1 : 0;
    }
}
