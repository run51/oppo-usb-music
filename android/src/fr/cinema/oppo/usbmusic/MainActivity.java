package fr.cinema.oppo.usbmusic;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.view.KeyEvent;
import android.view.Window;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.util.List;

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

    private WebView web;
    private boolean errorShown;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        Window w = getWindow();
        w.setStatusBarColor(Color.rgb(14, 15, 18));
        w.setNavigationBarColor(Color.rgb(24, 26, 32));

        web = new WebView(this);
        web.setBackgroundColor(Color.rgb(14, 15, 18));
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setSupportZoom(false);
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
                if (target.getHost() != null && target.getHost().equals(home.getHost())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, target)); } catch (ActivityNotFoundException e) { /* nothing to open it */ }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame() && !errorShown) {
                    errorShown = true;
                    askServer(getString(R.string.server_error, error.getDescription()));
                }
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                errorShown = false;
            }
        });

        if (state != null) web.restoreState(state);
        else if (getSharedPreferences(PREFS, MODE_PRIVATE).contains(KEY_SERVER)) { load(path(getIntent())); watchUpdates(); }
        else findServer();     // first start: look for it on the network, the address typed only if not found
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
        web.loadUrl(server().replaceAll("/+$", "") + "/" + (path == null ? "" : path));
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
        if (keyCode == KeyEvent.KEYCODE_VOLUME_UP || keyCode == KeyEvent.KEYCODE_VOLUME_DOWN) {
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

        @JavascriptInterface
        public String version() {
            return "1.0";
        }
    }
}
