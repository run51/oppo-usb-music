package fr.cinema.oppo.usbmusic;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URI;
import java.nio.charset.Charset;
import java.nio.charset.CharsetDecoder;
import java.nio.charset.CodingErrorAction;
import java.nio.ByteBuffer;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The title a radio station says is on air (ICY metadata, "StreamTitle='Artist - Title';"), for a station the phone plays itself.
 * The platform player does not hand the title over, so the app asks the station once in a while for a short look at its stream: a
 * second, short connection that reads up to the first metadata block (a few KB) and closes. Used only while a station plays, never
 * when it is relayed (the server reads those titles from the relay it already runs). Plain JVM: the logic is tested without a phone.
 * An answer in the old SHOUTcast form ("ICY 200 OK") is accepted: HttpURLConnection refuses it, so this speaks HTTP by hand.
 */
final class IcyTitle {
    private IcyTitle() {}

    private static final Pattern TITLE = Pattern.compile("StreamTitle='(.*?)';(?:\\s*\\w+=|\\s*$)", Pattern.DOTALL);
    private static final Pattern TITLE_CUT = Pattern.compile("StreamTitle='(.*)", Pattern.DOTALL);
    static final int MAX_INTERVAL = 64 * 1024;          // a longer metadata interval is not worth the data
    static final int MAX_TITLE = 200;

    /** The StreamTitle of a metadata block (padding included), "" when there is none. UTF-8, else Latin-1. */
    static String parse(byte[] block) {
        if (block == null) return "";
        int n = block.length;
        while (n > 0 && block[n - 1] == 0) n--;
        String text;
        try {
            CharsetDecoder d = Charset.forName("UTF-8").newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT);
            text = d.decode(ByteBuffer.wrap(block, 0, n)).toString();
        } catch (java.nio.charset.CharacterCodingException e) {
            text = new String(block, 0, n, Charset.forName("ISO-8859-1"));
        }
        String title = "";
        Matcher m = TITLE.matcher(text);
        if (m.find()) title = m.group(1);
        else {
            m = TITLE_CUT.matcher(text);
            if (m.find()) { title = m.group(1); while (title.endsWith("'") || title.endsWith(";")) title = title.substring(0, title.length() - 1); }
        }
        title = title.replaceAll("\\s+", " ").trim();
        return title.length() > MAX_TITLE ? title.substring(0, MAX_TITLE) : title;
    }

    /** Reads the first non-empty metadata block from a stream body (audio bytes first, then a length byte and 16 bytes per unit), at most three intervals in. */
    static String fromBody(InputStream in, int metaint) throws IOException {
        if (metaint < 1 || metaint > MAX_INTERVAL) return "";
        byte[] skip = new byte[Math.min(metaint, 8192)];
        for (int round = 0; round < 3; round++) {
            for (int left = metaint; left > 0; ) {
                int r = in.read(skip, 0, Math.min(left, skip.length));
                if (r < 0) return "";
                left -= r;
            }
            int units = in.read();
            if (units < 0) return "";
            if (units == 0) continue;
            byte[] block = new byte[units * 16];
            for (int got = 0; got < block.length; ) {
                int r = in.read(block, got, block.length - got);
                if (r < 0) return "";
                got += r;
            }
            return parse(block);
        }
        return "";
    }

    /** The on-air title of a station address (http or https, up to three redirects), "" when it sends none or anything goes wrong. */
    static String fetch(String url, int timeoutMs) {
        try {
            long end = System.currentTimeMillis() + timeoutMs * 2L;
            for (int hop = 0; hop < 4; hop++) {
                URI u = new URI(url);
                String scheme = u.getScheme() == null ? "" : u.getScheme().toLowerCase(Locale.ROOT);
                if ((!scheme.equals("http") && !scheme.equals("https")) || u.getHost() == null) return "";
                boolean tls = scheme.equals("https");
                int port = u.getPort() > 0 ? u.getPort() : tls ? 443 : 80;
                String path = (u.getRawPath() == null || u.getRawPath().isEmpty() ? "/" : u.getRawPath()) + (u.getRawQuery() == null ? "" : "?" + u.getRawQuery());
                Socket s = new Socket();
                try {
                    s.connect(new InetSocketAddress(u.getHost(), port), timeoutMs);
                    s.setSoTimeout(timeoutMs);
                    if (tls) s = ((javax.net.ssl.SSLSocketFactory) javax.net.ssl.SSLSocketFactory.getDefault()).createSocket(s, u.getHost(), port, true);
                    OutputStream out = s.getOutputStream();
                    out.write(("GET " + path + " HTTP/1.0\r\nHost: " + u.getHost() + (u.getPort() > 0 ? ":" + u.getPort() : "") + "\r\nIcy-MetaData: 1\r\n"
                            + "User-Agent: OPPOMusic\r\nAccept: */*\r\nConnection: close\r\n\r\n").getBytes("ISO-8859-1"));
                    out.flush();
                    InputStream in = s.getInputStream();
                    String status = line(in);
                    if (status == null) return "";
                    String[] parts = status.split(" ", 3);
                    int code = parts.length > 1 ? parseInt(parts[1]) : 0;
                    int metaint = 0;
                    String location = null;
                    for (int i = 0; i < 100; i++) {
                        String h = line(in);
                        if (h == null) return "";
                        if (h.isEmpty()) break;
                        int c = h.indexOf(':');
                        if (c <= 0) continue;
                        String k = h.substring(0, c).trim().toLowerCase(Locale.ROOT), v = h.substring(c + 1).trim();
                        if (k.equals("icy-metaint")) metaint = parseInt(v);
                        else if (k.equals("location")) location = v;
                    }
                    if (code >= 300 && code < 400 && location != null) { url = u.resolve(location).toString(); continue; }
                    if (code != 200 || System.currentTimeMillis() > end) return "";
                    return fromBody(in, metaint);
                } finally {
                    try { s.close(); } catch (IOException ignored) { /* closed */ }
                }
            }
        } catch (Exception e) {
            return "";
        }
        return "";
    }

    private static int parseInt(String s) { try { return Integer.parseInt(s.trim()); } catch (NumberFormatException e) { return 0; } }

    /** One header line (without the line end), null at the end of the stream; a line over 8 KB is an error. */
    private static String line(InputStream in) throws IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        int c = in.read();
        if (c < 0) return null;
        for (; c >= 0 && c != '\n'; c = in.read()) {
            if (c != '\r') b.write(c);
            if (b.size() > 8192) throw new IOException("line too long");
        }
        return new String(b.toByteArray(), "ISO-8859-1");
    }
}
