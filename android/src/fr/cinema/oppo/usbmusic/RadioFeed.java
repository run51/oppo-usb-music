package fr.cinema.oppo.usbmusic;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import javax.net.ssl.HttpsURLConnection;

/** GET /r/v1/radio/next: more library tracks for the endless radio, as queue items. Blocking; an empty list on any failure. */
final class RadioFeed {
    private RadioFeed() {}

    static List<LocalPlayer.Item> next(Context c, String seed, int n, List<String> recent) {
        List<LocalPlayer.Item> out = new ArrayList<>();
        try {
            HttpsURLConnection h = RemoteClient.request(c, "GET", RadioQueue.nextPath(seed, n, recent), null, null, 6000, 20000);
            int code = h.getResponseCode();
            byte[] b = RemoteClient.body(h, 512 * 1024);
            if (code != 200) { Diag.record("radio: http_" + code); return out; }
            JSONArray items = new JSONObject(new String(b, "UTF-8")).optJSONArray("items");
            for (int i = 0; items != null && i < items.length(); i++) {
                LocalPlayer.Item it = LocalPlayer.Item.from(items.getJSONObject(i));
                if (it.valid() && !it.station()) out.add(it);
            }
        } catch (java.io.IOException e) {
            Diag.record("radio: " + e);
            return offline(c, seed, n, recent);        // no server: the radio goes on with what is on the phone
        } catch (Exception e) {
            Diag.record("radio: " + e);
        }
        return out;
    }

    /** Offline radio: downloaded tracks, the seed's artist first (the server does not ship similarity data with /r/v1/smart), then the rest; shuffled, no repeats of the recent ones. */
    static List<LocalPlayer.Item> offline(Context c, String seed, int n, List<String> recent) {
        List<LocalPlayer.Item> out = new ArrayList<>();
        try {
            java.util.Set<String> albums = new java.util.LinkedHashSet<>();
            for (OfflineStore.Entry e : OfflineStore.all(c)) albums.add(e.album);
            List<LocalPlayer.Item> same = new ArrayList<>(), other = new ArrayList<>();
            String artist = null;
            int colon = seed.indexOf(':');
            String seedAlbum = colon > 0 && !seed.startsWith("artist:") ? seed.substring(0, colon) : "";
            List<LocalPlayer.Item> all = new ArrayList<>();
            for (String id : albums) {
                String js = OfflineStore.queueJson(c, id);
                if (js == null) continue;
                JSONArray items = new JSONObject(js).getJSONArray("items");
                for (int i = 0; i < items.length(); i++) {
                    LocalPlayer.Item it = LocalPlayer.Item.from(items.getJSONObject(i));
                    if (!it.valid() || it.station() || recent.contains(it.ref())) continue;
                    all.add(it);
                    if (id.equals(seedAlbum) && artist == null) artist = it.artist;
                }
            }
            for (LocalPlayer.Item it : all) (artist != null && artist.equalsIgnoreCase(it.artist) ? same : other).add(it);
            java.util.Random r = new java.util.Random();
            java.util.Collections.shuffle(same, r);
            java.util.Collections.shuffle(other, r);
            for (LocalPlayer.Item it : same) if (out.size() < n) out.add(it);
            for (LocalPlayer.Item it : other) if (out.size() < n) out.add(it);
        } catch (Exception e) {
            Diag.record("radio offline: " + e);
        }
        return out;
    }
}
