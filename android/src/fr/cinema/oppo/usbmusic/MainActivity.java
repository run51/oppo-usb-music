package fr.cinema.oppo.usbmusic;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.media.AudioManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.KeyEvent;
import android.view.Window;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * "OPPO USB Music" app: shows the music page of the OPPO USB Music service (server.py, port 8098) and mirrors
 * what the OPPO plays in the lock-screen / notification controls. The interface lives in the service:
 * its updates arrive without reinstalling the app. Texts: res/values (English), res/values-fr (French).
 */
public class MainActivity extends Activity {

    static final String PREFS = "music";
    static final String KEY_SERVER = "server";
    static final String EXTRA_PATH = "path";        // a page to open, e.g. "#/settings" (from a notification)
    private static final String DEFAULT_SERVER = "http://";
    private static final int NOTIFICATIONS = 1;
    private static final String KEY_NOTIF_ASKED = "notif_asked";

    static final String REMOTE_BASE = "https://" + RemoteProxy.HOST;

    private WebView web;
    private boolean errorShown;
    private volatile boolean revokedNow, revokedHome, revokedDismissed, revokedShown;    // the server refused this phone (and the plain service answers at home)
    private volatile long lastCopyAt;                       // last renewal of the page copy while at home
    private volatile boolean pairedNow;                     // from the last mode check: paired and usable
    private volatile String mode = "";                       // "home" (the service on the local network), "remote" (the paired server, away), "" before the first check
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final AtomicBoolean checking = new AtomicBoolean();
    private volatile long checkStartedAt;                  // when the running mode check began (a check that never ends must not block the next one for ever)
    private volatile long askedAt, shownAt;                // the last time a page was asked for / the last time one was on the screen (SystemClock.elapsedRealtime)
    private static final long WATCHDOG_MS = Startup.PROBLEM_MS;   // nothing shown this long after a decision, and nothing to show instead: a native page says so
    private volatile boolean offlineTried;                 // the copy was asked for since the last decision (the watchdog does not loop)
    private volatile boolean recheckAfter;                 // a network change came while a mode check was running: one more check when it ends
    private volatile long lastRecoveredAt;
    private final Runnable watchdog = new Runnable() { @Override public void run() { watchdogFired(); } };
    private final Runnable degradedRetry = new Runnable() {
        @Override public void run() {
            if (RemoteProxy.degraded()) RemoteProxy.warmLater(getApplicationContext());     // a copy is on the screen: look for the server again
            ui.postDelayed(this, 10000);
        }
    };
    private ConnectivityManager.NetworkCallback networkCallback;
    private final LocalPlayer.Listener localListener = new LocalPlayer.Listener() { public void onState(String json) { push("onLocalState", json); } };
    private final Runnable recheck = new Runnable() { @Override public void run() { checkMode(false, null); } };

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        try { Downloads.resume(this); } catch (Throwable e) { Diag.error("downloads resume", e); }
        Window w = getWindow();
        w.setStatusBarColor(Color.rgb(14, 15, 18));
        w.setNavigationBarColor(Color.rgb(24, 26, 32));
        setVolumeControlStream(AudioManager.STREAM_MUSIC);      // the phone's own volume while it plays

        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(14, 15, 18));
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setSupportZoom(false);
        s.setAllowFileAccess(false);                              // the page needs neither files nor content providers
        s.setAllowContentAccess(false);
        String version = "0";
        try {
            version = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;   // the page compares it with the latest release
        } catch (Exception e) {
            // keep "0"
        }
        s.setUserAgentString(s.getUserAgentString() + " OppoMusicAndroid/" + version);
        web.addJavascriptInterface(new Bridge(), "OppoMusic");
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri target = request.getUrl();
                Uri home = Uri.parse(server());
                if (target.getHost() != null && (target.getHost().equals(home.getHost()) || target.getHost().equals(RemoteProxy.HOST))) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, target)); } catch (ActivityNotFoundException e) { /* nothing to open it */ }
                return true;
            }

            /** Remote mode: the page and everything it asks for come from the paired server through RemoteClient; nothing else leaves. */
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if (RemoteProxy.HOST.equals(u.getHost())) {
                    if (!"remote".equals(mode)) return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", new java.util.HashMap<String, String>(), new java.io.ByteArrayInputStream(new byte[0]));
                    try {
                        return RemoteProxy.handle(MainActivity.this, request.getMethod(), u, request.getRequestHeaders());
                    } catch (Throwable e) {                     // never an exception out of here: the page would stay blank
                        Diag.error("proxy " + u.getPath(), e);
                        if (request.isForMainFrame()) return new WebResourceResponse("text/html", "utf-8", 200, "OK", new java.util.HashMap<String, String>(),
                                new java.io.ByteArrayInputStream(RemoteProxy.errorHtml(MainActivity.this, "proxy: " + e).getBytes(java.nio.charset.StandardCharsets.UTF_8)));
                        return new WebResourceResponse("application/json", "utf-8", 503, "Service Unavailable", new java.util.HashMap<String, String>(), new java.io.ByteArrayInputStream("{\"error\":\"internal\"}".getBytes()));
                    }
                }
                String scheme = u.getScheme();
                if ("remote".equals(mode) && ("http".equals(scheme) || "https".equals(scheme)))
                    return new WebResourceResponse("text/plain", "utf-8", 403, "Forbidden", new java.util.HashMap<String, String>(), new java.io.ByteArrayInputStream(new byte[0]));
                return null;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame() && !errorShown && pairedNow && "home".equals(mode) && RemoteProxy.hasCachedPage(MainActivity.this)) {
                    Diag.record("home page failed (" + error.getDescription() + "): remote mode (copy, then the server)");
                    switchToRemote("maison : page en erreur, mode distant");
                    return;
                }
                if (request.isForMainFrame() && !errorShown) {
                    errorShown = true;
                    shownAt = android.os.SystemClock.elapsedRealtime();       // an error page or the address dialog follows: the watchdog stands down
                    Diag.record("page load failed (" + mode + "): " + error.getDescription());
                    // paired (at home or away) the home-address dialog never shows: the server is the paired one, whatever the address
                    int screen = PairingState.screen(RemoteClient.neverPaired(MainActivity.this) ? PairingState.NONE : pairedNow ? PairingState.PAIRED : PairingState.INCOMPLETE, false, false);
                    if (screen == PairingState.SCREEN_NOT_PAIRED && !"remote".equals(mode)) showNative(RemoteProxy.notPairedHtml(MainActivity.this));
                    else if ("remote".equals(mode) || pairedNow) showUnreachable();
                    else askServer(getString(R.string.server_error, error.getDescription()));
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                errorShown = false;
                shownAt = android.os.SystemClock.elapsedRealtime();
                long now = android.os.SystemClock.elapsedRealtime();
                String homeBase = server().replaceAll("/+$", "");
                if (url != null && url.startsWith(homeBase) && Startup.pageCopyDue(pairedNow, mode, lastCopyAt, now, 120000)) {      // home: the copy for the offline view is renewed too
                    lastCopyAt = now;
                    RemoteProxy.refreshPageCopy(getApplicationContext(), homeBase);
                }
            }

            @Override
            public void onPageCommitVisible(WebView view, String url) {
                shownAt = android.os.SystemClock.elapsedRealtime();
            }
        });

        LocalPlayer.setListener(localListener);
        final Context appContext = getApplicationContext();
        new Thread(() -> Diag.sendPendingCrash(appContext), "diag-crash").start();      // last run's crash, once, when paired
        if (state != null) {
            web.restoreState(state);
            String url = web.getUrl();
            mode = url != null && url.startsWith(REMOTE_BASE) ? "remote" : "home";
            checkMode(false, null);
        }
        else if (getSharedPreferences(PREFS, MODE_PRIVATE).contains(KEY_SERVER)) checkMode(true, path(getIntent()));
        else findServer();     // first start: look for it on the network, the address typed only if not found
    }

    // ---------------------------------------------------------------- home or away

    /**
     * Home or away, decided by one question. Not paired: does the configured service answer on the local network (about 1.5 s)?
     * Yes: the page as today; no: the same page, whose error asks for the address. Paired: does a pinned mutual-TLS hello to the
     * home address succeed? Yes: home (the page as today). No: remote mode (the page from the paired server, over the encrypted
     * connection, at whichever address wins the race). At home a hello lost once does not switch: a second try is made first. The mode changes live, on a network change or when the app comes back.
     */
    private void checkMode(final boolean first, final String path) {
        if (!getSharedPreferences(PREFS, MODE_PRIVATE).contains(KEY_SERVER)) {
            // paired but the home address of the app is missing (an older state): taken from the pairing; nothing at all: the search, never a blank page
            String lan = null;
            try { lan = RemoteClient.paired(getApplicationContext()) ? RemoteClient.endpoint(getApplicationContext()) : null; } catch (Throwable ignored) { /* none */ }
            if (lan != null && lan.contains(":")) {
                getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_SERVER, normalize(lan.substring(0, lan.lastIndexOf(':')))).apply();
                Diag.record("configured address restored from the pairing: " + lan);
            } else {
                Diag.record("no configured address and no pairing: searching");
                if (first || mode.isEmpty()) findServer();
                return;
            }
        }
        if (!checking.compareAndSet(false, true)) {
            if (android.os.SystemClock.elapsedRealtime() - checkStartedAt < WATCHDOG_MS) { recheckAfter = true; return; }       // not lost: it runs when this one ends
            Diag.record("a mode check ran for more than " + WATCHDOG_MS / 1000 + " s: another one starts");      // the old one is abandoned (its answer is still applied if it comes)
        }
        checkStartedAt = android.os.SystemClock.elapsedRealtime();
        if (first || mode.isEmpty() || shownAt == 0) armWatchdog();     // a page already on the screen is not "waiting": a slow check must not trip the stall watchdog (applyMode's load arms it)
        final String was = mode;
        new Thread(() -> {
            String target = "home", reason = "";
            boolean paired = false, revoked = false, revokedHomeOk = false;
            try {
                Context ac = getApplicationContext();
                paired = RemoteClient.paired(ac);
                pairedNow = paired;
                if (paired) {
                    // Paired: home only when a pinned mutual-TLS hello to the home address succeeds (it proves this is the real
                    // server). A plain answer on port 8098 alone proves nothing: any device may answer there.
                    // mobile data alone cannot reach the home address: no time lost on a timeout before the remote mode
                    boolean lanOk = lanPossible();
                    boolean home = false;
                    int tries = 0;
                    for (int i = 0; lanOk && !home; i++) {      // a lost hello is tried again (a second try, with the warm TLS session)
                        int budget = Startup.lanHelloBudget(i, android.os.SystemClock.elapsedRealtime() - checkStartedAt);
                        if (budget <= 0) break;
                        tries++;
                        home = RemoteClient.lanHello(ac, budget);
                    }
                    target = home ? "home" : "remote";
                    reason = home ? "maison : hello chiffré OK" : lanOk ? "distant : maison injoignable (" + tries + " essai(s), " + networkInfo() + ")" : "distant : pas de réseau local (données mobiles)";
                    if (!home && lanOk) Diag.record("home decision: no hello after " + tries + " try(ies) in " + (android.os.SystemClock.elapsedRealtime() - checkStartedAt) + " ms, was '" + was + "', " + networkInfo());
                    revoked = !home && RemoteClient.revoked(ac);
                    if (revoked) {                          // refused by the server: at home the plain page lets the person pair again
                        revokedHomeOk = ServerFinder.reachable(server(), 1500, 1500);
                        target = revokedHomeOk ? "home" : "remote";
                        reason = "révoqué par le serveur" + (revokedHomeOk ? " : page d'accueil (appairage possible)" : " : maison injoignable");
                    }
                } else {
                    boolean ok = ServerFinder.reachable(server(), 1500, 1500);
                    reason = (RemoteClient.incomplete(ac) ? "appairage incomplet" : "non appairé") + (ok ? " : le service local répond" : " : le service local ne répond pas");
                }
            } catch (Throwable e) {
                Diag.error("mode-check", e);
                target = paired ? "remote" : "home";
                reason = "erreur du test (" + e.getClass().getSimpleName() + ")";
            } finally {
                checking.set(false);                       // whatever happened above, the next change of network can decide again
                if (recheckAfter) { recheckAfter = false; ui.postDelayed(recheck, 300); }
            }
            final String t = target, why = reason;
            final boolean rev = revoked, revHome = revokedHomeOk;
            try {
                runOnUiThread(() -> {
                    try {
                        if (isFinishing() || isDestroyed()) return;
                        if (!rev) revokedDismissed = false;
                        revokedNow = rev; revokedHome = revHome;
                        Diag.setMode(t, why);
                        applyMode(t, first, path);
                        if (!"remote".equals(t)) lanFailures = 0;
                        scheduleLanRecheck();
                    } catch (Throwable e) {
                        Diag.error("apply-mode", e);
                        showProblem("apply-mode: " + e);
                    }
                });
            } catch (Throwable e) { /* gone */ }
        }, "mode-check").start();
    }

    /** Can the network the phone is on reach the home address (Wi-Fi, Ethernet, VPN)? Unknown counts as yes. */
    private boolean lanPossible() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            Network n = cm == null ? null : cm.getActiveNetwork();
            android.net.NetworkCapabilities nc = n == null ? null : cm.getNetworkCapabilities(n);
            if (nc == null) return Startup.lanPossible(false, false, false, false);
            return Startup.lanPossible(true, nc.hasTransport(android.net.NetworkCapabilities.TRANSPORT_WIFI),
                    nc.hasTransport(android.net.NetworkCapabilities.TRANSPORT_ETHERNET), nc.hasTransport(android.net.NetworkCapabilities.TRANSPORT_VPN));
        } catch (RuntimeException e) {
            return true;
        }
    }

    /** The default network as the phone sees it, for the diagnostic: transports, validated, metered. */
    private String networkInfo() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            Network n = cm == null ? null : cm.getActiveNetwork();
            android.net.NetworkCapabilities nc = n == null ? null : cm.getNetworkCapabilities(n);
            if (nc == null) return "network unknown";
            StringBuilder b = new StringBuilder("network");
            if (nc.hasTransport(android.net.NetworkCapabilities.TRANSPORT_WIFI)) b.append(" wifi");
            if (nc.hasTransport(android.net.NetworkCapabilities.TRANSPORT_ETHERNET)) b.append(" ethernet");
            if (nc.hasTransport(android.net.NetworkCapabilities.TRANSPORT_VPN)) b.append(" vpn");
            if (nc.hasTransport(android.net.NetworkCapabilities.TRANSPORT_CELLULAR)) b.append(" cellular");
            b.append(" validated=").append(nc.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_VALIDATED));
            b.append(" notmetered=").append(nc.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_NOT_METERED));
            return b.toString();
        } catch (RuntimeException e) {
            return "network ?";
        }
    }

    // ---- remote mode on Wi-Fi: the home network is looked for again, cheaply, with a back-off

    private volatile boolean started;                      // between onStart and onStop
    private volatile int lanFailures;                      // consecutive failed re-checks (reset on success or on a network change)
    private final Runnable lanRecheck = new Runnable() {
        @Override public void run() {
            if (isFinishing() || isDestroyed()) return;
            if (!Startup.lanRecheckDue(started, mode, lanPossible(), checking.get())) { scheduleLanRecheck(); return; }
            new Thread(() -> {
                boolean ok = false;
                try { ok = RemoteClient.lanHello(getApplicationContext(), 2500); } catch (Throwable ignored) { /* counted as a failure */ }
                final boolean up = ok;
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed()) return;
                    if (up && started && "remote".equals(mode)) {
                        Diag.record("re-check on Wi-Fi: home answers after " + lanFailures + " failed re-check(s): back to the home mode");
                        lanFailures = 0;
                        checkMode(false, null);              // the normal decision and switch (applyMode reloads once, only when the mode changes)
                    } else {
                        if (!up) lanFailures++;
                        scheduleLanRecheck();
                    }
                });
            }, "lan-recheck").start();
        }
    };

    /** Arms the next re-check when the mode is remote and the app is in front; cancels it otherwise. */
    private void scheduleLanRecheck() {
        ui.removeCallbacks(lanRecheck);
        if (started && "remote".equals(mode)) ui.postDelayed(lanRecheck, Startup.lanRecheckDelayMs(lanFailures));
    }

    /** The native "Server unreachable / Try again" page (with the hint when no Internet address is known). */
    private void showUnreachable() {
        showNative(RemoteProxy.unreachableHtml(this, true));
    }

    private void applyMode(String target, boolean first, String path) {
        if (revokedNow && !revokedDismissed) {                  // the message stays until the person acts: a network change does not reload over it
            if (!revokedShown || first || !target.equals(mode)) {
                mode = target;
                revokedShown = true;
                showNative(RemoteProxy.revokedHtml(this, revokedHome, true));
            }
            return;
        }
        if (Startup.keepPageOffline(first, mode, target, networkUp(), shownAt > 0, errorShown, RemoteProxy.hasCachedPage(this))) {
            Diag.record("no network and no copy of the page: the page on the screen stays");
            return;
        }
        boolean wasShown = revokedShown;
        revokedShown = false;
        if (!wasShown && !first && target.equals(mode) && !RemoteProxy.degraded()) return;     // a copy on the screen is asked for again
        mode = target;
        errorShown = false;
        offlineTried = false;
        RemoteProxy.setOfflineOnly(false);             // this decision may go to the network (the copy is still served when it does not answer in time)
        if (!"remote".equals(target)) RemoteProxy.clearDegraded();
        load(path);
        if (first && "home".equals(target)) watchUpdates();
        if ("remote".equals(target)) { PlayedLog.flush(getApplicationContext()); FavoriteLog.FAVORITES.flush(getApplicationContext()); FavoriteLog.LATER.flush(getApplicationContext()); FavoriteLog.SMART_HOME.flush(getApplicationContext()); }
    }

    @Override
    protected void onStart() {
        super.onStart();
        started = true;
        scheduleLanRecheck();
        RemoteProxy.setRecoveredListener(() -> ui.post(() -> {
            long now = android.os.SystemClock.elapsedRealtime();
            if (isFinishing() || isDestroyed() || web == null || !"remote".equals(mode) || !Startup.reloadDue(lastRecoveredAt, now, 3000)) return;
            lastRecoveredAt = now;
            Diag.record("server answered: the page is asked for again (mode remote)");
            errorShown = false;
            offlineTried = false;
            load(null);
        }));
        ui.removeCallbacks(degradedRetry);
        ui.postDelayed(degradedRetry, 10000);
        if (networkCallback == null) {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            if (cm != null) {
                networkCallback = new ConnectivityManager.NetworkCallback() {
                    @Override public void onAvailable(Network n) { settle(true); }
                    @Override public void onLost(Network n) { settle(true); }
                    @Override public void onLinkPropertiesChanged(Network n, android.net.LinkProperties lp) { settle(false); }
                    /** abort: another default network (what was in flight was bound to the old one). The server is looked for again without waiting for the person. */
                    private void settle(boolean abort) {
                        RemoteClient.networkChanged(abort);
                        lanFailures = 0;
                        ui.removeCallbacks(recheck);
                        ui.postDelayed(recheck, 1500);
                        ui.post(() -> RemoteProxy.warmLater(getApplicationContext()));
                    }
                };
                try { cm.registerDefaultNetworkCallback(networkCallback); } catch (RuntimeException e) { networkCallback = null; }
            }
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        started = false;
        ui.removeCallbacks(lanRecheck);
        ui.removeCallbacks(recheck);
        ui.removeCallbacks(degradedRetry);
        RemoteProxy.setRecoveredListener(null);
        if (networkCallback != null) {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            try { if (cm != null) cm.unregisterNetworkCallback(networkCallback); } catch (RuntimeException ignored) { /* not registered */ }
            networkCallback = null;
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        checkMode(mode.isEmpty(), null);
    }

    private void push(String function, String json) {
        final String js = "window." + function + " && window." + function + "(" + org.json.JSONObject.quote(json) + ")";
        runOnUiThread(() -> { if (web != null) web.evaluateJavascript(js, null); });
    }

    @Override
    protected void onNewIntent(Intent intent) {        // a notification touched while the app is open
        super.onNewIntent(intent);
        String path = path(intent);
        if (path != null && getSharedPreferences(PREFS, MODE_PRIVATE).contains(KEY_SERVER)) load(path);
    }

    private static String path(Intent intent) {
        String p = intent == null ? null : intent.getStringExtra(EXTRA_PATH);
        return p != null && p.startsWith("#/") ? p : null;
    }

    /** New versions, the OPPO's patch: told by a notification (UpdateWatch), the permission asked once. */
    private void watchUpdates() {
        UpdateWatch.schedule(this);
        askNotificationsOnce();
    }

    String server() {
        return getSharedPreferences(PREFS, MODE_PRIVATE).getString(KEY_SERVER, DEFAULT_SERVER);
    }

    /** A default network exists (false in airplane mode). Unknown counts as up. */
    private boolean networkUp() {
        try {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            Network n = cm == null ? null : cm.getActiveNetwork();
            android.net.NetworkCapabilities nc = n == null ? null : cm.getNetworkCapabilities(n);
            return nc != null && nc.hasCapability(android.net.NetworkCapabilities.NET_CAPABILITY_INTERNET);
        } catch (RuntimeException e) {
            return true;
        }
    }

    private void load() {
        load(null);
    }

    /** A page is being asked for (or a decision is being made): the watchdog looks at the screen from time to time (see Startup.stall). */
    private void armWatchdog() {
        askedAt = android.os.SystemClock.elapsedRealtime();
        ui.removeCallbacks(watchdog);
        ui.postDelayed(watchdog, 1000);
    }

    /** From the home mode to the remote one (the copy of the page, then the server wherever it answers). */
    private void switchToRemote(String why) {
        mode = "remote";
        Diag.setMode("remote", why);
        errorShown = false;
        offlineTried = false;
        RemoteProxy.setOfflineOnly(false);
        load(null);
    }

    private void watchdogFired() {
        if (isFinishing() || isDestroyed() || web == null) return;
        long now = android.os.SystemClock.elapsedRealtime();
        boolean paired = pairedNow;
        int what = Startup.stall(askedAt, shownAt, now, mode, paired, paired && RemoteProxy.hasCachedPage(this), offlineTried);
        switch (what) {
            case Startup.STALL_TO_REMOTE:
                // the home page does not come (the edge of the Wi-Fi, a link that died): the paired connection serves the copy and finds the server
                Diag.record("home page: nothing shown " + (now - askedAt) / 1000 + " s after the decision: remote mode (copy, then the server)");
                switchToRemote("maison trop lente : mode distant");
                return;
            case Startup.STALL_OFFLINE:
                Diag.record("remote page: nothing shown " + (now - askedAt) / 1000 + " s after the decision: the copy is shown, the server is looked for in the background");
                mode = "remote";
                errorShown = false;
                RemoteProxy.setOfflineOnly(true);
                load(null);
                offlineTried = true;                    // after load(): it re-arms the watchdog
                RemoteProxy.warmLater(getApplicationContext());
                return;
            case Startup.STALL_PROBLEM:
                showProblem("nothing shown " + (now - askedAt) / 1000 + " s after the decision (mode '" + mode + "', "
                        + (checking.get() ? "the mode check is still running" : "the page did not come") + ")");
                return;
            default:
                if (shownAt < askedAt) ui.postDelayed(watchdog, 1000);       // still waiting: look again; once something is on the screen the watchdog rests
        }
    }

    /** A native page (already complete): it is on the screen now. */
    private void showNative(String html) {
        if (web == null) return;
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
        shownAt = android.os.SystemClock.elapsedRealtime();
    }

    /** Never a blank screen: the reason, "Try again" and the diagnostic. */
    private void showProblem(String why) {
        try {
            Diag.record("problem page: " + why);
            ui.removeCallbacks(watchdog);
            showNative(RemoteProxy.errorHtml(this, why));
        } catch (Throwable e) {
            try { web.loadDataWithBaseURL(null, "<body style='background:#0e0f12;color:#fff;font:16px sans-serif;padding:24px'>" + android.text.TextUtils.htmlEncode(why) + "</body>", "text/html", "utf-8", null); } catch (Throwable ignored) { /* nothing more to do */ }
        }
    }

    private void load(String path) {
        String base = "remote".equals(mode) ? REMOTE_BASE : server().replaceAll("/+$", "");
        armWatchdog();
        web.loadUrl(base + "/" + (path == null ? "" : path));
    }

    /** "192.168.1.10" -> "http://192.168.1.10:8098" (the service's default port when none is given). */
    static String normalize(String value) {
        value = value.trim().replaceAll("/+$", "");
        if (!value.startsWith("http://") && !value.startsWith("https://")) value = "http://" + value;
        Uri u = Uri.parse(value);
        if (u.getHost() != null && u.getPort() < 0) value = value.replaceFirst("(https?://[^/]+)", "$1:8098");
        return value;
    }

    private void saveServer(String url) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_SERVER, normalize(url)).apply();
        errorShown = false;
        mode = "home";
        load();
        watchUpdates();
    }

    /** Looks for the service on the phone's network: one found is used at once, several are offered, none: typed. */
    private void findServer() {
        ProgressBar bar = new ProgressBar(this);
        LinearLayout row = new LinearLayout(this);
        row.setPadding(56, 40, 56, 16);
        row.setGravity(android.view.Gravity.CENTER_VERTICAL);
        TextView label = new TextView(this);
        label.setText(R.string.searching);
        label.setPadding(32, 0, 0, 0);
        row.addView(bar);
        row.addView(label);
        final boolean[] skipped = {false};
        final AlertDialog wait = new AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
                .setTitle(R.string.dialog_title)
                .setView(row)
                .setCancelable(false)
                .setNegativeButton(R.string.enter_address, (d, which) -> {
                    skipped[0] = true;
                    askServer(getString(R.string.server_prompt));
                })
                .show();
        new Thread(() -> {
            final List<String> found = ServerFinder.find(getApplicationContext());
            runOnUiThread(() -> {
                if (skipped[0] || isFinishing()) return;
                wait.dismiss();
                if (found.size() == 1) {
                    Toast.makeText(this, getString(R.string.server_found, Uri.parse(found.get(0)).getHost()), Toast.LENGTH_LONG).show();
                    saveServer(found.get(0));
                } else if (found.size() > 1) {
                    final String[] items = new String[found.size()];
                    for (int i = 0; i < items.length; i++) items[i] = Uri.parse(found.get(i)).getHost();
                    new AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
                            .setTitle(R.string.choose_server)
                            .setCancelable(false)
                            .setItems(items, (d, which) -> saveServer(found.get(which)))
                            .setNegativeButton(R.string.enter_address, (d, which) -> askServer(getString(R.string.server_prompt)))
                            .show();
                } else {
                    askServer(getString(R.string.server_not_found));
                }
            });
        }, "server-finder").start();
    }

    private void askServer(String message) {
        final EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setText(server());
        input.setSelectAllOnFocus(true);
        TextView label = new TextView(this);
        label.setText(message);
        label.setPadding(0, 0, 0, 16);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(56, 32, 56, 0);
        box.addView(label);
        box.addView(input);
        new AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
                .setTitle(R.string.dialog_title)
                .setView(box)
                .setCancelable(false)
                .setPositiveButton(R.string.connect, (d, which) -> saveServer(input.getText().toString()))
                .setNeutralButton(R.string.search, (d, which) -> findServer())
                .show();
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if ((keyCode == KeyEvent.KEYCODE_VOLUME_UP || keyCode == KeyEvent.KEYCODE_VOLUME_DOWN) && !LocalPlayer.active()) {
            MediaControls mc = MediaControls.peek();
            if (mc != null && mc.adjustVolume(keyCode == KeyEvent.KEYCODE_VOLUME_UP ? 1 : -1)) return true;
        }
        if (keyCode == KeyEvent.KEYCODE_BACK && web.canGoBack()) {
            web.goBack();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        LocalPlayer.clearListener(localListener);                // only if it is still ours: a newer screen has its own
        // The page no longer reports the state: do not leave a stale notification behind
        if (isFinishing()) {
            MediaControls controls = MediaControls.peek();
            if (controls != null) controls.hide();
        }
        super.onDestroy();
    }

    /** Android 13+: asks once for the notification permission (refused: only the notification is missing). */
    private void askNotificationsOnce() {
        if (Build.VERSION.SDK_INT < 33) return;
        if (checkSelfPermission("android.permission.POST_NOTIFICATIONS") == PackageManager.PERMISSION_GRANTED) return;
        SharedPreferences p = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (p.getBoolean(KEY_NOTIF_ASKED, false)) return;
        p.edit().putBoolean(KEY_NOTIF_ASKED, true).apply();
        requestPermissions(new String[] { "android.permission.POST_NOTIFICATIONS" }, NOTIFICATIONS);
    }

    /** What the WebView kept for the remote page's origin (its local storage, databases): gone when the pairing changes. Any thread. */
    private void clearRemoteWebData() {
        runOnUiThread(() -> {
            android.webkit.WebStorage.getInstance().deleteOrigin(REMOTE_BASE);
            if (web != null) web.clearCache(true);
        });
    }

    /** Functions exposed to the web page (window.OppoMusic). */
    private final class Bridge {
        /** The player state as served by GET /api/status, sent by the page on every update. */
        @JavascriptInterface
        public void status(final String json) {
            if (json == null) return;
            final String base = server().replaceAll("/+$", "");
            runOnUiThread(() -> {
                MediaControls controls = MediaControls.get(MainActivity.this);
                if (controls.apply(base, json)) askNotificationsOnce();
            });
        }

        @JavascriptInterface
        public void changeServer() {
            runOnUiThread(() -> askServer(getString(R.string.server_prompt)));
        }

        /** Remote access: the pairing state of this phone, as JSON ({"paired":false} or {"paired":true,"server":"host:port"}). */
        @JavascriptInterface
        public String remoteState() {
            return RemoteClient.state(MainActivity.this);
        }

        /**
         * Pairs with the server (the payload from POST /api/remote/pairing/start); the page gets window.onRemotePair(json).
         * The payload comes from a page loaded over plain HTTP, so nothing happens before the person confirms in a native
         * dialog that shows the server and the start of its key's fingerprint, and the server must be the one this app is set to.
         */
        @JavascriptInterface
        public void pair(final String payload) {
            final String host, fingerprint;
            try {
                org.json.JSONObject pl = new org.json.JSONObject(payload);
                String lan = pl.getString("lan");
                host = lan.substring(0, lan.lastIndexOf(':'));
                String spki = pl.getString("spki").toLowerCase();
                if (!spki.matches("[0-9a-f]{64}")) throw new IllegalArgumentException("bad_fingerprint");
                fingerprint = spki.substring(0, 4) + " " + spki.substring(4, 8) + " " + spki.substring(8, 12) + " " + spki.substring(12, 16);
            } catch (Exception e) {
                callPage("onRemotePair", "{\"ok\":false,\"error\":\"bad_payload\"}");
                return;
            }
            String configured = Uri.parse(server()).getHost();
            if (configured == null || !configured.equalsIgnoreCase(host)) {
                callPage("onRemotePair", "{\"ok\":false,\"error\":\"other_server\"}");
                return;
            }
            runOnUiThread(() -> new AlertDialog.Builder(MainActivity.this, android.R.style.Theme_Material_Dialog_Alert)
                    .setTitle(R.string.remote_pair_title)
                    .setMessage(getString(R.string.remote_pair_message, host, fingerprint))
                    .setPositiveButton(R.string.remote_pair_ok, (d, w) -> new Thread(() -> {
                        String out;
                        try {
                            out = new org.json.JSONObject().put("ok", true).put("name", RemoteClient.pair(MainActivity.this, payload)).toString();
                            clearRemoteWebData();                  // nothing the page kept for a former server stays
                        } catch (Exception e) {
                            String msg = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
                            try { out = new org.json.JSONObject().put("ok", false).put("error", msg).toString(); } catch (Exception x) { out = "{\"ok\":false}"; }
                        }
                        callPage("onRemotePair", out);
                    }, "remote-pair").start())
                    .setNegativeButton(R.string.remote_cancel, (d, w) -> callPage("onRemotePair", "{\"ok\":false,\"error\":\"cancelled\"}"))
                    .setOnCancelListener(d -> callPage("onRemotePair", "{\"ok\":false,\"error\":\"cancelled\"}"))
                    .show());
        }

        /** Forgets the pairing, after a native confirmation (a page must not be able to do it alone); then window.onRemoteUnpaired(). */
        @JavascriptInterface
        public void unpair() {
            runOnUiThread(() -> new AlertDialog.Builder(MainActivity.this, android.R.style.Theme_Material_Dialog_Alert)
                    .setTitle(R.string.remote_unpair_title)
                    .setMessage(R.string.remote_unpair_message)
                    .setPositiveButton(R.string.remote_unpair_ok, (d, w) -> {
                        RemoteClient.unpair(MainActivity.this);
                        clearRemoteWebData();
                        callPage("onRemoteUnpaired", "{}");
                        checkMode(false, null);          // away and now unpaired: back to the configured address
                    })
                    .setNegativeButton(R.string.remote_cancel, null)
                    .show());
        }

        /** Tries the encrypted connection (GET /r/v1/hello); the page gets window.onRemoteHello(json). */
        @JavascriptInterface
        public void remoteHello() {
            new Thread(() -> callPage("onRemoteHello", RemoteClient.hello(MainActivity.this)), "remote-hello").start();
        }

        private void callPage(String function, String json) {
            final String js = "window." + function + " && window." + function + "(" + org.json.JSONObject.quote(json) + ")";
            runOnUiThread(() -> web.evaluateJavascript(js, null));
        }

        /** Whether the phone has a network with Internet right now (false in airplane mode); the page does not rely on the WebView's navigator.onLine alone. */
        @JavascriptInterface
        public boolean online() { return networkUp(); }

        /** "remote" when the page comes from the paired server (away from home), else "home". */
        @JavascriptInterface
        public String mode() {
            return "remote".equals(mode) ? "remote" : "home";
        }

        /** Remote mode: the heart on an album. Kept and sent to the server (now, or later when there is no network); false when it cannot be kept. */
        @JavascriptInterface
        public boolean favorite(String album, boolean on) {
            if (!"remote".equals(mode) || album == null) return false;
            try { return FavoriteLog.FAVORITES.add(MainActivity.this, album, on); } catch (Throwable e) { Diag.error("favorite", e); return false; }
        }

        /** Remote mode: the choices the server has not taken yet, {"<album>":true|false}, to lay over its favourites list. */
        @JavascriptInterface
        public String favoritePending() {
            try { return FavoriteLog.FAVORITES.pendingJson(MainActivity.this); } catch (Throwable e) { return "{}"; }
        }

        /** Remote mode: "Listen later" on an album. Kept and sent to the server like the heart; false when it cannot be kept. */
        @JavascriptInterface
        public boolean later(String album, boolean on) {
            if (!"remote".equals(mode) || album == null) return false;
            try { return FavoriteLog.LATER.add(MainActivity.this, album, on); } catch (Throwable e) { Diag.error("later", e); return false; }
        }

        /** Remote mode: the Listen later choices the server has not taken yet, {"<album>":true|false}. */
        @JavascriptInterface
        public String laterPending() {
            try { return FavoriteLog.LATER.pendingJson(MainActivity.this); } catch (Throwable e) { return "{}"; }
        }

        /** Remote mode: "Show on the home page" for a smart list (the household's choice). Kept and sent to the server like the heart; false when it cannot be kept. */
        @JavascriptInterface
        public boolean smartHome(String list, boolean on) {
            if (!"remote".equals(mode) || list == null) return false;
            try { return FavoriteLog.SMART_HOME.add(MainActivity.this, list, on); } catch (Throwable e) { Diag.error("smart home", e); return false; }
        }

        /** Remote mode: the smart-list home choices the server has not taken yet, {"<list>":true|false}. */
        @JavascriptInterface
        public String smartHomePending() {
            try { return FavoriteLog.SMART_HOME.pendingJson(MainActivity.this); } catch (Throwable e) { return "{}"; }
        }

        /** The smart lists this phone keeps downloaded, as a JSON array of list ids. */
        @JavascriptInterface
        public String smartKept() {
            try { return new org.json.JSONArray(Downloads.keptLists(MainActivity.this)).toString(); } catch (Throwable e) { return "[]"; }
        }

        /** "Keep downloaded" for a smart list (per phone): the members become a source of the smart downloads. False when it cannot be kept. */
        @JavascriptInterface
        public boolean setSmartKept(String list, boolean on) {
            if (!"remote".equals(mode) || !RemotePaths.validId(list)) return false;
            try { return Downloads.setKeptList(getApplicationContext(), list, on); } catch (Throwable e) { Diag.error("smart kept", e); return false; }
        }

        /** Whether the home page shows its "Listen later" row (a setting of this phone; on by default). */
        @JavascriptInterface
        public boolean homeLater() {
            return getSharedPreferences("ui", MODE_PRIVATE).getBoolean("homeLater", true);
        }

        @JavascriptInterface
        public void setHomeLater(boolean on) {
            getSharedPreferences("ui", MODE_PRIVATE).edit().putBoolean("homeLater", on).apply();
        }

        /** Remote mode: plays a queue on this phone: {"items":[{album,key,title,artist,albumTitle,cover,duration,mode,source}],"index":n}. */
        @JavascriptInterface
        public void playLocal(final String json) {
            if (!"remote".equals(mode) || json == null) return;
            runOnUiThread(() -> {
                try {
                    LocalPlayer.get(MainActivity.this).playQueue(json);
                    askNotificationsOnce();
                } catch (Throwable e) { Diag.error("playLocal", e); }
            });
        }

        /** The phone's player: {state, item, position, duration, buffering, error, signal{format,rate,bits,channels,delivered}} (seconds). */
        @JavascriptInterface
        public String localState() {
            return LocalPlayer.stateNow(MainActivity.this);
        }

        /** The playback quality settings as JSON: {auto, wifi, mobile, levels[], network, ceiling, using, steps, reason}. */
        @JavascriptInterface
        public String playbackSettings() {
            return Playback.json(MainActivity.this);
        }

        /** Saves {auto?, wifi?, mobile?} (levels orig, hires96, cd, balanced, bandwidth); returns the settings. Applies from the next track. */
        @JavascriptInterface
        public String setPlayback(final String json) {
            return json == null ? Playback.json(MainActivity.this) : Playback.save(MainActivity.this, json);
        }

        /** play, pause, toggle, next, prev, stop, radio (endless radio from the playing track), seek (arg: seconds). */
        @JavascriptInterface
        public void localControl(final String cmd, final double arg) {
            if (cmd == null || !"remote".equals(mode)) return;
            runOnUiThread(() -> {
                try {
                    LocalPlayer p = LocalPlayer.get(MainActivity.this);
                    if ("seek".equals(cmd)) p.seekTo(Math.round(arg * 1000));
                    else if ("toggle".equals(cmd)) p.toggle();
                    else if ("radio".equals(cmd)) p.radioHere();
                    else p.command(cmd);
                } catch (Throwable e) { Diag.error("localControl " + cmd, e); }
            });
        }

        /** The "Pair again" button of the revoked page: the home page, at the settings where the phone can be paired again. */
        @JavascriptInterface
        public void pairAgain() {
            runOnUiThread(() -> {
                if (!revokedNow) return;
                revokedDismissed = true; revokedShown = false;
                mode = "home";
                errorShown = false;
                load("#/settings");
            });
        }

        /** The "Try again" of the native unreachable page: decides the mode again and loads the page. */
        @JavascriptInterface
        public void retry() {
            runOnUiThread(() -> { errorShown = false; offlineTried = false; RemoteProxy.setOfflineOnly(false); checkMode(true, null); });
        }

        /** The "Copy diagnostic" button of the native pages: the report goes to the clipboard. */
        @JavascriptInterface
        public void copyDiag() {
            final String text = Diag.report(MainActivity.this, "copied by the person (mode '" + mode + "')");
            runOnUiThread(() -> {
                try {
                    ((android.content.ClipboardManager) getSystemService(CLIPBOARD_SERVICE)).setPrimaryClip(android.content.ClipData.newPlainText("diagnostic", text));
                    Toast.makeText(MainActivity.this, R.string.diag_copied, Toast.LENGTH_SHORT).show();
                } catch (Throwable e) { Diag.error("copy diag", e); }
            });
        }

        /** The connection diagnostic as JSON (see Diag.info). */
        @JavascriptInterface
        public String diagInfo() {
            return Diag.info(MainActivity.this);
        }

        /** Sends the crash/error log to the server; the page gets window.onDiagSent({"ok":..}). */
        @JavascriptInterface
        public void diagSend() {
            new Thread(() -> callPage("onDiagSent", Diag.sendLog(MainActivity.this)), "diag-send").start();
        }

        /** Remote mode: downloads an album (key empty) or one track for offline listening, at the download quality. */
        @JavascriptInterface
        public void download(String album, String key) {
            if (!"remote".equals(mode) || !RemotePaths.validId(album)) return;
            try {
                Downloads.enqueue(MainActivity.this, album, key == null || key.isEmpty() ? null : key, OfflinePolicy.MANUAL);
                runOnUiThread(() -> askNotificationsOnce());          // the progress notification needs the permission on Android 13+
            } catch (Throwable e) { Diag.error("download", e); }
        }

        /** Removes a downloaded album (key empty) or track from the phone. */
        @JavascriptInterface
        public void downloadRemove(final String album, final String key) {
            if (!RemotePaths.validId(album)) return;
            new Thread(() -> {
                try {
                    if (key == null || key.isEmpty()) Downloads.removeAlbum(getApplicationContext(), album); else Downloads.removeTrack(getApplicationContext(), album, key);
                } catch (Throwable e) { Diag.error("downloadRemove", e); }
            }, "download-remove").start();
        }

        /** A smart download becomes a manual one (kept). */
        @JavascriptInterface
        public void downloadKeep(String album) {
            if (RemotePaths.validId(album)) OfflineStore.keep(MainActivity.this, album);
        }

        /** {quality, limit, used, free, running, error, active, queue, albums:{id:{origin,n,bytes}}}, or with an album id its tracks:{key:origin}. Works with no server. */
        @JavascriptInterface
        public String downloadState(String album) {
            return Downloads.stateJson(MainActivity.this, album);
        }

        /** Saves {quality?, wifiOnly?, smart?} (Settings > This phone > Downloads; levels as in downloadState); returns downloadState. */
        @JavascriptInterface
        public String setDownloadSettings(final String json) {
            return Downloads.saveSettings(MainActivity.this, json, "");
        }

        /** [{id, title, artist, ...}]: the downloaded albums as library entries, for those the server's library does not list. Works with no server. */
        @JavascriptInterface
        public String downloadedAlbums() {
            try { return OfflineStore.albumsInfo(MainActivity.this); } catch (Throwable e) { return "[]"; }
        }

        /** {albums:{id:{origin,n,bytes}}, keys:{id:["f:1","d0:2"]}}: every downloaded album and track in one call, to badge tiles and rows. Works with no server. */
        @JavascriptInterface
        public String downloadedMap() {
            try { return OfflineStore.downloadedMap(MainActivity.this).toString(); } catch (Throwable e) { return "{}"; }
        }

        /** This phone's id on the server (empty when not paired): the page marks "this phone" in its list of paired phones. */
        @JavascriptInterface
        public String deviceId() {
            try { return new org.json.JSONObject(RemoteClient.state(MainActivity.this)).optString("deviceId", ""); } catch (Throwable e) { return ""; }
        }

        /** Opens the downloads manager (a native screen that needs no server). */
        @JavascriptInterface
        public void openDownloads() {
            runOnUiThread(() -> startActivity(new android.content.Intent(MainActivity.this, DownloadsActivity.class)));
        }

        /** The phone queue: {"items":[...]} like playLocal; where = "next" or "end". */
        @JavascriptInterface
        public void queueAdd(final String json, final String where) {
            if (!"remote".equals(mode) || json == null) return;
            runOnUiThread(() -> {
                try { LocalPlayer.get(MainActivity.this).queueAdd(json, "next".equals(where)); askNotificationsOnce(); } catch (Throwable e) { Diag.error("queueAdd", e); }
            });
        }

        /** {"index","repeat","qv","items":[{album,key,title,artist,albumTitle,duration}]}. */
        @JavascriptInterface
        public String localQueue() {
            return LocalPlayer.queueNow(MainActivity.this);
        }

        /** remove (a = position), move (a -> b), jump (a), shuffle (the rest of the queue), repeat (a: 0 off, 1 all, 2 one). */
        @JavascriptInterface
        public void queueEdit(final String op, final int a, final int b) {
            if (op == null || !"remote".equals(mode)) return;
            runOnUiThread(() -> {
                try {
                    LocalPlayer p = LocalPlayer.get(MainActivity.this);
                    if ("remove".equals(op)) p.queueRemove(a);
                    else if ("move".equals(op)) p.queueMove(a, b);
                    else if ("jump".equals(op)) p.queueJump(a);
                    else if ("shuffle".equals(op)) p.shuffleRest();
                    else if ("repeat".equals(op)) p.setRepeat(a);
                } catch (Throwable e) { Diag.error("queueEdit " + op, e); }
            });
        }

        /** The app's version: {"name":"1.0.4-beta","code":8}. */
        @JavascriptInterface
        public String appInfo() {
            try {
                android.content.pm.PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
                return new JSONObject().put("name", pi.versionName).put("code", pi.versionCode).toString();
            } catch (Exception e) { return "{}"; }
        }

        @JavascriptInterface
        public String version() {
            return "1.0";
        }
    }
}
