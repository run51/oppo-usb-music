package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.os.Build;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

/**
 * The crash reporter and the error log. A fatal exception is written to a file (with the app and system versions and the
 * last player state) before the process dies; the next start sends it once to the server (POST /r/v1/diag) when the phone
 * is paired. Non-fatal errors (player errors, stream failures) go into a small ring that is kept in a file and sent
 * when the person taps "Send the diagnostic". Nothing here is ever read back as code or shown as a page.
 */
final class Diag {
    private static final String CRASH = "diag-crash.txt", EVENTS = "diag-events.txt", QUEUED = "diag-queued.txt";
    private static final long CRASH_MAX_AGE_MS = 7L * 86400 * 1000;
    private static final DiagLog LOG = new DiagLog(80);
    private static volatile Context app;
    private static volatile boolean installed;
    private static volatile String mode = "", why = "";

    private Diag() {}

    /** Idempotent; the first call (any component) installs the handler and loads the saved events. */
    static synchronized void install(Context c) {
        if (installed) return;
        app = c.getApplicationContext();
        installed = true;
        LOG.load(read(new File(app.getFilesDir(), EVENTS)));
        final Thread.UncaughtExceptionHandler previous = Thread.getDefaultUncaughtExceptionHandler();
        Thread.setDefaultUncaughtExceptionHandler((t, e) -> {
            try { saveCrash(t, e); } catch (Throwable ignored) { /* the original handler still runs */ }
            if (previous != null) previous.uncaughtException(t, e);
        });
    }

    static void setMode(String m, String reason) { mode = m; why = reason; record("mode " + m + ": " + reason); }

    /** One non-fatal event for the ring (and its file). Never throws. */
    static void record(String line) {
        try {
            LOG.add(java.text.DateFormat.getTimeInstance().format(new java.util.Date()) + " " + line);
            Context c = app;
            if (c != null) write(new File(c.getFilesDir(), EVENTS), LOG.dump());
        } catch (Throwable ignored) { /* a log must not fail the caller */ }
    }

    static void error(String where, Throwable t) {
        record(where + ": " + t.getClass().getSimpleName() + (t.getMessage() == null ? "" : ": " + t.getMessage()));
    }

    private static String header(String kind) {
        String version = "?";
        try { android.content.pm.PackageInfo pi = app.getPackageManager().getPackageInfo(app.getPackageName(), 0); version = pi.versionName + " code " + pi.versionCode; } catch (Throwable ignored) { /* kept */ }
        return kind + " report\napp " + version + " (" + app.getPackageName() + ")\nandroid " + Build.VERSION.RELEASE + " sdk " + Build.VERSION.SDK_INT
                + "\ndevice " + Build.MANUFACTURER + " " + Build.MODEL + "\nmode " + mode + " (" + why + ")\nplayer "
                + DiagLog.clipHead(LocalPlayer.lastState(), 1200) + "\n";
    }

    private static void saveCrash(Thread t, Throwable e) throws IOException {
        StringWriter sw = new StringWriter();
        e.printStackTrace(new PrintWriter(sw));
        String text = DiagLog.compose(header("crash") + "thread " + t.getName() + "\n", sw.toString(), LOG.lines(), DiagLog.MAX_BYTES);
        write(new File(app.getFilesDir(), CRASH), text);
    }

    /**
     * The text of a problem the person is shown (mode and why, app version, the addresses tried and the last error of each, the last
     * events). Never throws, never blocks on the network.
     */
    static String report(Context c, String problem) {
        try {
            String trace;
            try { trace = RemoteClient.diagnostics(c).toString(); } catch (Throwable e) { trace = "diagnostics unavailable: " + e; }
            if (app == null) app = c.getApplicationContext();
            return DiagLog.compose(header("problem") + "problem " + problem + "\n", trace, LOG.lines(), DiagLog.MAX_BYTES);
        } catch (Throwable e) {
            return "problem " + problem + "\n(report failed: " + e + ")";
        }
    }

    /** Keeps a problem report to be sent at the next connection (one only: the latest). Never throws. */
    static void queue(Context c, String text) {
        try { write(new File(c.getApplicationContext().getFilesDir(), QUEUED), DiagLog.clipHead(text, DiagLog.MAX_BYTES)); } catch (Throwable ignored) { /* kept in the events */ }
    }

    private static final java.util.concurrent.atomic.AtomicBoolean FLUSHING = new java.util.concurrent.atomic.AtomicBoolean();

    /**
     * Sends the queued report: over the paired connection when it works, else over the plain port of the home server (POST
     * /api/phone/diag, which the server answers on the local network only). Blocking: a background thread. Sent or refused for good: deleted.
     */
    static void flushQueued(Context c) {
        if (!FLUSHING.compareAndSet(false, true)) return;
        try {
            File f = new File(c.getApplicationContext().getFilesDir(), QUEUED);
            if (!f.isFile()) return;
            String text = read(f);
            if (text == null || text.trim().isEmpty()) { f.delete(); return; }
            int code = RemoteClient.paired(c) ? post(c, "log", text) : 0;
            if (code != 200 && !(code >= 400 && code < 500 && code != 429)) code = postPlain(c, text);
            if (code == 200 || (code >= 400 && code < 500 && code != 429)) f.delete();
        } catch (Throwable ignored) { /* tried again later */ }
        finally { FLUSHING.set(false); }
    }

    /** The plain port: POST {server}/api/phone/diag {"text": ..}. A status code, 0 for the network. */
    static int postPlain(Context c, String text) {
        java.net.HttpURLConnection h = null;
        try {
            String server = c.getSharedPreferences(MainActivity.PREFS, Context.MODE_PRIVATE).getString(MainActivity.KEY_SERVER, null);
            if (server == null) return 0;
            byte[] body = new JSONObject().put("text", text).toString().getBytes(StandardCharsets.UTF_8);
            h = (java.net.HttpURLConnection) new java.net.URL(server.replaceAll("/+$", "") + "/api/phone/diag").openConnection();
            h.setConnectTimeout(2500);
            h.setReadTimeout(4000);
            h.setRequestMethod("POST");
            h.setDoOutput(true);
            h.setRequestProperty("Content-Type", "application/json");
            h.setFixedLengthStreamingMode(body.length);
            try (OutputStream o = h.getOutputStream()) { o.write(body); }
            int code = h.getResponseCode();
            try { (code < 400 ? h.getInputStream() : h.getErrorStream()).close(); } catch (Throwable ignored) { /* the status is what matters */ }
            return code;
        } catch (Throwable e) {
            return 0;
        } finally {
            if (h != null) h.disconnect();
        }
    }

    /** What the native error pages show: a short version of the report, without the long event list. */
    static String shortText(Context c, String problem) {
        String t = report(c, problem);
        return DiagLog.clipHead(t, 2500);
    }

    /** A status code, or 0 for the network. Blocking. */
    static int post(Context c, String kind, String text) {
        try {
            byte[] body = new JSONObject().put("kind", kind).put("text", text).toString().getBytes(StandardCharsets.UTF_8);
            HttpsURLConnection h = RemoteClient.request(c, "POST", "/r/v1/diag", null, body, 6000, 15000);
            int code = h.getResponseCode();
            try { RemoteClient.body(h, 4096); } catch (IOException ignored) { /* the status is what matters */ }
            return code;
        } catch (Throwable e) {
            return 0;
        }
    }

    /** The saved crash report, sent once. Blocking: a background thread. */
    static void sendPendingCrash(Context c) {
        try {
            File f = new File(c.getApplicationContext().getFilesDir(), CRASH);
            if (!f.isFile()) return;
            if (System.currentTimeMillis() - f.lastModified() > CRASH_MAX_AGE_MS) { f.delete(); return; }
            if (!RemoteClient.paired(c)) return;                        // kept until the phone can say it
            String text = read(f);
            if (text == null || text.trim().isEmpty()) { f.delete(); return; }
            int code = post(c, "crash", DiagLog.clipHead(text, DiagLog.MAX_BYTES));
            if (code == 200 || (code >= 400 && code < 500 && code != 429)) f.delete();     // sent, or refused for good
        } catch (Throwable ignored) { /* tried again at the next start */ }
    }

    /** The button: the events and the state, now. {"ok":true} or {"ok":false,"error":..}. Blocking. */
    static String sendLog(Context c) {
        JSONObject out = new JSONObject();
        try {
            if (!RemoteClient.paired(c)) return out.put("ok", false).put("error", "not_paired").toString();
            String text = DiagLog.compose(header("log"), RemoteClient.diagnostics(c).toString(), LOG.lines(), DiagLog.MAX_BYTES);
            int code = post(c, "log", text);
            if (code == 200) return out.put("ok", true).toString();
            return out.put("ok", false).put("error", code == 0 ? "unreachable" : code == 429 ? "rate_limited" : "http_" + code).toString();
        } catch (Throwable e) {
            return "{\"ok\":false,\"error\":\"failed\"}";
        }
    }

    /** What the page shows in "This phone": mode and why, addresses, the winner, the last error per address. */
    static String info(Context c) {
        try {
            JSONObject o = RemoteClient.diagnostics(c);
            o.put("mode", mode).put("why", why).put("android", "Android " + Build.VERSION.RELEASE).put("device", Build.MODEL);
            try { o.put("app", c.getPackageManager().getPackageInfo(c.getPackageName(), 0).versionName); } catch (Throwable ignored) { /* absent */ }
            return o.toString();
        } catch (Throwable e) {
            return "{}";
        }
    }

    private static String read(File f) {
        if (!f.isFile() || f.length() > 64 * 1024) return null;
        try (InputStream in = new FileInputStream(f)) {
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            byte[] b = new byte[4096];
            int n;
            while ((n = in.read(b)) > 0) o.write(b, 0, n);
            return o.toString("UTF-8");
        } catch (IOException e) {
            return null;
        }
    }

    private static void write(File f, String text) {
        try (FileOutputStream o = new FileOutputStream(f)) { o.write(text.getBytes(StandardCharsets.UTF_8)); } catch (IOException ignored) { /* not saved */ }
    }
}
