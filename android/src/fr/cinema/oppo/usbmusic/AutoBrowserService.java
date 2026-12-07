package fr.cinema.oppo.usbmusic;

import android.content.Context;
import android.media.MediaDescription;
import android.media.browse.MediaBrowser;
import android.media.session.MediaSession;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.service.media.MediaBrowserService;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The phone's library for the car (Android Auto): a MediaBrowserService that shares LocalPlayer's one MediaSession, so the car, the
 * notification and the page all drive the same playback. The tree is AutoTree.TABLE; the data comes from AutoLibrary (downloaded
 * albums with no network, the server's lists through the paired connection); playing is AutoPlay. Only the callers of AutoCallers
 * get the root. Lists are capped (AutoTree.PAGE_CAP per answer, LIST_CAP per list).
 */
public class AutoBrowserService extends MediaBrowserService {
    private static final ExecutorService IO = Executors.newCachedThreadPool();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final String STYLE_SUPPORTED = "android.media.browse.CONTENT_STYLE_SUPPORTED",
            STYLE_BROWSABLE = "android.media.browse.CONTENT_STYLE_BROWSABLE_HINT",
            STYLE_PLAYABLE = "android.media.browse.CONTENT_STYLE_PLAYABLE_HINT",
            STYLE_GROUP_TITLE = "android.media.browse.CONTENT_STYLE_GROUP_TITLE_HINT";

    @Override
    public void onCreate() {
        super.onCreate();
        try { setSessionToken(LocalPlayer.get(this).sessionToken()); } catch (Throwable e) { Diag.error("auto session", e); }
        AutoLibrary.warm(getApplicationContext());
    }

    @Override
    public BrowserRoot onGetRoot(String clientPackageName, int clientUid, Bundle rootHints) {
        String[] pkgs = getPackageManager().getPackagesForUid(clientUid);
        if (!AutoCallers.allowed(clientPackageName, clientUid, pkgs, getPackageName(), android.os.Process.myUid(), android.os.Process.SYSTEM_UID)) {
            Diag.record("auto: caller refused " + clientPackageName);
            return null;
        }
        Bundle extras = new Bundle();
        extras.putBoolean(STYLE_SUPPORTED, true);
        extras.putInt(STYLE_BROWSABLE, AutoTree.GRID);
        extras.putInt(STYLE_PLAYABLE, AutoTree.LIST);
        return new BrowserRoot(AutoTree.ROOT, extras);
    }

    @Override
    public void onLoadChildren(String parentId, Result<List<MediaBrowser.MediaItem>> result) { load(parentId, result, -1, 0); }

    @Override
    public void onLoadChildren(String parentId, Result<List<MediaBrowser.MediaItem>> result, Bundle options) {
        int page = options == null ? -1 : options.getInt(MediaBrowser.EXTRA_PAGE, -1);
        int size = options == null ? 0 : options.getInt(MediaBrowser.EXTRA_PAGE_SIZE, 0);
        load(parentId, result, page, size);
    }

    private void load(final String parentId, final Result<List<MediaBrowser.MediaItem>> result, final int page, final int size) {
        result.detach();
        final Context c = getApplicationContext();
        IO.execute(() -> {
            List<MediaBrowser.MediaItem> out = new ArrayList<>();
            try { out = children(c, parentId, page, size); } catch (Throwable e) { Diag.error("auto children " + parentId, e); }
            final List<MediaBrowser.MediaItem> done = out;
            MAIN.post(() -> { try { result.sendResult(done); } catch (RuntimeException e) { Diag.error("auto result", e); } });
        });
    }

    // ---------------------------------------------------------------- the tree

    private String title(Context c, String key) {
        int id = c.getResources().getIdentifier(key, "string", R.class.getPackage().getName());
        return id == 0 ? key : c.getString(id);
    }

    private MediaBrowser.MediaItem folder(Context c, AutoTree.Def d) {
        Bundle ex = new Bundle();
        ex.putInt(STYLE_BROWSABLE, d.style);
        ex.putInt(STYLE_PLAYABLE, d.style);
        MediaDescription.Builder b = new MediaDescription.Builder().setMediaId(d.id).setTitle(title(c, d.titleKey)).setExtras(ex);
        if (!d.icon.isEmpty()) {
            int res = c.getResources().getIdentifier(d.icon, "drawable", R.class.getPackage().getName());
            if (res != 0) b.setIconUri(Uri.parse("android.resource://" + c.getPackageName() + "/" + res));
        }
        return new MediaBrowser.MediaItem(b.build(), MediaBrowser.MediaItem.FLAG_BROWSABLE);
    }

    private MediaBrowser.MediaItem item(Context c, AutoTree.Row r, String group) {
        MediaDescription.Builder b = new MediaDescription.Builder().setMediaId(r.mediaId).setTitle(r.title).setSubtitle(r.subtitle);
        if (r.icon.startsWith("res/")) {
            int res = c.getResources().getIdentifier(r.icon.substring(4), "drawable", R.class.getPackage().getName());
            if (res != 0) b.setIconUri(Uri.parse("android.resource://" + c.getPackageName() + "/" + res));
        } else if (!r.icon.isEmpty()) b.setIconUri(Uri.parse("content://" + CoverProvider.AUTHORITY + "/" + r.icon));
        Bundle ex = new Bundle();
        if (r.browsable) {                          // an album opens on its tracks, as a list
            ex.putInt(STYLE_PLAYABLE, AutoTree.LIST);
            ex.putInt(STYLE_BROWSABLE, AutoTree.LIST);
        }
        if (group != null) ex.putString(STYLE_GROUP_TITLE, group);
        if (!ex.isEmpty()) b.setExtras(ex);
        int flags = (r.browsable ? MediaBrowser.MediaItem.FLAG_BROWSABLE : 0) | (r.playable ? MediaBrowser.MediaItem.FLAG_PLAYABLE : 0);
        return new MediaBrowser.MediaItem(b.build(), flags);
    }

    private List<MediaBrowser.MediaItem> rows(Context c, List<AutoTree.Row> rows, int page, int size) {
        List<MediaBrowser.MediaItem> out = new ArrayList<>();
        for (AutoTree.Row r : AutoTree.page(rows, page, size)) out.add(item(c, r, null));
        return out;
    }

    private AutoTree.Row textRow(Context c, String id, int title, int sub, String icon) {
        return new AutoTree.Row(id, c.getString(title), sub == 0 ? "" : c.getString(sub), icon, false, true);
    }

    /** What a problem looks like in the tree: one row, and (when it is an error) the car's playback screen in error. */
    private List<MediaBrowser.MediaItem> notice(final Context c, AutoTree.Problem p) {
        final String msg = c.getString(p == AutoTree.Problem.NOT_PAIRED ? R.string.auto_err_not_paired : R.string.auto_err_unreachable);
        MAIN.post(() -> LocalPlayer.get(c).carError(msg));
        return noticeRow(msg);
    }

    private List<MediaBrowser.MediaItem> noticeRow(String msg) {
        List<MediaBrowser.MediaItem> out = new ArrayList<>();
        out.add(new MediaBrowser.MediaItem(new MediaDescription.Builder().setMediaId(AutoTree.NOTICE).setTitle(msg).build(), MediaBrowser.MediaItem.FLAG_BROWSABLE));
        return out;
    }

    /** The server does not answer but the phone holds music: say so, and point at Downloaded (no error state: Downloaded plays). */
    private List<MediaBrowser.MediaItem> serverDown(Context c) {
        AutoTree.Problem p = AutoTree.problem(AutoLibrary.paired(c), OfflineStore.all(c).size(), false);
        return p != AutoTree.Problem.NONE ? notice(c, p) : noticeRow(c.getString(R.string.auto_server_down));
    }

    private List<AutoTree.Row> stationRows(Context c, List<AutoTree.Station> stations) {
        List<AutoTree.Row> rows = new ArrayList<>();
        for (AutoTree.Station s : stations) {
            String air = LocalPlayer.onAirTitle(s.id);               // the title on air, when this station is the one playing
            rows.add(AutoTree.stationRow(new AutoTree.Station(s.id, s.name, air.isEmpty() ? s.sub : air, s.logo)));
        }
        return rows;
    }

    private List<MediaBrowser.MediaItem> children(Context c, String parentId, int page, int size) {
        AutoTree.Node n = AutoTree.parse(parentId);
        List<MediaBrowser.MediaItem> out = new ArrayList<>();
        switch (n.kind) {
            case ALBUM: {                      // Play, Shuffle, Radio from this album, then the tracks
                if (page <= 0) {
                    out.add(item(c, textRow(c, AutoTree.album(n.album), R.string.auto_play, 0, "res/ic_media_play"), null));
                    out.add(item(c, textRow(c, AutoTree.albumShuffle(n.album), R.string.auto_shuffle_album, 0, "res/ic_auto_shuffle"), null));
                    out.add(item(c, textRow(c, AutoTree.albumRadio(n.album), R.string.auto_radio_album, 0, "res/ic_auto_radio"), null));
                }
                out.addAll(rows(c, AutoLibrary.trackRows(c, n.album), page, size));
                return out;
            }
            case ARTIST: return rows(c, AutoTree.albumRows(AutoLibrary.ofArtist(c, n.artist)), page, size);
            case GENRE: return rows(c, AutoTree.albumRows(AutoLibrary.ofGenre(c, n.genre)), page, size);
            case SMART: return rows(c, AutoTree.albumRows(AutoLibrary.smartAlbums(c, n.list)), page, size);
            case SECTION: return rows(c, stationRows(c, AutoLibrary.sectionStations(c, n.section)), page, size);
            case LIST: break;
            default: return out;
        }
        String id = n.id;
        if (AutoTree.ROOT.equals(id)) {
            AutoTree.Problem p = AutoTree.problem(AutoLibrary.paired(c), OfflineStore.all(c).size(), true);
            if (p == AutoTree.Problem.NOT_PAIRED) return notice(c, p);
            for (AutoTree.Def d : AutoTree.children(AutoTree.ROOT)) out.add(folder(c, d));
            return out;
        }
        if (AutoTree.HOME.equals(id)) {          // the groups, as album grids under their titles
            boolean reachable = false;
            AutoTree.Album last = null;              // the album played last: one tap on it resumes it, ahead of the groups
            for (AutoTree.Def g : AutoTree.groups(AutoTree.HOME)) {
                AutoLibrary.Listing l = AutoLibrary.albums(c, g.id);
                reachable |= l.reachable;
                if (AutoTree.RECENT.equals(g.id) && !l.albums.isEmpty()) last = l.albums.get(0);
                List<AutoTree.Album> some = l.albums.size() > AutoTree.GROUP_CAP ? l.albums.subList(0, AutoTree.GROUP_CAP) : l.albums;
                for (AutoTree.Row r : AutoTree.albumRows(some)) out.add(item(c, r, title(c, g.titleKey)));
            }
            if (out.isEmpty() && !reachable) return serverDown(c);
            if (last != null) {
                AutoTree.Row r = new AutoTree.Row(AutoTree.album(last.id), String.format(java.util.Locale.ROOT, c.getString(R.string.auto_resume_album), last.title.isEmpty() ? last.id : last.title),
                        last.artist, "cover/" + last.id, false, true);
                out.add(0, item(c, r, c.getString(R.string.auto_resume)));
            }
            return out;
        }
        if (AutoTree.LIBRARY.equals(id)) {
            for (AutoTree.Def d : AutoTree.children(AutoTree.LIBRARY)) out.add(folder(c, d));
            return out;
        }
        if (AutoTree.LIB_ARTISTS.equals(id)) {
            List<AutoTree.Row> rows = new ArrayList<>();
            for (AutoTree.Artist a : AutoLibrary.artists(c)) rows.add(AutoTree.artistRow(a));
            return rows.isEmpty() ? serverDown(c) : rows(c, rows, page, size);
        }
        if (AutoTree.LIB_GENRES.equals(id)) {
            List<AutoTree.Row> rows = new ArrayList<>();
            for (AutoTree.Genre g : AutoLibrary.genres(c)) rows.add(AutoTree.genreRow(g));
            return rows.isEmpty() ? serverDown(c) : rows(c, rows, page, size);
        }
        if (AutoTree.LIB_SMART.equals(id)) {
            List<AutoTree.Row> rows = new ArrayList<>();
            boolean[] live = new boolean[1];
            Set<String> held = AutoLibrary.heldIds(c);
            for (AutoTree.SmartList l : AutoLibrary.smartLists(c, live)) {
                List<String> m = AutoTree.smartMembers(l, held, live[0]);
                rows.add(AutoTree.smartRow(l, m.size() == 1 ? c.getString(R.string.auto_one_album) : String.format(java.util.Locale.ROOT, c.getString(R.string.auto_n_albums), m.size()), m.isEmpty() ? "" : m.get(0)));
            }
            return rows.isEmpty() ? serverDown(c) : rows(c, rows, page, size);
        }
        if (AutoTree.RADIO.equals(id)) {
            if (page <= 0) out.add(item(c, textRow(c, AutoTree.ENDLESS, R.string.auto_endless, R.string.auto_endless_sub, "res/ic_auto_radio"), null));
            List<AutoTree.Station> st = AutoLibrary.favoriteStations(c);
            out.addAll(rows(c, stationRows(c, st), page, size));
            if (page <= 0) {
                if (st.isEmpty() && AutoLibrary.paired(c)) out.addAll(serverDown(c));
                else for (AutoTree.Def d : AutoTree.children(AutoTree.RADIO)) out.add(folder(c, d));
            }
            return out;
        }
        if (AutoTree.FEATURED.equals(id)) {
            for (String key : AutoLibrary.featuredSections(c)) {
                int res = c.getResources().getIdentifier("auto_sec_" + key.toLowerCase(java.util.Locale.ROOT), "string", R.class.getPackage().getName());
                out.add(new MediaBrowser.MediaItem(new MediaDescription.Builder().setMediaId(AutoTree.section(key)).setTitle(res == 0 ? key : c.getString(res)).build(),
                        MediaBrowser.MediaItem.FLAG_BROWSABLE));
            }
            return out;
        }
        // the album lists: downloaded, library albums
        AutoLibrary.Listing l = AutoLibrary.albums(c, id);
        if (!l.reachable && l.albums.isEmpty()) return serverDown(c);
        List<AutoTree.Row> rows = AutoTree.albumRows(l.albums);
        if (AutoTree.DOWNLOADED.equals(id) && !rows.isEmpty() && page <= 0)
            out.add(item(c, textRow(c, AutoTree.SHUFFLE, R.string.auto_shuffle, R.string.auto_shuffle_sub, "res/ic_auto_shuffle"), null));
        out.addAll(rows(c, rows, page, size));
        return out;
    }
}
