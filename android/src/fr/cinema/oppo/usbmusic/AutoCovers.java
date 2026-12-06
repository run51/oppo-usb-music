package fr.cinema.oppo.usbmusic;

import android.content.Context;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Cover and logo bytes: the downloaded album's own copy first (works with no network), else the server through the proxy's copy. Blocking. */
final class AutoCovers {
    private AutoCovers() {}

    private static final Pattern COVER = Pattern.compile("^/api/cover/([0-9a-f]{12})(?:\\?.*)?$");

    /** pathQuery is what the queue items carry: /api/cover/&lt;album&gt;?s=600 or /r/v1/radio/logo/&lt;station&gt;. Null when neither has it. */
    static byte[] bytes(Context c, String pathQuery) {
        Matcher m = COVER.matcher(pathQuery);
        if (m.matches()) {
            byte[] own = OfflineStore.cover(c, m.group(1));
            if (own != null && own.length > 0) return own;
        }
        if (!AutoLibrary.paired(c) || !AutoLibrary.online(c)) return null;
        return RemoteProxy.fetch(c, pathQuery);
    }
}
