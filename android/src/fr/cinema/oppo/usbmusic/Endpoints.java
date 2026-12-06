package fr.cinema.oppo.usbmusic;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CompletionService;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * The addresses a paired server can be reached at: "lan" (the home network), "wan6" (IPv6) and "wan" (the router's public
 * address or the owner's DDNS name), each "host:port" or "[v6]:port" or absent. The server tells them in every hello.
 * Choosing one is a race ("happy eyeballs"): the candidates are tried one after the other, the next one starting
 * after a short head start (or at once when the earlier ones failed), and the first to complete a pinned mutual-TLS
 * hello wins. The winner is remembered and used until it fails or the network changes. No Android classes.
 */
final class Endpoints {
    /** True when a pinned mutual-TLS hello on this address succeeded (anything else: false or an exception). */
    interface Prober { boolean probe(String endpoint) throws Exception; }

    static final long HEAD_START_MS = 300;

    final String lan, wan, wan6;

    Endpoints(String lan, String wan, String wan6) {
        this.lan = clean(lan);
        this.wan = clean(wan);
        this.wan6 = clean(wan6);
    }

    /** "host:port" or "[v6]:port" with a port, and nothing that could be anything else; else null. */
    static String clean(String s) {
        if (s == null) return null;
        s = s.trim();
        if (!s.matches("(\\[[0-9A-Fa-f:.]+\\]|[A-Za-z0-9.\\-]+):[0-9]{1,5}")) return null;
        int port = Integer.parseInt(s.substring(s.lastIndexOf(':') + 1));
        return port >= 1 && port <= 65535 ? s : null;
    }

    /** True when the host of an endpoint is a name (a DDNS name: box, synology.me, DuckDNS...), not an IP literal. */
    static boolean isHostname(String endpoint) {
        if (endpoint == null || endpoint.startsWith("[")) return false;
        int i = endpoint.lastIndexOf(':');
        String host = i < 0 ? endpoint : endpoint.substring(0, i);
        return !host.isEmpty() && !host.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}");
    }

    /** Looks a name up (the platform's resolver: Java's own cache, nothing kept here). */
    interface Resolver { void resolve(String host) throws Exception; }

    /**
     * A name is looked up again at every connection attempt, never kept: a DDNS name follows the home address. The lookup has
     * no timeout of its own, so it runs on the pool and is given up after timeoutMs (the race must not wait for a resolver
     * that hangs). IP literals are always fine.
     */
    static boolean resolvable(String endpoint, long timeoutMs, ExecutorService pool, final Resolver resolver) {
        if (!isHostname(endpoint)) return true;
        final String host = endpoint.substring(0, endpoint.lastIndexOf(':'));
        Future<Boolean> f = pool.submit(() -> { try { resolver.resolve(host); return true; } catch (Exception e) { return false; } });
        try {
            return f.get(timeoutMs, TimeUnit.MILLISECONDS);
        } catch (Exception e) {
            f.cancel(true);
            if (e instanceof InterruptedException) Thread.currentThread().interrupt();
            return false;
        }
    }

    boolean isEmpty() { return lan == null && wan == null && wan6 == null; }

    /** The candidates in the order they are started: the last winner first when there is one, then the home network, IPv6, the public address. */
    List<String> order(String lastWinner) {
        List<String> out = new ArrayList<>();
        if (lastWinner != null && all().contains(lastWinner)) out.add(lastWinner);
        for (String e : all()) if (!out.contains(e)) out.add(e);
        return out;
    }

    List<String> all() {
        List<String> out = new ArrayList<>();
        if (lan != null) out.add(lan);
        if (wan6 != null) out.add(wan6);
        if (wan != null) out.add(wan);
        return out;
    }

    /** "lan", "wan6" or "wan" for an address of this set, else "". */
    String kind(String endpoint) {
        if (endpoint == null) return "";
        if (endpoint.equals(lan)) return "lan";
        if (endpoint.equals(wan6)) return "wan6";
        if (endpoint.equals(wan)) return "wan";
        return "";
    }

    /**
     * Races the candidates: the first starts at once, each next one after headStartMs, or sooner when everything started
     * before it has already failed. Returns the first address whose probe said true, or null when none did within timeoutMs.
     * The probes still running are cancelled (interrupted).
     */
    static String race(List<String> candidates, final long headStartMs, long timeoutMs, ExecutorService pool, final Prober prober) {
        return race(candidates, headStartMs, timeoutMs, pool, prober, null);
    }

    /** What happened at one address: ok, how long the attempt took, and why it failed ("cancelled" when the race ended before it answered). */
    interface Observer { void done(String endpoint, boolean ok, long ms, String error); }

    static String describe(Throwable e) {
        return e.getMessage() == null ? e.getClass().getSimpleName() : e.getClass().getSimpleName() + ": " + e.getMessage();
    }

    /** As race, and the observer hears of every address that was tried: its outcome and duration, or "cancelled" (no answer when the race ended). */
    static String race(List<String> candidates, final long headStartMs, long timeoutMs, ExecutorService pool, final Prober prober, final Observer observer) {
        if (candidates.isEmpty()) return null;
        final java.util.Set<String> reported = java.util.Collections.synchronizedSet(new java.util.HashSet<String>());
        final long[] startedAt = new long[candidates.size()];
        CompletionService<String> done = new ExecutorCompletionService<>(pool);
        List<Future<String>> started = new ArrayList<>();
        long begin = System.nanoTime(), deadline = begin + TimeUnit.MILLISECONDS.toNanos(timeoutMs);
        long nextStart = begin;
        int finished = 0;
        try {
            while (true) {
                long now = System.nanoTime();
                if (now >= deadline) return null;
                if (started.size() < candidates.size() && (now >= nextStart || finished >= started.size())) {
                    final int idx = started.size();
                    final String ep = candidates.get(idx);
                    startedAt[idx] = System.nanoTime();
                    started.add(done.submit(() -> {
                        long t0 = System.nanoTime();
                        try {
                            boolean ok = prober.probe(ep);
                            if (observer != null) { reported.add(ep); observer.done(ep, ok, (System.nanoTime() - t0) / 1000000, ok ? null : "refused"); }
                            return ok ? ep : null;
                        } catch (Exception e) {
                            if (observer != null && !(e instanceof InterruptedException)) { reported.add(ep); observer.done(ep, false, (System.nanoTime() - t0) / 1000000, describe(e)); }       // an interrupt is the race ending: reported as cancelled
                            return null;
                        }
                    }));
                    nextStart = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(headStartMs);
                    continue;
                }
                long until = started.size() < candidates.size() ? Math.min(nextStart, deadline) : deadline;
                Future<String> f = done.poll(Math.max(1, TimeUnit.NANOSECONDS.toMillis(until - now)), TimeUnit.MILLISECONDS);
                if (f == null) continue;
                finished++;
                String r;
                try { r = f.get(); } catch (Exception e) { r = null; }
                if (r != null) return r;
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        } finally {
            long end = System.nanoTime();
            for (int i = 0; i < started.size(); i++) {
                started.get(i).cancel(true);
                String ep = candidates.get(i);
                if (observer != null && reported.add(ep)) observer.done(ep, false, (end - startedAt[i]) / 1000000, "cancelled: no answer");
            }
        }
    }

    /** What the app keeps between requests: the set, the last winner. Thread-safe. */
    static final class Chooser {
        private Endpoints set = new Endpoints(null, null, null);
        private String winner;
        synchronized void set(Endpoints e) {
            set = e;
            if (winner != null && !e.all().contains(winner)) winner = null;      // an address the server no longer lists
        }

        synchronized Endpoints endpoints() { return set; }

        synchronized String current() { return winner; }

        /** The winner is not good any more (a request failed): the next one races again. */
        synchronized void failed() { winner = null; }

        /** Another network: what won on the old one says nothing about this one. */
        synchronized void networkChanged() { winner = null; }

        synchronized void won(String ep) { winner = ep; }

        /** The winner, or a new race (blocking; null when nothing answered). */
        String choose(ExecutorService pool, Prober prober, long timeoutMs) { return choose(pool, prober, timeoutMs, null); }

        String choose(ExecutorService pool, Prober prober, long timeoutMs, Observer observer) {
            List<String> order;
            synchronized (this) {
                if (winner != null) return winner;
                order = set.order(null);
            }
            String w = race(order, HEAD_START_MS, timeoutMs, pool, prober, observer);
            synchronized (this) {
                if (w != null && set.all().contains(w)) winner = w;
                return w;
            }
        }

        synchronized List<String> snapshot() { return Collections.unmodifiableList(set.all()); }
    }
}
