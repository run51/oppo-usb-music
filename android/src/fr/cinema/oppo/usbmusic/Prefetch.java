package fr.cinema.oppo.usbmusic;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.HashMap;
import java.util.Map;
import javax.net.ssl.HttpsURLConnection;

/** POST /r/v1/prepare: asks the server to have the next queue items ready at the chosen level (a conversion into its cache). */
final class Prefetch {
    private Prefetch() {}

    /** "album/key/level" - the key of the answers. */
    static String id(String album, String key, String level) { return album + "/" + key + "/" + level; }

    /** The state of each item asked for (ready, running, busy, error, unavailable), by id(); empty when the server did not answer. Blocking. */
    static Map<String, String> request(Context c, String[] albums, String[] keys, String level) {
        Map<String, String> out = new HashMap<>();
        try {
            String body = RemotePaths.prepareBody(albums, keys, level);
            if (body.endsWith("[]}")) return out;
            HttpsURLConnection h = RemoteClient.request(c, "POST", "/r/v1/prepare", null, body.getBytes("UTF-8"), 6000, 15000);
            int code = h.getResponseCode();
            byte[] b = RemoteClient.body(h, 64 * 1024);
            if (code != 200) { Diag.record("prepare: http_" + code); return out; }
            JSONArray items = new JSONObject(new String(b, "UTF-8")).optJSONArray("items");
            for (int i = 0; items != null && i < items.length(); i++) {
                JSONObject o = items.getJSONObject(i);
                out.put(id(o.optString("album"), o.optString("key"), level), o.optString("state", ""));
            }
        } catch (Exception e) {
            Diag.record("prepare: " + e);
        }
        return out;
    }
}
