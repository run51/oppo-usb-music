package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import android.os.SystemClock;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.security.GeneralSecurityException;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.Principal;
import java.security.PrivateKey;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.security.spec.ECGenParameterSpec;
import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.KeyManager;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLEngine;
import javax.net.ssl.SSLSession;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509ExtendedKeyManager;
import javax.net.ssl.X509TrustManager;
import org.json.JSONObject;

/**
 * Remote access, the phone's side (milestone 1): pairing and the encrypted connection to the server.
 * The device key is an EC P-256 key generated in the Android Keystore (never exported). The server signs a certificate
 * for it at pairing; every later connection is mutual TLS, the server being recognised by the pin of its public key
 * (SPKI SHA-256) received at pairing, not by a chain of authorities. Only public data is kept in the preferences.
 */
final class RemoteClient {
    private static final String ALIAS = "oppo-music-remote-device";      // what the key manager calls the key; the Keystore entry is named in the prefs (keyAlias)
    private static final String PREFS = "remote";

    private RemoteClient() {}

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static KeyStore keystore() throws GeneralSecurityException, IOException {
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        return ks;
    }

    /**
     * The one definition of "paired" (see PairingState), for the page and for the mode decision alike. A pairing made by an
     * older build that lacks the home address is completed from what is known (never cleared): the next hello refreshes it.
     */
    private static int status(Context c) {
        try {
            SharedPreferences p = prefs(c);
            Startup.Pairing r = Startup.pairing(p.getAll(), c.getSharedPreferences(MainActivity.PREFS, Context.MODE_PRIVATE).getString(MainActivity.KEY_SERVER, null), keyPresent(p));
            if (r.completed) { p.edit().putString("lan", r.lan).apply(); Diag.record("pairing: home address restored from the configured server: " + r.lan); }
            return r.state;
        } catch (Throwable e) {
            return PairingState.INCOMPLETE;
        }
    }

    private static boolean keyPresent(SharedPreferences p) {
        try { return keystore().containsAlias(p.getString("keyAlias", ALIAS)); } catch (Throwable e) { return false; }
    }

    /** The page's view of the pairing: {"paired":true,"server":"host:port","deviceId":"..."}, {"paired":false,"incomplete":true,"missing":".."} or {"paired":false}. */
    static String state(Context c) {
        JSONObject o = new JSONObject();
        try {
            int st = status(c);
            SharedPreferences p = prefs(c);
            o.put("paired", st == PairingState.PAIRED);
            if (st == PairingState.INCOMPLETE) {
                o.put("incomplete", true);
                o.put("missing", PairingState.missing(p.getString("cert", null), p.getString("pin", null), p.getString("lan", null), keyPresent(p)));
            }
            if (st == PairingState.PAIRED) {
                if (p.getBoolean("revoked", false)) o.put("revoked", true);
                o.put("server", p.getString("lan", ""));
                o.put("deviceId", p.getString("deviceId", ""));
                o.put("endpoints", new JSONObject().put("lan", p.getString("lan", null)).put("wan", p.getString("wan", null)).put("wan6", p.getString("wan6", null)));
            }
        } catch (Exception e) {
            try { o.put("paired", false); } catch (Exception ignored) { /* cannot fail */ }
        }
        return o.toString();
    }

    private static volatile long flushAt;

    /** A hello worked: a problem report kept from an earlier failure goes now (at most once a minute, on a thread of its own). */
    private static void flushDiagLater(final Context c) {
        long now = SystemClock.elapsedRealtime();
        if (now - flushAt < 60000) return;
        flushAt = now;
        Thread t = new Thread(() -> Diag.flushQueued(c.getApplicationContext()), "diag-flush");
        t.setDaemon(true);
        t.start();
    }

    /** The server refused this phone's certificate at the last attempt (revoked there): kept until a hello works again or the phone is paired again. */
    static boolean revoked(Context c) {
        try { return prefs(c).getBoolean("revoked", false); } catch (ClassCastException e) { return false; }
    }

    private static void markRevoked(Context c, boolean on) {
        try { if (prefs(c).getBoolean("revoked", false) != on) { prefs(c).edit().putBoolean("revoked", on).apply(); Diag.record(on ? "server refused this phone's certificate (revoked)" : "server accepts this phone again"); } }
        catch (RuntimeException ignored) { /* a flag lost: the next attempt sets it again */ }
    }

    /** Never paired (nothing stored at all, not even an incomplete record). */
    static boolean neverPaired(Context c) { return status(c) == PairingState.NONE; }

    /** Paired and usable: exactly what state() reports as paired. */
    static boolean paired(Context c) {
        return status(c) == PairingState.PAIRED;
    }

    /** Pairing record present but unusable (shown as "Pairing incomplete"). */
    static boolean incomplete(Context c) {
        return status(c) == PairingState.INCOMPLETE;
    }

    private static final java.util.Map<String, String> lastError = new java.util.concurrent.ConcurrentHashMap<>();

    /** The outcome of an attempt at an address (null: it worked), kept for the diagnostic. */
    private static void note(String ep, String error) { note(ep, -1, error); }

    private static final java.util.Map<String, String> lastAttempt = new java.util.concurrent.ConcurrentHashMap<>();

    /** The outcome and the duration (ms, -1 unknown) of an attempt at an address; the duration leads so that the clipped message keeps it. */
    private static void note(String ep, long ms, String error) {
        if (ep == null) return;
        String took = ms >= 0 ? ms + " ms " : "";
        if (error == null) lastError.remove(ep);
        else { String t = took + error; lastError.put(ep, t.length() > 120 ? t.substring(0, 120) : t); }
        lastAttempt.put(ep, (error == null ? "ok" : "failed") + (ms >= 0 ? " " + ms + " ms" : "") + " at " + java.text.DateFormat.getTimeInstance().format(new java.util.Date()));
    }

    private static String errorOf(Throwable e) {
        return e.getMessage() == null ? e.getClass().getSimpleName() : e.getClass().getSimpleName() + ": " + e.getMessage();
    }

    /** Stored addresses, the last winner, the last error per address, the pairing status. */
    static JSONObject diagnostics(Context c) throws org.json.JSONException {
        SharedPreferences p = prefs(c);
        int st = status(c);
        JSONObject errs = new JSONObject();
        for (java.util.Map.Entry<String, String> e : lastError.entrySet()) errs.put(e.getKey(), e.getValue());
        String winner = chooser.current();
        return new JSONObject().put("pairing", st == PairingState.PAIRED ? "paired" : st == PairingState.INCOMPLETE ? "incomplete" : "none")
                .put("missing", st == PairingState.INCOMPLETE ? PairingState.missing(p.getString("cert", null), p.getString("pin", null), p.getString("lan", null), keyPresent(p)) : "")
                .put("endpoints", new JSONObject().put("lan", p.getString("lan", null)).put("wan", p.getString("wan", null)).put("wan6", p.getString("wan6", null)))
                .put("winner", winner == null ? JSONObject.NULL : winner + " (" + chooser.endpoints().kind(winner) + ")")
                .put("errors", errs)
                .put("attempts", new JSONObject(new java.util.HashMap<String, String>(lastAttempt)));
    }

    /** The address a hello can reach the Internet at is known (wan or wan6): without one, away from home, nothing can work yet. */
    static boolean hasInternetEndpoint(Context c) {
        SharedPreferences p = prefs(c);
        return Endpoints.clean(p.getString("wan", null)) != null || Endpoints.clean(p.getString("wan6", null)) != null;
    }

    static void unpair(Context c) {
        LocalPlayer.stopAndForget(c);
        deleteKey(prefs(c).getString("keyAlias", ALIAS));
        prefs(c).edit().clear().apply();
        drop();
        RemoteProxy.clear(c);
        PlayedLog.clear(c);                                           // nothing of this server's history stays on the phone
        FavoriteLog.FAVORITES.clear(c); FavoriteLog.LATER.clear(c); FavoriteLog.SMART_HOME.clear(c); AutoLibrary.forget(c);
    }

    private static void deleteKey(String alias) {
        try { keystore().deleteEntry(alias); } catch (Exception ignored) { /* nothing to delete */ }
    }

    /** Pairs with the server from the pairing payload the page got from it. Blocking: not on the main thread. Returns the device name. */
    static String pair(Context c, String payloadJson) throws Exception {
        JSONObject pl = new JSONObject(payloadJson);
        if (pl.optInt("v") != 1) throw new IOException("unsupported_payload");
        String pin = pl.getString("spki").toLowerCase();
        String lan = pl.getString("lan");
        String host = lan.substring(0, lan.lastIndexOf(':'));
        int pairPort = pl.getInt("pairPort");
        if (!host.matches("[A-Za-z0-9.\\-]+")) throw new IOException("bad_address");

        // The new key lives under a new name: a pairing that fails leaves the working one alone, and the server is told which
        // entry this phone had (replace) so that it takes the old entry's place instead of using a new slot.
        SharedPreferences old = prefs(c);
        final String oldAlias = old.getString("keyAlias", ALIAS);
        final String previous = old.getString("cert", null) != null ? old.getString("deviceId", "") : "";
        final String alias = "oppo-music-remote-" + System.currentTimeMillis();
        KeyPairGenerator g = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore");
        g.initialize(new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
                .setAlgorithmParameterSpec(new ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256, KeyProperties.DIGEST_NONE).build());
        KeyPair kp = g.generateKeyPair();
        try {
            String name = Build.MODEL == null || Build.MODEL.isEmpty() ? "Android" : Build.MODEL;
            JSONObject req = new JSONObject();
            req.put("code", pl.getString("code"));
            req.put("name", name);
            req.put("spki", Base64.encodeToString(kp.getPublic().getEncoded(), Base64.NO_WRAP));
            if (!previous.isEmpty()) req.put("replace", previous);
            // server authentication only, pinned to the payload's key: the pairing port asks for no certificate
            HttpsURLConnection h = open("https://" + host + ":" + pairPort + "/r/v1/pair", factory(null, new Pin(pin)));
            h.setRequestMethod("POST");
            h.setDoOutput(true);
            h.setRequestProperty("Content-Type", "application/json");
            byte[] body = req.toString().getBytes("UTF-8");
            try (OutputStream out = h.getOutputStream()) { out.write(body); }
            int code = h.getResponseCode();
            String text = new String(readAll(code == 200 ? h.getInputStream() : h.getErrorStream()), "UTF-8");
            if (code != 200) {
                String err = "http_" + code;
                try { err = new JSONObject(text).optString("error", err); } catch (Exception ignored) { /* keep the code */ }
                throw new IOException(err);
            }
            JSONObject r = new JSONObject(text);
            if (!pin.equalsIgnoreCase(r.optString("serverSpki"))) throw new IOException("pin_mismatch");
            X509Certificate cert = (X509Certificate) CertificateFactory.getInstance("X.509")
                    .generateCertificate(new ByteArrayInputStream(Base64.decode(r.getString("cert"), Base64.DEFAULT)));
            if (!java.util.Arrays.equals(cert.getPublicKey().getEncoded(), kp.getPublic().getEncoded())) throw new IOException("cert_key_mismatch");
            try {
                keystore().setKeyEntry(alias, kp.getPrivate(), null, new java.security.cert.Certificate[] { cert });
            } catch (Exception ignored) { /* the certificate is also kept below: the key manager rebuilds the chain from it */ }
            prefs(c).edit()
                    .putString("cert", r.getString("cert"))
                    .putString("pin", pin)
                    .putString("deviceId", r.getString("deviceId"))
                    .putString("name", name)
                    .putString("keyAlias", alias)
                    .remove("wan").remove("wan6").remove("revoked")
                    .apply();
            storeEndpoints(c, r.getJSONObject("endpoints"));                 // lan, and the addresses from the Internet when there are
            if (prefs(c).getString("lan", null) == null) prefs(c).edit().putString("lan", lan).apply();
            if (!oldAlias.equals(alias)) deleteKey(oldAlias);          // the new pairing is in place: the old key can go
            drop();
            RemoteProxy.clear(c);                                       // nothing cached from another server
            PlayedLog.clear(c);
            FavoriteLog.FAVORITES.clear(c); FavoriteLog.LATER.clear(c); FavoriteLog.SMART_HOME.clear(c); AutoLibrary.forget(c);
            return name;
        } catch (Exception e) {
            deleteKey(alias);                                           // the previous pairing, if any, is untouched
            // a network failure (closed connection, timeout, TLS abort) is one code for the page, which explains it
            if (e instanceof java.io.IOException && !String.valueOf(e.getMessage()).matches("[a-z0-9_]+")) throw new IOException("unreachable");
            throw e;
        }
    }

    /** GET /r/v1/hello over mutual TLS; {"ok":true,"ms":..,"via":"lan|wan|wan6","server":{..},"device":{..}} or {"ok":false,"error":".."}. Blocking. */
    static String hello(Context c) {
        JSONObject out = new JSONObject();
        String ep = null;
        try {
            Session s = session(c);
            ep = pick(c, s);
            long t = SystemClock.elapsedRealtime();
            HttpsURLConnection h = open("https://" + ep + "/r/v1/hello", s.factory);
            int code = h.getResponseCode();
            if (code != 200) { chooser.failed(); if (PairingState.looksRevoked(null, null, code)) markRevoked(c, true); throw new IOException("http_" + code); }
            JSONObject r = new JSONObject(new String(readAll(h.getInputStream()), "UTF-8"));
            learn(c, r);
            note(ep, null);
            markRevoked(c, false);
            flushDiagLater(c);
            out.put("ok", true);
            out.put("ms", SystemClock.elapsedRealtime() - t);
            out.put("via", chooser.endpoints().kind(ep));
            out.put("server", r.optJSONObject("server"));
            out.put("device", r.optJSONObject("device"));
        } catch (Exception e) {
            chooser.failed();
            note(ep, errorOf(e));
            if (PairingState.looksRevoked(e.getClass().getName(), e.getMessage(), 0)) markRevoked(c, true);
            try {
                out.put("ok", false);
                out.put("error", revoked(c) ? "revoked" : e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage());
            } catch (Exception ignored) { /* cannot fail */ }
        }
        return out.toString();
    }

    /** True when the server answers a pinned mutual-TLS hello on the home-network address (what proves the phone is home, and that it is the real server). Blocking. */
    static boolean lanHello(Context c, int ms) {
        try {
            String lan = prefs(c).getString("lan", null);
            if (lan == null) return false;
            long t0 = SystemClock.elapsedRealtime();
            try {
                boolean ok = probe(c, session(c), lan, ms);
                note(lan, SystemClock.elapsedRealtime() - t0, ok ? null : "no_hello");
                if (!ok) Diag.record("LAN hello failed: no 200 answer after " + (SystemClock.elapsedRealtime() - t0) + " ms (budget " + ms + ")");
                return ok;
            } catch (Exception e) {
                note(lan, SystemClock.elapsedRealtime() - t0, errorOf(e));
                Diag.record("LAN hello failed after " + (SystemClock.elapsedRealtime() - t0) + " ms (budget " + ms + "): " + errorOf(e));
                return false;
            }
        } catch (Exception e) {
            note(prefs(c).getString("lan", null), errorOf(e));
            return false;
        }
    }

    // ---- the paired connection, for the page proxy and the player

    /** What a request needs, built once from the preferences: the socket factory kept (so that the platform reuses the connections). */
    private static final class Session {
        final SSLSocketFactory factory;
        Session(SSLSocketFactory f) { factory = f; }
    }

    private static Session session;
    private static final Endpoints.Chooser chooser = new Endpoints.Chooser();
    private static final Object RACE = new Object();
    private static final ExecutorService RACERS = Executors.newCachedThreadPool(new java.util.concurrent.ThreadFactory() {
        public Thread newThread(Runnable r) { Thread t = new Thread(r, "endpoint-race"); t.setDaemon(true); return t; }
    });
    private static volatile long raceFailedAt;

    private static synchronized void drop() {
        session = null;
        chooser.set(new Endpoints(null, null, null));
        chooser.failed();
    }

    /** The phone changed network: what won on the old one is forgotten, the next request races again. */
    static void networkChanged() { networkChanged(false); }

    /**
     * abort: the default network itself changed (not just its addresses): the page requests and probes in flight were bound to the
     * old one and may hang until their read timeout, so they are cut and fail at once (the caller serves the copy and tries again).
     * The "all down" memory of the last race goes too: the next request races at once.
     */
    static void networkChanged(boolean abort) {
        chooser.networkChanged();
        raceFailedAt = 0;
        if (!abort) return;
        java.util.List<HttpsURLConnection> open;
        synchronized (abortable) { open = new java.util.ArrayList<>(abortable); abortable.clear(); }
        for (HttpsURLConnection h : open) { try { h.disconnect(); } catch (RuntimeException ignored) { /* already finished */ } }
    }

    private static final java.util.Set<HttpsURLConnection> abortable = java.util.Collections.newSetFromMap(new java.util.WeakHashMap<HttpsURLConnection, Boolean>());

    /** A connection that a network change may cut (the page's requests, the probes): not the audio streams, which have their own recovery. */
    static void track(HttpsURLConnection h) { synchronized (abortable) { abortable.add(h); } }

    /** Finds an address now (the last winner, else a race), without asking for anything: true when the server answered. Blocking. */
    static boolean warm(Context c) {
        try { pick(c, session(c)); return true; } catch (Exception e) { return false; }
    }

    /** A request to the chosen address failed: the next one races again. */
    static void failed() { chooser.failed(); }

    /** The home-network address kept from the pairing ("host:port") or null when this phone is not paired. */
    static String endpoint(Context c) {
        return status(c) == PairingState.PAIRED ? prefs(c).getString("lan", null) : null;
    }

    private static synchronized Session session(Context c) throws IOException {
        if (session != null) return session;
        status(c);                                              // completes a pairing from an older build before it is read
        try {
            SharedPreferences p = prefs(c);
            String cert = p.getString("cert", null), pin = p.getString("pin", null), lan = p.getString("lan", null);
            if (cert == null || pin == null || Endpoints.clean(lan) == null) throw new IOException("not_paired");
            X509Certificate x = (X509Certificate) CertificateFactory.getInstance("X.509")
                    .generateCertificate(new ByteArrayInputStream(Base64.decode(cert, Base64.DEFAULT)));
            PrivateKey key = (PrivateKey) keystore().getKey(p.getString("keyAlias", ALIAS), null);
            if (key == null) throw new IOException("key_missing");
            session = new Session(factory(new Km(key, x), new Pin(pin)));
            return session;
        } catch (GeneralSecurityException e) {
            throw new IOException("key_missing");
        }
    }

    /** Keeps the addresses a hello (or the pairing) tells: the home one, and the ones from the Internet, which may be gone. */
    private static void storeEndpoints(Context c, JSONObject eps) {
        if (eps == null) return;
        SharedPreferences.Editor e = prefs(c).edit();
        String lan = Endpoints.clean(eps.optString("lan", ""));
        if (lan != null) e.putString("lan", lan);
        String wan = Endpoints.clean(eps.optString("wan", "")), wan6 = Endpoints.clean(eps.optString("wan6", ""));
        if (wan != null) e.putString("wan", wan); else e.remove("wan");
        if (wan6 != null) e.putString("wan6", wan6); else e.remove("wan6");
        e.apply();
        chooser.set(new Endpoints(lan != null ? lan : prefs(c).getString("lan", null), wan, wan6));
    }

    /** Every hello refreshes the addresses. */
    private static void learn(Context c, JSONObject hello) {
        JSONObject eps = hello.optJSONObject("endpoints");
        if (eps != null) storeEndpoints(c, eps);
        Playback.learn(c, hello);
    }

    /** One pinned mutual-TLS hello on `endpoint`; the answer's addresses are kept. */
    private static boolean probe(Context c, Session s, String endpoint, int ms) throws IOException {
        try {
            boolean ok = probeOnce(c, s, endpoint, ms);
            if (ok) { markRevoked(c, false); flushDiagLater(c); }
            return ok;
        } catch (IOException e) {
            if (PairingState.looksRevoked(e.getClass().getName(), e.getMessage(), 0)) markRevoked(c, true);
            throw e;
        }
    }

    private static boolean probeOnce(Context c, Session s, String endpoint, int ms) throws IOException {
        if (!Endpoints.resolvable(endpoint, Math.min(ms, 3000), RACERS, new Endpoints.Resolver() {
            public void resolve(String host) throws Exception { java.net.InetAddress.getAllByName(host); }       // every attempt asks again
        })) throw new IOException("dns");
        HttpsURLConnection h = open("https://" + endpoint + "/r/v1/hello", s.factory);
        track(h);
        h.setConnectTimeout(ms);
        h.setReadTimeout(ms);
        h.setUseCaches(false);
        if (h.getResponseCode() != 200) {
            if (PairingState.looksRevoked(null, null, h.getResponseCode())) markRevoked(c, true);
            try { body(h, 4096); } catch (IOException ignored) { /* the status is what matters */ }
            return false;
        }
        try {
            learn(c, new JSONObject(new String(body(h, 64 * 1024), "UTF-8")));
        } catch (org.json.JSONException ignored) { /* an answer without addresses still proves the server */ }
        return true;
    }

    /** The address to use: the last winner, else a race between the home, IPv6 and public addresses (blocking, at most ~5 s). */
    private static String pick(final Context c, final Session s) throws IOException {
        String cur = chooser.current();
        if (cur != null) return cur;
        synchronized (RACE) {
            cur = chooser.current();
            if (cur != null) return cur;
            if (SystemClock.elapsedRealtime() - raceFailedAt < 3000) throw new IOException("unreachable");     // not a race per request while it is all down
            if (chooser.endpoints().isEmpty()) chooser.set(new Endpoints(prefs(c).getString("lan", null), prefs(c).getString("wan", null), prefs(c).getString("wan6", null)));
            String w = chooser.choose(RACERS, new Endpoints.Prober() {
                public boolean probe(String ep) throws Exception { return RemoteClient.probe(c, s, ep, 3000); }
            }, 5000, new Endpoints.Observer() {
                public void done(String ep, boolean ok, long ms, String error) { note(ep, ms, ok ? null : error); }       // one line per address tried, with its time
            });
            if (w == null) {
                raceFailedAt = SystemClock.elapsedRealtime();
                StringBuilder why = new StringBuilder();
                for (String ep : chooser.endpoints().all()) why.append(why.length() == 0 ? "" : ", ").append(chooser.endpoints().kind(ep)).append(' ').append(lastError.get(ep));
                Diag.record("no address answered: " + why);
                throw new IOException("unreachable");
            }
            return w;
        }
    }

    /**
     * A request to the paired server over mutual TLS (pinned), at the address that won the race. The caller reads the status
     * and the body and closes the stream (not disconnect(): a connection whose body was read to its end goes back to the pool
     * for the next request). headers: pairs name, value. body: sent as JSON when not null. Blocking.
     */
    static HttpsURLConnection request(Context c, String method, String pathQuery, String[] headers, byte[] body,
                                      int connectMs, int readMs) throws IOException {
        Session s = session(c);
        HttpsURLConnection h = open("https://" + pick(c, s) + pathQuery, s.factory);
        h.setConnectTimeout(connectMs);
        h.setReadTimeout(readMs);
        h.setRequestMethod(method);
        h.setUseCaches(false);
        if (headers != null) for (int i = 0; i + 1 < headers.length; i += 2) h.setRequestProperty(headers[i], headers[i + 1]);
        if (body != null) {
            h.setDoOutput(true);
            h.setRequestProperty("Content-Type", "application/json");
            h.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = h.getOutputStream()) { out.write(body); }
        }
        return h;
    }

    /** The whole body of a response (an error body when the status is not a success), capped. */
    static byte[] body(HttpsURLConnection h, int max) throws IOException {
        InputStream in = h.getResponseCode() < 400 ? h.getInputStream() : h.getErrorStream();
        if (in == null) return new byte[0];
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        byte[] b = new byte[16384];
        int n;
        try {
            while ((n = in.read(b)) > 0) {
                o.write(b, 0, n);
                if (o.size() > max) throw new IOException("too_big");
            }
        } finally {
            in.close();
        }
        return o.toByteArray();
    }

    // ---- TLS pieces

    /** One verifier for every connection: the platform's pool reuses a connection only for the same verifier and factory. The pin of the server's key is the identity, the name it is reached by (an address) is of no use. */
    private static final HostnameVerifier VERIFIER = new HostnameVerifier() { public boolean verify(String h, SSLSession s) { return true; } };

    private static HttpsURLConnection open(String url, SSLSocketFactory f) throws IOException {
        HttpsURLConnection c = (HttpsURLConnection) new URL(url).openConnection();
        c.setSSLSocketFactory(f);
        c.setHostnameVerifier(VERIFIER);
        c.setConnectTimeout(8000);
        c.setReadTimeout(15000);
        return c;
    }

    private static SSLSocketFactory factory(KeyManager km, TrustManager tm) throws GeneralSecurityException {
        SSLContext c = SSLContext.getInstance("TLS");
        c.init(km == null ? null : new KeyManager[] { km }, new TrustManager[] { tm }, null);
        return c.getSocketFactory();
    }

    private static byte[] readAll(InputStream in) throws IOException {
        if (in == null) return new byte[0];
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        byte[] b = new byte[4096];
        int n;
        while ((n = in.read(b)) > 0) o.write(b, 0, n);
        in.close();
        return o.toByteArray();
    }

    private static String hex(byte[] b) {
        StringBuilder s = new StringBuilder();
        for (byte x : b) s.append(String.format("%02x", x));
        return s.toString();
    }

    /** Client certificate: the Keystore key and the certificate the server signed for it. */
    private static final class Km extends X509ExtendedKeyManager {
        private final PrivateKey key;
        private final X509Certificate[] chain;
        Km(PrivateKey k, X509Certificate c) { key = k; chain = new X509Certificate[] { c }; }
        public String chooseClientAlias(String[] t, Principal[] i, java.net.Socket s) { return ALIAS; }
        public String chooseEngineClientAlias(String[] t, Principal[] i, SSLEngine e) { return ALIAS; }
        public String[] getClientAliases(String t, Principal[] i) { return new String[] { ALIAS }; }
        public String chooseServerAlias(String t, Principal[] i, java.net.Socket s) { return null; }
        public String[] getServerAliases(String t, Principal[] i) { return null; }
        public X509Certificate[] getCertificateChain(String a) { return chain; }
        public PrivateKey getPrivateKey(String a) { return key; }
    }

    /** Trusts one thing only: a server whose public key hashes (SHA-256 of the SPKI) to the pin; chain and dates are ignored. */
    private static final class Pin implements X509TrustManager {
        private final String pin;
        Pin(String p) { pin = p; }
        public void checkClientTrusted(X509Certificate[] c, String a) throws CertificateException { throw new CertificateException("client"); }
        public void checkServerTrusted(X509Certificate[] c, String a) throws CertificateException {
            try {
                String seen = hex(MessageDigest.getInstance("SHA-256").digest(c[0].getPublicKey().getEncoded()));
                if (!seen.equalsIgnoreCase(pin)) throw new CertificateException("pin_mismatch");
            } catch (java.security.NoSuchAlgorithmException e) {
                throw new CertificateException(e);
            }
        }
        public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
    }
}
