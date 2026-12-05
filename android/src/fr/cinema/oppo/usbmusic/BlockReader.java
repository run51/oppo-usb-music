package fr.cinema.oppo.usbmusic;

import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * Random access to a file of known size by fixed blocks (Range requests) with a read-ahead: the block asked for, then the
 * next few, are fetched in the background; the last blocks are kept for the player's small back-steps. No Android classes.
 */
final class BlockReader {
    interface Fetcher {
        /** Bytes [start, start+len) of the file (fewer only at its end). */
        byte[] fetch(long start, int len) throws IOException;
    }

    private final Fetcher fetcher;
    private final long size;
    private final int block, keep, ahead;
    private final ExecutorService pool;
    private final long timeoutMs;
    private final LinkedHashMap<Long, Future<byte[]>> blocks = new LinkedHashMap<Long, Future<byte[]>>(16, 0.75f, true) {
        @Override protected boolean removeEldestEntry(Map.Entry<Long, Future<byte[]>> e) {
            if (size() <= keep) return false;
            e.getValue().cancel(true);                       // an evicted block still being fetched must not hold a connection
            return true;
        }
    };
    private boolean closed;

    BlockReader(Fetcher fetcher, long size, int block, int keep, int ahead, ExecutorService pool, long timeoutMs) {
        this.fetcher = fetcher;
        this.size = size;
        this.block = block;
        this.keep = Math.max(keep, ahead + 2);
        this.ahead = ahead;
        this.pool = pool;
        this.timeoutMs = timeoutMs;
    }

    long size() { return size; }

    /** A block already in hand (the answer that told the size). */
    synchronized void preload(long index, final byte[] data) {
        java.util.concurrent.CompletableFuture<byte[]> done = new java.util.concurrent.CompletableFuture<>();
        done.complete(data);
        blocks.put(index, done);
    }

    private synchronized Future<byte[]> future(final long index) {
        Future<byte[]> f = blocks.get(index);
        if (f == null) {
            final long from = index * block;
            final int len = (int) Math.min(block, size - from);
            f = pool.submit(() -> {
                byte[] d = fetcher.fetch(from, len);
                if (d.length < len) throw new IOException("short_block");
                return d;
            });
            blocks.put(index, f);
        }
        return f;
    }

    private synchronized void forget(long index, Future<byte[]> f) {
        if (blocks.get(index) == f) blocks.remove(index);
    }

    /** Like MediaDataSource.readAt: up to the end of the block holding pos; -1 at or after the end of the file. */
    int readAt(long pos, byte[] out, int off, int n) throws IOException {
        if (n == 0) return 0;
        if (pos >= size) return -1;
        long index = pos / block;
        Future<byte[]> f;
        synchronized (this) {
            if (closed) throw new IOException("closed");
            f = future(index);
            long last = (size - 1) / block;
            for (long i = index + 1; i <= Math.min(last, index + ahead); i++) future(i);
        }
        byte[] data;
        try {
            data = f.get(timeoutMs, TimeUnit.MILLISECONDS);
        } catch (ExecutionException e) {
            forget(index, f);
            throw e.getCause() instanceof IOException ? (IOException) e.getCause() : new IOException(String.valueOf(e.getCause()));
        } catch (TimeoutException e) {
            f.cancel(true);
            forget(index, f);
            throw new IOException("stalled");
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted");
        } catch (java.util.concurrent.CancellationException e) {
            forget(index, f);
            throw new IOException("closed");
        }
        int inBlock = (int) (pos - index * block);
        int count = Math.min(n, data.length - inBlock);
        System.arraycopy(data, inBlock, out, off, count);
        return count;
    }

    synchronized void close() {
        closed = true;
        for (Future<byte[]> f : blocks.values()) f.cancel(true);
        blocks.clear();
    }
}
