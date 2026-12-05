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
    private volatile boolean pairedNow;                     // from the last mode check: paired and usable
    private volatile String mode = "";                       // "home" (the service on the local network), "remote" (the paired server, away), "" before the first check
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final AtomicBoolean checking = new AtomicBoolean();
    private ConnectivityManager.NetworkCallback networkCallback;
    private final LocalPlayer.Listener localListener = new LocalPlayer.Listener() { public void onState(String json) { push("onLocalState", json); } };
    private final Runnable recheck = new Runnable() { @Override public void run() { checkMode(false, null); } };

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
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
                    return RemoteProxy.handle(MainActivity.this, request.getMethod(), u, request.getRequestHeaders());
                }
                String scheme = u.getScheme();
                if ("remote".equals(mode) && ("http".equals(scheme) || "https".equals(scheme)))
                    return new WebResourceResponse("text/plain", "utf-8", 403, "Forbidden", new java.util.HashMap<String, String>(), new java.io.ByteArrayInputStream(new byte[0]));
                return null;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame() && !errorShown) {
                    errorShown = true;
                    Diag.record("page load failed (" + mode + "): " + error.getDescription());
                    // paired (at home or away) the home-address dialog never shows: the server is the paired one, whatever the address
                    if ("remote".equals(mode) || pairedNow) showUnreachable();
                    else askServer(getString(R.string.server_error, error.getDescription()));
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                errorShown = false;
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
        if (!getSharedPreferences(PREFS, MODE_PRIVATE).contains(KEY_SERVER)) return;
        if (!checking.compareAndSet(false, true)) return;
        final String was = mode;
        new Thread(() -> {
            String target = "home", reason = "";
            boolean paired = false;
            try {
                Context ac = getApplicationContext();
                paired = RemoteClient.paired(ac);
                pairedNow = paired;
                if (paired) {
                    // Paired: home only when a pinned mutual-TLS hello to the home address succeeds (it proves this is the real
                    // server). A plain answer on port 8098 alone proves nothing: any device may answer there.
                    boolean home = RemoteClient.lanHello(ac, 1500);
                    if (!home && "home".equals(was)) home = RemoteClient.lanHello(ac, 1500);
                    target = home ? "home" : "remote";
                    reason = home ? "maison : hello chiffré OK" : "distant : maison injoignable";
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
            }
            final String t = target, why = reason;
            try {
                runOnUiThread(() -> {
                    try {
                        if (isFinishing() || isDestroyed()) return;
                        Diag.setMode(t, why);
                        applyMode(t, first, path);
                    } catch (Throwable e) {
                        Diag.error("apply-mode", e);
                    }
                });
            } catch (Throwable e) { /* gone */ }
        }, "mode-check").start();
    }

    /** The native "Server unreachable / Try again" page (with the hint when no Internet address is known). */
    private void showUnreachable() {
        if (web != null) web.loadDataWithBaseURL(null, RemoteProxy.unreachableHtml(this, true), "text/html", "utf-8", null);
    }

    private void applyMode(String target, boolean first, String path) {
        if (!first && target.equals(mode)) return;
        mode = target;
        errorShown = false;
        load(path);
        if (first && "home".equals(target)) watchUpdates();
        if ("remote".equals(target)) { PlayedLog.flush(getApplicationContext()); FavoriteLog.flush(getApplicationContext()); }
    }

    @Override
    protected void onStart() {
        super.onStart();
        if (networkCallback == null) {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            if (cm != null) {
                networkCallback = new ConnectivityManager.NetworkCallback() {
                    @Override public void onAvailable(Network n) { settle(); }
                    @Override public void onLost(Network n) { settle(); }
                    @Override public void onLinkPropertiesChanged(Network n, android.net.LinkProperties lp) { settle(); }
                    private void settle() { RemoteClient.networkChanged(); ui.removeCallbacks(recheck); ui.postDelayed(recheck, 1500); }
                };
                try { cm.registerDefaultNetworkCallback(networkCallback); } catch (RuntimeException e) { networkCallback = null; }
            }
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        ui.removeCallbacks(recheck);
        if (networkCallback != null) {
            ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
            try { if (cm != null) cm.unregisterNetworkCallback(networkCallback); } catch (RuntimeException ignored) { /* not registered */ }
            networkCallback = null;
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (!mode.isEmpty()) checkMode(false, null);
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

    private void load() {
        load(null);
    }

    private void load(String path) {
        String base = "remote".equals(mode) ? REMOTE_BASE : server().replaceAll("/+$", "");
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

        /** "remote" when the page comes from the paired server (away from home), else "home". */
        @JavascriptInterface
        public String mode() {
            return "remote".equals(mode) ? "remote" : "home";
        }

        /** Remote mode: the heart on an album. Kept and sent to the server (now, or later when there is no network); false when it cannot be kept. */
        @JavascriptInterface
        public boolean favorite(String album, boolean on) {
            if (!"remote".equals(mode) || album == null) return false;
            try { return FavoriteLog.add(MainActivity.this, album, on); } catch (Throwable e) { Diag.error("favorite", e); return false; }
        }

        /** Remote mode: the choices the server has not taken yet, {"<album>":true|false}, to lay over its favourites list. */
        @JavascriptInterface
        public String favoritePending() {
            try { return FavoriteLog.pendingJson(MainActivity.this); } catch (Throwable e) { return "{}"; }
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

        /** play, pause, toggle, next, prev, stop, seek (arg: seconds). */
        @JavascriptInterface
        public void localControl(final String cmd, final double arg) {
            if (cmd == null || !"remote".equals(mode)) return;
            runOnUiThread(() -> {
                try {
                    LocalPlayer p = LocalPlayer.get(MainActivity.this);
                    if ("seek".equals(cmd)) p.seekTo(Math.round(arg * 1000));
                    else if ("toggle".equals(cmd)) p.toggle();
                    else p.command(cmd);
                } catch (Throwable e) { Diag.error("localControl " + cmd, e); }
            });
        }

        /** The "Try again" of the native unreachable page: decides the mode again and loads the page. */
        @JavascriptInterface
        public void retry() {
            runOnUiThread(() -> { errorShown = false; checkMode(true, null); });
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

        @JavascriptInterface
        public String version() {
            return "1.0";
        }
    }
}
