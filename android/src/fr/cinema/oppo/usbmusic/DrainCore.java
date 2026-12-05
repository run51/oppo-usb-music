package fr.cinema.oppo.usbmusic;

import java.util.concurrent.atomic.AtomicBoolean;

/**
 * The loop of the download worker, with no Android classes (checked by android/test): one worker at a time; it goes through the
 * queue job by job; when it stops because the queue looked empty or it was cancelled it looks again after letting go of the
 * "running" flag, so that a job queued in between (the wake-up that start() dropped because the flag was still set) or a
 * queue that outlived a cancelled job (the current album was removed) is not left standing. A worker that stops to wait
 * (Wi-Fi, network, not paired) does not restart itself: waiting() says how to come back.
 */
final class DrainCore {
    private DrainCore() {}

    interface Stop { boolean stopped(); }

    interface Host {
        boolean empty();              // the queue has nothing left
        boolean cancelled();          // the user cancelled / removed the current album
        void clearCancel();
        /** Runs the first job. True: it is finished (and out of the queue); false: it must wait. */
        boolean step();
        void finished();              // each time the worker lets go
        void waiting();               // the worker stopped to wait for something: arrange for a later resume
    }

    static void drain(AtomicBoolean running, Stop stop, Host h) {
        while (true) {
            if (!running.compareAndSet(false, true)) return;
            h.clearCancel();
            boolean wait = false;
            try {
                while (!h.cancelled() && !stopped(stop)) {
                    if (h.empty()) break;
                    if (!h.step()) { wait = true; break; }
                }
            } finally {
                h.finished();
                running.set(false);
            }
            if (wait) { h.waiting(); return; }
            if (stopped(stop) || h.empty()) return;           // else: the queue got something since, or a cancel left some: again
        }
    }

    private static boolean stopped(Stop stop) { return stop != null && stop.stopped(); }
}
