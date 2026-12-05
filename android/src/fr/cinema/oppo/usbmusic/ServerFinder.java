package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * Looks for the OPPO USB Music service on the phone's local network: every address of its /24 networks (Wi-Fi,
 * Ethernet) is tried on port 8098, and the ones answering GET /api/updates like the service does are kept.
 * A few seconds; run it off the main thread.
 */
final class ServerFinder {
    static final int PORT = 8098;

    private ServerFinder() {
    }

    /** The service's base URLs found ("http://192.168.1.20:8098"), by address. */
    static List<String> find(Context context) {
        Set<String> prefixes = new LinkedHashSet<>();
        ConnectivityManager cm = (ConnectivityManager) context.getSystemService(Context.CONNECTIVITY_SERVICE);
        if (cm != null) {
            for (Network n : cm.getAllNetworks()) {
                LinkProperties lp = cm.getLinkProperties(n);
                if (lp == null) continue;
                for (LinkAddress la : lp.getLinkAddresses()) {
                    InetAddress a = la.getAddress();
                    if (a instanceof Inet4Address && a.isSiteLocalAddress()) {
                        String ip = a.getHostAddress();
                        prefixes.add(ip.substring(0, ip.lastIndexOf('.')));
                    }
                }
            }
        }
        List<String> found = Collections.synchronizedList(new ArrayList<String>());
        if (prefixes.isEmpty()) return found;
        ExecutorService pool = Executors.newFixedThreadPool(48);
        List<Callable<Void>> tasks = new ArrayList<>();
        int count = 0;
        for (String prefix : prefixes) {
            if (++count > 3) break;
            for (int i = 1; i < 255; i++) {
                final String host = prefix + "." + i;
                tasks.add(() -> {
                    if (probe(host)) found.add(host);
                    return null;
                });
            }
        }
        try {
            List<Future<Void>> done = pool.invokeAll(tasks, 12, TimeUnit.SECONDS);
            for (Future<Void> f : done) f.cancel(true);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } finally {
            pool.shutdownNow();
        }
        List<String> urls = new ArrayList<>();
        synchronized (found) {
            List<String> sorted = new ArrayList<>(found);
            Collections.sort(sorted, (a, b) -> Long.compare(ipValue(a), ipValue(b)));
            for (String h : sorted) urls.add("http://" + h + ":" + PORT);
        }
        return urls;
    }

    private static long ipValue(String ip) {
        long v = 0;
        for (String part : ip.split("\\.")) v = v * 256 + Integer.parseInt(part);
        return v;
    }

    /** Port 8098 open, then an answer of the service (its version under "current"). */
    private static boolean probe(String host) {
        return probe(host, PORT, 400, 1500, 2500);
    }

    /** Is the configured service ("http://host:port") answering, within about connectMs + readMs? Used to tell home from away. */
    static boolean reachable(String serverUrl, int connectMs, int readMs) {
        try {
            java.net.URI u = new java.net.URI(serverUrl);
            if (u.getHost() == null) return false;
            return probe(u.getHost(), u.getPort() < 0 ? PORT : u.getPort(), connectMs, connectMs, readMs);
        } catch (Exception e) {
            return false;
        }
    }

    private static boolean probe(String host, int port, int tcpMs, int connectMs, int readMs) {
        try (Socket s = new Socket()) {
            s.connect(new InetSocketAddress(host, port), tcpMs);
        } catch (Exception e) {
            return false;
        }
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://" + host + ":" + port + "/api/updates").openConnection();
            c.setConnectTimeout(connectMs);
            c.setReadTimeout(readMs);
            if (c.getResponseCode() != 200) return false;
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0 && out.size() < 65536) out.write(buf, 0, n);
            }
            return new JSONObject(out.toString("UTF-8")).has("current");
        } catch (Exception e) {
            return false;
        } finally {
            if (c != null) c.disconnect();
        }
    }
}
