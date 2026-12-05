package fr.cinema.oppo.usbmusic;

import java.io.Closeable;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.security.SecureRandom;

/**
 * A live station played the way the platform plays any live HTTP stream: the relay's bytes are served on a loopback address (127.0.0.1,
 * a random port, a one-time unguessable path), as a plain HTTP/1.1 answer with the relay's Content-Type, no Content-Length and no
 * Range support. MediaPlayer then sees an ordinary unseekable stream (what an Icecast station is) instead of a data source of
 * unknown size it would try to seek in. One request is served (the one that claims the path); anything else gets 404 or 503.
 * Lives while the station plays: close() ends the socket, the thread and the upstream. No Android classes.
 */
final class LiveLoopback implements Closeable {
    private final ServerSocket server;
    private final InputStream upstream;
    private final String contentType, token;
    private volatile boolean closed, claimed;
    private volatile Socket client;
    private volatile long bytes;

    LiveLoopback(String contentType, InputStream upstream) throws IOException {
        this.contentType = contentType == null || contentType.isEmpty() ? "application/octet-stream" : contentType;
        this.upstream = upstream;
        byte[] r = new byte[16];
        new SecureRandom().nextBytes(r);
        StringBuilder sb = new StringBuilder();
        for (byte b : r) sb.append(String.format("%02x", b & 255));
        this.token = sb.toString();
        this.server = new ServerSocket(0, 2, InetAddress.getByAddress(new byte[] { 127, 0, 0, 1 }));
        Thread t = new Thread(this::acceptLoop, "live-loopback");
        t.setDaemon(true);
        t.start();
    }

    String url() { return "http://127.0.0.1:" + server.getLocalPort() + "/" + token; }
    int port() { return server.getLocalPort(); }
    long bytesServed() { return bytes; }

    private void acceptLoop() {
        while (!closed) {
            final Socket s;
            try { s = server.accept(); } catch (IOException e) { return; }
            Thread t = new Thread(() -> serve(s), "live-loopback-conn");
            t.setDaemon(true);
            t.start();
        }
    }

    private static String readLine(InputStream in) throws IOException {
        StringBuilder sb = new StringBuilder();
        int c;
        while ((c = in.read()) >= 0 && c != '\n') { if (c != '\r') sb.append((char) c); if (sb.length() > 4096) throw new IOException("long_line"); }
        if (c < 0 && sb.length() == 0) throw new IOException("eof");
        return sb.toString();
    }

    private void serve(Socket s) {
        try {
            s.setSoTimeout(10000);
            InputStream in = s.getInputStream();
            OutputStream out = s.getOutputStream();
            String request = readLine(in);
            String line;
            int n = 0;
            while (!(line = readLine(in)).isEmpty() && ++n < 100) { /* headers ignored */ }
            String[] parts = request.split(" ");
            boolean ours = parts.length >= 2 && parts[1].equals("/" + token) && ("GET".equals(parts[0]) || "HEAD".equals(parts[0]));
            if (!ours) { reply(out, 404, "Not Found"); return; }
            boolean head = "HEAD".equals(parts[0]);
            synchronized (this) {
                if (!head && claimed) { reply(out, 503, "Busy"); return; }
                if (!head) { claimed = true; client = s; }
            }
            out.write(("HTTP/1.1 200 OK\r\nContent-Type: " + contentType + "\r\nCache-Control: no-store\r\nConnection: close\r\nicy-name: live\r\n\r\n").getBytes("ISO-8859-1"));
            out.flush();
            if (head) return;
            s.setSoTimeout(0);
            byte[] buf = new byte[16384];
            int r;
            while (!closed && (r = upstream.read(buf)) >= 0) {
                if (r == 0) continue;
                out.write(buf, 0, r);
                out.flush();
                bytes += r;
            }
        } catch (IOException | RuntimeException e) {
            /* the player left, or the station ended: the same end */
        } finally {
            try { s.close(); } catch (IOException ignored) { /* closed */ }
        }
    }

    private static void reply(OutputStream out, int code, String text) throws IOException {
        out.write(("HTTP/1.1 " + code + " " + text + "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").getBytes("ISO-8859-1"));
        out.flush();
    }

    @Override public void close() {
        closed = true;
        try { server.close(); } catch (IOException ignored) { /* closed */ }
        Socket c = client;
        if (c != null) try { c.close(); } catch (IOException ignored) { /* closed */ }
        Thread u = new Thread(() -> { try { upstream.close(); } catch (IOException | RuntimeException ignored) { /* closed */ } }, "live-loopback-close");
        u.setDaemon(true);                                       // closing a network stream may wait: never on the caller's thread
        u.start();
    }
}
