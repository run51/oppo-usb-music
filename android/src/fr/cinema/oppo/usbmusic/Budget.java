package fr.cinema.oppo.usbmusic;

import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.function.Predicate;

/**
 * Gives a network attempt a time budget when something else can be shown instead (a kept copy, the downloads). The attempt runs on
 * the pool and is never cancelled: when it has not answered within the budget the caller gets "timed out" at once and serves the
 * fallback, and when the attempt answers later (and the answer is good) onLate runs, so that the screen can switch to the live
 * server. onTimeout runs under the same lock as the attempt's delivery: an answer can never be "late" before the timeout has
 * been recorded. No Android classes.
 */
final class Budget {
    private Budget() {}

    static final class Outcome<T> {
        final T value;               // the attempt's answer (null: it failed, or it timed out)
        final boolean timedOut;
        Outcome(T value, boolean timedOut) { this.value = value; this.timedOut = timedOut; }
    }

    static <T> Outcome<T> call(ExecutorService pool, final Callable<T> net, long budgetMs, final Predicate<T> good,
                               Runnable onTimeout, final Runnable onLate) {
        final Object lock = new Object();
        final int[] state = {0};                       // 0 pending, 1 delivered, 2 timed out
        final Object[] box = new Object[1];
        final CountDownLatch done = new CountDownLatch(1);
        pool.execute(() -> {
            T v = null;
            try { v = net.call(); } catch (Throwable e) { v = null; }
            boolean late = false;
            synchronized (lock) {
                if (state[0] == 0) { state[0] = 1; box[0] = v; } else late = true;
            }
            if (late) { if (v != null && good.test(v) && onLate != null) onLate.run(); }
            else done.countDown();
        });
        try { done.await(budgetMs, TimeUnit.MILLISECONDS); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        synchronized (lock) {
            if (state[0] == 1) {
                @SuppressWarnings("unchecked") T v = (T) box[0];
                return new Outcome<>(v, false);
            }
            if (state[0] == 0) { state[0] = 2; if (onTimeout != null) onTimeout.run(); }
        }
        return new Outcome<>(null, true);
    }
}
