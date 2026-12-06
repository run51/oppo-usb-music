package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * The phone's playback quality settings (Settings > This phone > Playback): Automatic on/off, the level on Wi-Fi, the level on
 * mobile data (a metered Wi-Fi, such as a phone's hotspot, counts as mobile), and the levels the server offered at its last hello.
 * The rules are in PlaybackLevels; this class holds the preferences, asks the network and keeps the Automatic memory for the process.
 */
final class Playback {
    private Playback() {}

    private static final String PREFS = "playback";
    static final PlaybackLevels.Auto AUTO = new PlaybackLevels.Auto();

    private static SharedPreferences prefs(Context c) { return c.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE); }

    static boolean auto(Context c) { return prefs(c).getBoolean("auto", true); }

    /** Gapless playback through the app's own engine. On; the page has no switch for it: a diagnostic flag only (save {"gapless": false}). */
    static boolean gapless(Context c) { return prefs(c).getBoolean("gapless", true); }

    static String wifi(Context c) {
        String v = prefs(c).getString("wifi", PlaybackLevels.DEFAULT_WIFI);
        return PlaybackLevels.valid(v) ? v : PlaybackLevels.DEFAULT_WIFI;
    }

    static String mobile(Context c) {
        String v = prefs(c).getString("mobile", PlaybackLevels.DEFAULT_MOBILE);
        return PlaybackLevels.valid(v) ? v : PlaybackLevels.DEFAULT_MOBILE;
    }

    /** True on mobile data and on any metered network (a hotspot Wi-Fi). Unknown counts as metered: the careful answer. */
    static boolean metered(Context c) {
        try {
            ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
            boolean m = cm == null || cm.isActiveNetworkMetered();
            AUTO.network(m);                                  // a change of network type starts Automatic afresh
            return m;
        } catch (RuntimeException e) {
            return true;
        }
    }

    /** What the server's last hello offered (all the levels when it never answered or is an older one). */
    static List<String> offered(Context c) {
        List<String> out = new ArrayList<>();
        try {
            JSONArray a = new JSONArray(prefs(c).getString("levels", "[]"));
            for (int i = 0; i < a.length(); i++) out.add(a.optString(i));
        } catch (JSONException ignored) { /* none */ }
        return out;
    }

    /** Remembers the levels of a hello answer. */
    static void learn(Context c, JSONObject hello) {
        JSONArray a = hello.optJSONArray("levels");
        if (a != null) prefs(c).edit().putString("levels", a.toString()).apply();
    }

    /** The level for the next track: the setting of the network now, stepped down by Automatic. */
    static String levelNow(Context c) {
        return AUTO.pick(PlaybackLevels.ceiling(metered(c), wifi(c), mobile(c)), auto(c), offered(c));
    }

    /** The settings as the page shows them. */
    static String json(Context c) {
        try {
            boolean metered = metered(c);
            String ceiling = PlaybackLevels.ceiling(metered, wifi(c), mobile(c));
            return new JSONObject().put("auto", auto(c)).put("wifi", wifi(c)).put("mobile", mobile(c))
                    .put("levels", new JSONArray(PlaybackLevels.available(offered(c)))).put("network", metered ? "mobile" : "wifi")
                    .put("ceiling", ceiling).put("using", AUTO.pick(ceiling, auto(c), offered(c))).put("steps", AUTO.steps())
                    .put("reason", AUTO.reason()).toString();
        } catch (JSONException e) {
            return "{}";
        }
    }

    /** Stores what the page sends ({auto, wifi, mobile}, each optional); unknown levels are ignored. Returns the settings. */
    static String save(Context c, String body) {
        try {
            JSONObject o = new JSONObject(body);
            SharedPreferences.Editor e = prefs(c).edit();
            if (o.has("auto")) e.putBoolean("auto", o.optBoolean("auto", true));
            if (o.has("gapless")) e.putBoolean("gapless", o.optBoolean("gapless", true));
            if (PlaybackLevels.valid(o.optString("wifi", ""))) e.putString("wifi", o.optString("wifi"));
            if (PlaybackLevels.valid(o.optString("mobile", ""))) e.putString("mobile", o.optString("mobile"));
            e.apply();
            AUTO.reset();
        } catch (JSONException ignored) { /* nothing changes */ }
        return json(c);
    }
}
