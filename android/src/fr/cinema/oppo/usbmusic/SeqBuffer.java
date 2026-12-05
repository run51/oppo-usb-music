package fr.cinema.oppo.usbmusic;

import java.io.IOException;
import java.io.InputStream;

/**
 * Sequential source for a converted stream (progressive FLAC of unknown size) under a player that reads by position.
 * A reader thread pulls the stream into a window: at most readAhead bytes beyond the last byte served (so that a long
 * track is not downloaded at once, on mobile data), and keepBehind bytes before it (a player re-reads the start of the
 * stream while it parses it). A read before the window is an error: the player cannot seek a stream of unknown size.
 * No Android classes.
 */
final class SeqBuffer {
    private final InputStream in;
    private final int readAhead, keepBehind;
    private final Object lock = new Object();
    private byte[] buf = new byte[1 << 16];
    private long start;            // absolute offset of buf[0]
    private int len;               // bytes held
    private long consumed;         // end of the last read served
    private boolean eof, closed;
    private IOException failure;
    private Thread reader;
    private long waitMs = 60000;

    SeqBuffer(InputStream in, int readAhead, int keepBehind) {
        this.in = in;
        this.readAhead = readAhead;
        this.keepBehind = keepBehind;
    }

    void setTimeout(long ms) { waitMs = ms; }

    private void startReader() {
        if (reader != null) return;
        reader = new Thread(this::pump, "seq-reader");
        reader.setDaemon(true);
        reader.start();
    }

    private void pump() {
        byte[] chunk = new byte[1 << 16];
        try {
            while (true) {
                synchronized (lock) {
                    while (!closed && start + len - consumed >= readAhead) lock.wait();
                    if (closed) return;
                }
                int n = in.read(chunk);
                synchronized (lock) {
                    if (closed) return;
                    if (n < 0) { eof = true; lock.notifyAll(); return; }
                    if (len + n > buf.length) {
                        byte[] nb = new byte[Math.max(buf.length * 2, len + n)];
                        System.arraycopy(buf, 0, nb, 0, len);
                        buf = nb;
                    }
                    System.arraycopy(chunk, 0, buf, len, n);
                    len += n;
                    trim();
                    lock.notifyAll();
                }
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } catch (IOException e) {
            synchronized (lock) { failure = e; lock.notifyAll(); }
        }
    }

    /** Drops what is further behind the last read than keepBehind (in blocks, to avoid copying at every read). */
    private void trim() {
        long drop = consumed - keepBehind - start;
        if (drop >= 1 << 16) {
            int d = (int) Math.min(drop, len);
            System.arraycopy(buf, d, buf, 0, len - d);
            start += d;
            len -= d;
        }
    }

    /** Like MediaDataSource.readAt: bytes read, -1 at the end of the stream. Blocks until data (or the end, a failure, close). */
    int readAt(long pos, byte[] out, int off, int size) throws IOException {
        if (size == 0) return 0;
        synchronized (lock) {
            startReader();
            if (pos < start) throw new IOException("seq_rewind");
            long deadline = System.currentTimeMillis() + waitMs;
            while (true) {
                if (closed) throw new IOException("closed");
                long end = start + len;
                if (pos < end) {
                    int n = (int) Math.min(size, end - pos);
                    System.arraycopy(buf, (int) (pos - start), out, off, n);
                    consumed = Math.max(consumed, pos + n);
                    trim();
                    lock.notifyAll();
                    return n;
                }
                if (eof) return -1;
                if (failure != null) throw failure;
                consumed = Math.max(consumed, Math.min(pos, end));
                long left = deadline - System.currentTimeMillis();
                if (left <= 0) throw new IOException("stalled");
                lock.notifyAll();
                try { lock.wait(left); } catch (InterruptedException e) { Thread.currentThread().interrupt(); throw new IOException("interrupted"); }
            }
        }
    }

    /** Bytes the reader holds beyond the last read: what the player has in advance. */
    long buffered() {
        synchronized (lock) { return start + len - consumed; }
    }

    /**
     * Never blocks the caller (the player's thread may be the main one): the waiting readers are woken at once, and the
     * stream is closed on a thread of its own (closing an HTTP body that is still being sent can take network time, and
     * on the main thread it is not even allowed).
     */
    void close() {
        synchronized (lock) {
            if (closed) return;
            closed = true;
            lock.notifyAll();
        }
        Thread t = new Thread(() -> { try { in.close(); } catch (Throwable ignored) { /* closing */ } }, "seq-close");
        t.setDaemon(true);
        t.start();
    }
}
