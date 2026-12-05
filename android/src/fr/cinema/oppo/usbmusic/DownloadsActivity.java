package fr.cinema.oppo.usbmusic;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.CompoundButton;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * The downloads manager: a native screen that works with no server and no connection. Storage used against the limit, the settings
 * (download quality, limit, Wi-Fi only, smart downloads), what is being downloaded, and every album held with Play, Keep (a smart one
 * becomes a manual download) and Remove; "Remove smart downloads" and "Remove everything" at the bottom.
 */
public class DownloadsActivity extends Activity {
    private final Handler ui = new Handler(Looper.getMainLooper());
    private LinearLayout root;
    private final java.util.concurrent.ExecutorService io = java.util.concurrent.Executors.newSingleThreadExecutor();
    private String lastSig;                                  // what the screen shows now (main thread)
    private boolean loading, reload, destroyed;              // main thread
    private final Runnable refresh = new Runnable() { @Override public void run() { load(false); ui.postDelayed(this, 2000); } };

    /** What the screen shows, read off the main thread: the state, and the page (title, artist) of every album held. */
    private static final class Snap {
        String state;
        final Map<String, JSONObject> albums = new LinkedHashMap<>(), pages = new LinkedHashMap<>();
        String sig() {
            StringBuilder b = new StringBuilder(state);
            for (Map.Entry<String, JSONObject> e : albums.entrySet()) b.append('|').append(e.getKey()).append(e.getValue()).append(pages.get(e.getKey()));
            return b.toString();
        }
    }

    private Snap snapshot() throws org.json.JSONException {
        Snap sn = new Snap();
        sn.state = Downloads.stateJson(this, null);
        JSONObject sum = OfflineStore.summary(this);
        for (java.util.Iterator<String> it = sum.keys(); it.hasNext();) {
            String id = it.next();
            sn.albums.put(id, sum.getJSONObject(id));
            String js = OfflineStore.albumJson(this, id);
            JSONObject page;
            try { page = js == null ? new JSONObject() : new JSONObject(js); } catch (org.json.JSONException e) { page = new JSONObject(); }
            sn.pages.put(id, new JSONObject().put("title", page.optString("title", id)).put("artist", page.optString("artist")));
        }
        return sn;
    }

    /** Reads the state in the background, then rebuilds the screen on the main thread only when it changed (or `force`). */
    private void load(final boolean force) {
        if (loading) { reload = reload || force; return; }
        loading = true;
        if (force) lastSig = null;
        io.execute(() -> {
            Snap sn = null;
            try { sn = snapshot(); } catch (Exception e) { Diag.error("downloads screen", e); }
            final Snap got = sn;
            ui.post(() -> {
                loading = false;
                if (destroyed) return;
                if (got != null) {
                    String sig = got.sig();
                    if (!sig.equals(lastSig)) { lastSig = sig; build(got); }
                }
                if (reload) { reload = false; load(true); }
            });
        });
    }

    /** A change to the store or the queue, off the main thread, then the screen is read again. */
    private void work(final Runnable r) {
        io.execute(() -> { try { r.run(); } catch (Throwable t) { Diag.error("downloads action", t); } ui.post(() -> load(true)); });
    }

    static String size(long b) {
        if (b >= 1L << 30) return String.format(Locale.ROOT, "%.1f GB", b / (double) (1L << 30));
        return String.format(Locale.ROOT, "%d MB", Math.round(b / (double) (1L << 20)));
    }

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setTitle(R.string.downloads);
        ScrollView sv = new ScrollView(this);
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int p = (int) (16 * getResources().getDisplayMetrics().density);
        root.setPadding(p, p, p, p);
        sv.addView(root);
        sv.setBackgroundColor(Color.parseColor("#0e0f12"));
        setContentView(sv);
    }

    @Override protected void onResume() { super.onResume(); ui.post(refresh); }
    @Override protected void onPause() { ui.removeCallbacks(refresh); super.onPause(); }
    @Override protected void onDestroy() { destroyed = true; ui.removeCallbacks(refresh); io.shutdown(); super.onDestroy(); }

    private TextView text(String s, int sp, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(Color.parseColor(bold ? "#f6f3ee" : "#aaaaaa"));
        if (bold) t.setTypeface(null, android.graphics.Typeface.BOLD);
        t.setPadding(0, 8, 0, 8);
        return t;
    }

    private Button button(String s, View.OnClickListener l) {
        Button x = new Button(this);
        x.setText(s);
        x.setAllCaps(false);
        x.setOnClickListener(l);
        return x;
    }

    private String levelName(String l) {
        switch (l) {
            case "orig": return getString(R.string.lvl_orig);
            case "cd": return getString(R.string.lvl_cd);
            case "balanced": return getString(R.string.lvl_balanced);
            case "bandwidth": return getString(R.string.lvl_bandwidth);
            default: return getString(R.string.lvl_hires96);
        }
    }

    private String errorText(String e) {
        if (e == null || e.isEmpty()) return "";
        if (e.equals("limit")) return getString(R.string.dl_err_limit);
        if (e.equals("space")) return getString(R.string.dl_err_space);
        if (e.equals("wifi")) return getString(R.string.dl_err_wifi);
        if (e.equals("network")) return getString(R.string.dl_err_network);
        if (e.equals("sha")) return getString(R.string.dl_err_sha);
        if (e.equals("not_paired")) return getString(R.string.dl_err_paired);
        return getString(R.string.dl_err_other, e);
    }

    private void build(Snap sn) {
        try {
            root.removeAllViews();
            JSONObject st = new JSONObject(sn.state);
            long used = st.optLong("used"), limit = st.optLong("limit"), free = st.optLong("free");
            root.addView(text(getString(R.string.downloads), 22, true));
            root.addView(text(getString(R.string.dl_storage, size(used), size(limit), size(free)), 14, false));
            ProgressBar pb = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
            pb.setMax(1000);
            pb.setProgress(limit > 0 ? (int) Math.min(1000, used * 1000 / limit) : 0);
            root.addView(pb);
            String err = errorText(st.optString("error"));
            if (!err.isEmpty()) { TextView t = text(err, 14, false); t.setTextColor(Color.parseColor("#e8a0a0")); root.addView(t); }
            JSONObject active = st.optJSONObject("active");
            if (active != null) {
                root.addView(text(getString(R.string.downloading) + ": " + active.optString("title") + " (" + Math.min(100, active.optLong("albumDone") * 100 / Math.max(1, active.optLong("albumTotal"))) + " %)", 14, true));
            }
            if (st.optJSONArray("queue") != null && st.optJSONArray("queue").length() > 0)
                root.addView(button(getString(R.string.dl_cancel_queue, st.optJSONArray("queue").length()), v -> work(() -> Downloads.cancelAll(this))));

            // settings
            root.addView(text(getString(R.string.dl_settings), 16, true));
            root.addView(button(getString(R.string.dl_quality, levelName(Downloads.quality(this))), v -> chooseQuality()));
            final TextView limitText = text(getString(R.string.dl_limit, size(limit)), 14, false);
            root.addView(limitText);
            SeekBar sb = new SeekBar(this);
            final long cap = Math.max(1L << 30, free + used);
            final long step = 256L << 20;
            sb.setMax((int) (cap / step));
            sb.setProgress((int) Math.min(cap / step, limit / step));
            sb.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
                public void onProgressChanged(SeekBar s, int v, boolean user) { if (user) limitText.setText(getString(R.string.dl_limit, size(Math.max(step, v * step)))); }
                public void onStartTrackingTouch(SeekBar s) { ui.removeCallbacks(refresh); }
                public void onStopTrackingTouch(SeekBar s) { Downloads.setLimit(DownloadsActivity.this, Math.max(step, s.getProgress() * step)); lastSig = null; ui.post(refresh); }
            });
            root.addView(sb);
            root.addView(toggle(getString(R.string.dl_wifi_only), Downloads.wifiOnly(this), (b, on) -> { Downloads.setWifiOnly(this, on); if (Downloads.smartOn(this)) SmartDownloadJob.schedule(this); }));
            root.addView(text(getString(R.string.dl_smart), 16, true));
            root.addView(text(getString(R.string.dl_smart_help), 13, false));
            root.addView(toggle(getString(R.string.dl_smart_on), Downloads.smartOn(this), (b, on) -> saveSmart(on, null, null, null)));
            root.addView(toggle(getString(R.string.dl_smart_charging), Downloads.smartCharging(this), (b, on) -> saveSmart(null, on, null, null)));
            root.addView(toggle(getString(R.string.dl_smart_idle), Downloads.smartIdle(this), (b, on) -> saveSmart(null, null, on, null)));
            root.addView(button(getString(R.string.dl_smart_sources), v -> chooseSources()));
            root.addView(button(getString(R.string.dl_smart_now), v -> {
                Toast.makeText(this, R.string.dl_smart_started, Toast.LENGTH_SHORT).show();
                new Thread(() -> {
                    final String r = SmartDownloadJob.runNow(getApplicationContext());
                    ui.post(() -> Toast.makeText(this, getString(R.string.dl_smart_result, r), Toast.LENGTH_LONG).show());
                }, "smart-now").start();
            }));

            // the albums held
            root.addView(text(getString(R.string.dl_albums), 16, true));
            Map<String, JSONObject> albums = sn.albums;
            if (albums.isEmpty()) root.addView(text(getString(R.string.dl_none), 14, false));
            for (final Map.Entry<String, JSONObject> e : albums.entrySet()) {
                final String id = e.getKey();
                final JSONObject a = sn.pages.get(id);
                String origin = e.getValue().optString("origin");
                LinearLayout row = new LinearLayout(this);
                row.setOrientation(LinearLayout.VERTICAL);
                row.addView(text(a.optString("title", id) + " - " + a.optString("artist"), 15, true));
                row.addView(text(size(e.getValue().optLong("bytes")) + " - " + getString(e.getValue().optInt("n") == 1 ? R.string.dl_one_track : R.string.dl_n_tracks, e.getValue().optInt("n"))
                        + " - " + getString("manual".equals(origin) ? R.string.dl_manual : "smart".equals(origin) ? R.string.dl_smart_badge : R.string.dl_mixed), 13, false));
                LinearLayout btns = new LinearLayout(this);
                btns.setGravity(Gravity.START);
                btns.addView(button(getString(R.string.dl_play), v -> io.execute(() -> {
                    final String q = OfflineStore.queueJson(this, id);
                    if (q != null) ui.post(() -> { if (!destroyed) { LocalPlayer.get(this).playQueue(q); finish(); } });
                })));
                if (!"manual".equals(origin)) btns.addView(button(getString(R.string.dl_keep), v -> work(() -> OfflineStore.keep(this, id))));
                btns.addView(button(getString(R.string.dl_remove), v -> new AlertDialog.Builder(this).setMessage(getString(R.string.dl_remove_confirm, a.optString("title", id)))
                        .setPositiveButton(R.string.dl_remove, (d, w) -> work(() -> Downloads.removeAlbum(this, id))).setNegativeButton(R.string.cancel, null).show()));
                row.addView(btns);
                root.addView(row);
            }
            root.addView(button(getString(R.string.dl_remove_smart), v -> new AlertDialog.Builder(this).setMessage(R.string.dl_remove_smart_confirm)
                    .setPositiveButton(R.string.dl_remove, (d, w) -> work(() -> Downloads.removeSmart(this))).setNegativeButton(R.string.cancel, null).show()));
            root.addView(button(getString(R.string.dl_remove_all), v -> new AlertDialog.Builder(this).setMessage(R.string.dl_remove_all_confirm)
                    .setPositiveButton(R.string.dl_remove, (d, w) -> work(() -> Downloads.removeAll(this))).setNegativeButton(R.string.cancel, null).show()));
        } catch (Exception e) {
            Diag.error("downloads screen", e);
        }
    }

    private Switch toggle(String label, boolean on, CompoundButton.OnCheckedChangeListener l) {
        Switch s = new Switch(this);
        s.setText(label);
        s.setTextColor(Color.parseColor("#f6f3ee"));
        s.setChecked(on);
        s.setOnCheckedChangeListener(l);
        return s;
    }

    private void saveSmart(Boolean on, Boolean charging, Boolean idle, String sources) {
        Downloads.setSmart(this, on != null ? on : Downloads.smartOn(this), Downloads.smartLimit(this), charging != null ? charging : Downloads.smartCharging(this),
                idle != null ? idle : Downloads.smartIdle(this), sources != null ? sources : Downloads.smartSources(this));
    }

    private void chooseQuality() {
        final String[] ids = Downloads.LEVELS;
        String[] names = new String[ids.length];
        int cur = 0;
        for (int i = 0; i < ids.length; i++) { names[i] = levelName(ids[i]); if (ids[i].equals(Downloads.quality(this))) cur = i; }
        new AlertDialog.Builder(this).setTitle(R.string.dl_quality_title).setSingleChoiceItems(names, cur, (d, w) -> {
            Downloads.setQuality(this, ids[w]);
            d.dismiss();
            Toast.makeText(this, R.string.dl_quality_note, Toast.LENGTH_LONG).show();
            load(true);
        }).show();
    }

    private void chooseSources() {
        final String[] ids = { "favorite", "recent", "discovery" };
        final String[] names = { getString(R.string.dl_src_favorite), getString(R.string.dl_src_recent), getString(R.string.dl_src_discovery) };
        final boolean[] on = new boolean[3];
        String cur = "," + Downloads.smartSources(this) + ",";
        for (int i = 0; i < 3; i++) on[i] = cur.contains("," + ids[i] + ",");
        new AlertDialog.Builder(this).setTitle(R.string.dl_smart_sources).setMultiChoiceItems(names, on, (d, w, c) -> on[w] = c)
                .setPositiveButton(android.R.string.ok, (d, w) -> {
                    List<String> out = new ArrayList<>();
                    for (int i = 0; i < 3; i++) if (on[i]) out.add(ids[i]);
                    saveSmart(null, null, null, String.join(",", out));
                }).show();
    }
}
