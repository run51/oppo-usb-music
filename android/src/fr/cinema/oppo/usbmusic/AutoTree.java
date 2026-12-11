package fr.cinema.oppo.usbmusic;

import java.text.Normalizer;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The car's browse tree (Android Auto, through AutoBrowserService): the id scheme, the rows, the paging and the caps.
 * No Android classes, no JSON: checked by android/test/LogicTest.java on a plain JVM.
 *
 * Ids: "root"; the folders of TABLE ("home", "dl", "library", "radio", "recent", "later", "fav", "library/smart", "radio/featured"); "radio/featured/&lt;section&gt;";
 * a smart list "sl/&lt;12 hex&gt;" (its albums);
 * an album "a/&lt;12 hex&gt;" (browsable and playable); a track "t/&lt;album&gt;/&lt;key&gt;"; a station "s/&lt;id&gt;"; "shuffle" (the downloaded
 * albums shuffled); "notice" (the one row shown when nothing can be listed).
 */
final class AutoTree {
    private AutoTree() {}

    static final String ROOT = "root", HOME = "home", DOWNLOADED = "dl", LIBRARY = "library", RADIO = "radio", RECENT = "recent", LATER = "later",
            FAVORITES = "fav", LIB_ALBUMS = "library/albums", LIB_ARTISTS = "library/artists", LIB_GENRES = "library/genres", LIB_SMART = "library/smart", FEATURED = "radio/featured",
            SHUFFLE = "shuffle", ENDLESS = "endless", NOTICE = "notice";

    static final int LIST = 1, GRID = 2;

    /** One folder of the tree. titleKey names a string resource (values and values-fr), icon is a drawable name or "" (none), style is how the
     *  folder's children are laid out in the car (LIST or GRID). A group is not a folder: its albums sit inside its parent under a group title. */
    static final class Def {
        final String id, parent, titleKey, icon;
        final int style;
        final boolean group;
        Def(String id, String parent, String titleKey, String icon, int style, boolean group) {
            this.id = id; this.parent = parent; this.titleKey = titleKey; this.icon = icon; this.style = style; this.group = group;
        }
    }

    /**
     * THE TREE, in display order (the approved mock-up). Android Auto shows at most 4 tabs under the root: keep the root at 4 entries. To
     * reorder, rename or move a folder, change this table (and the strings it names); the rest of the code only follows it.
     * Left out: Playlists (the server has none yet). Smart lists sit in the Library tab: the household's lists, each with its albums.
     */
    static final Def[] TABLE = {
        new Def(HOME, ROOT, "auto_home", "", GRID, false),            // the three groups below, as album grids under group titles
        new Def(DOWNLOADED, ROOT, "auto_downloaded", "", GRID, false),
        new Def(LIBRARY, ROOT, "auto_library", "", LIST, false),
        new Def(RADIO, ROOT, "auto_radio", "", LIST, false),
        new Def(RECENT, HOME, "auto_recent", "", GRID, true),
        new Def(LATER, HOME, "auto_later", "", GRID, true),
        new Def(FAVORITES, HOME, "auto_favorites", "", GRID, true),
        new Def(LIB_ALBUMS, LIBRARY, "auto_albums", "ic_auto_album", GRID, false),
        new Def(LIB_ARTISTS, LIBRARY, "auto_artists", "ic_auto_artist", LIST, false),
        new Def(LIB_GENRES, LIBRARY, "auto_genres", "ic_auto_genre", LIST, false),
        new Def(LIB_SMART, LIBRARY, "auto_smart", "", LIST, false),
        new Def(FEATURED, RADIO, "auto_featured", "ic_auto_radio", LIST, false),
    };

    static Def def(String id) { for (Def d : TABLE) if (d.id.equals(id)) return d; return null; }

    /** The folders directly under a parent, in table order (groups apart). */
    static List<Def> children(String parent) {
        List<Def> out = new ArrayList<>();
        for (Def d : TABLE) if (d.parent.equals(parent) && !d.group) out.add(d);
        return out;
    }

    /** The groups of a parent (Home), in table order. */
    static List<Def> groups(String parent) {
        List<Def> out = new ArrayList<>();
        for (Def d : TABLE) if (d.parent.equals(parent) && d.group) out.add(d);
        return out;
    }

    /** Albums per group on Home. */
    static final int GROUP_CAP = 20;
    /** Rows in one answer (Android Auto shows a long list badly). */
    static final int PAGE_CAP = 100;
    /** Rows in one list overall, however many pages are asked for (the rest is reached through the artist and genre folders and the voice search). */
    static final int LIST_CAP = 100;

    enum Kind { LIST, ALBUM, ALBUM_SHUFFLE, ALBUM_RADIO, TRACK, STATION, SECTION, ARTIST, GENRE, SMART, SHUFFLE, ENDLESS, NOTICE, BAD }

    /** A parsed media id. */
    static final class Node {
        final Kind kind;
        final String id, album, key, station, section, artist, genre, list;
        Node(Kind kind, String id, String album, String key, String station, String section, String artist, String genre) { this(kind, id, album, key, station, section, artist, genre, null); }
        Node(Kind kind, String id, String album, String key, String station, String section, String artist, String genre, String list) {
            this.kind = kind; this.id = id; this.album = album; this.key = key; this.station = station; this.section = section; this.artist = artist; this.genre = genre; this.list = list;
        }
    }

    private static final Pattern SECTION = Pattern.compile("^[A-Za-z][A-Za-z0-9]{0,24}$");
    private static final Pattern SLUG = Pattern.compile("^[\\p{Ll}\\p{Lo}\\p{N}]+(?:-[\\p{Ll}\\p{Lo}\\p{N}]+)*$");

    static String album(String id) { return "a/" + id; }

    static String track(String album, String key) { return "t/" + album + "/" + key; }

    static String station(String id) { return "s/" + id; }

    static String section(String name) { return FEATURED + "/" + name; }

    static String albumShuffle(String id) { return "ash/" + id; }

    static String albumRadio(String id) { return "arad/" + id; }

    static String artist(String id) { return "ar/" + id; }

    static String genre(String slug) { return "g/" + slug; }

    static String smartList(String id) { return "sl/" + id; }

    private static Node n(Kind k, String id) { return new Node(k, id, null, null, null, null, null, null); }

    static Node parse(String id) {
        if (id == null) return bad(id);
        for (Def d : TABLE) if (d.id.equals(id) && !d.group) return n(Kind.LIST, id);
        switch (id) {
            case ROOT: case RECENT: case LATER: case FAVORITES: return n(Kind.LIST, id);
            case SHUFFLE: return n(Kind.SHUFFLE, id);
            case ENDLESS: return n(Kind.ENDLESS, id);
            case NOTICE: return n(Kind.NOTICE, id);
            default: break;
        }
        String[][] pre = { { "ash/", "AS" }, { "arad/", "AR" }, { "a/", "A" } };
        for (String[] p : pre) {
            if (!id.startsWith(p[0])) continue;
            String a = id.substring(p[0].length());
            if (!RemotePaths.validId(a)) return bad(id);
            Kind k = "AS".equals(p[1]) ? Kind.ALBUM_SHUFFLE : "AR".equals(p[1]) ? Kind.ALBUM_RADIO : Kind.ALBUM;
            return new Node(k, id, a, null, null, null, null, null);
        }
        if (id.startsWith("ar/")) {
            String a = id.substring(3);
            return RemotePaths.validId(a) ? new Node(Kind.ARTIST, id, null, null, null, null, a, null) : bad(id);
        }
        if (id.startsWith("sl/")) {
            String l = id.substring(3);
            return RemotePaths.validId(l) ? new Node(Kind.SMART, id, null, null, null, null, null, null, l) : bad(id);
        }
        if (id.startsWith("g/")) {
            String g = id.substring(2);
            return g.length() <= 60 && SLUG.matcher(g).matches() ? new Node(Kind.GENRE, id, null, null, null, null, null, g) : bad(id);
        }
        if (id.startsWith("t/")) {
            String[] p = id.substring(2).split("/", -1);
            return p.length == 2 && RemotePaths.validId(p[0]) && RemotePaths.validKey(p[1]) ? new Node(Kind.TRACK, id, p[0], p[1], null, null, null, null) : bad(id);
        }
        if (id.startsWith("s/")) {
            String s = id.substring(2);
            return RadioQueue.validStationId(s) ? new Node(Kind.STATION, id, null, null, s, null, null, null) : bad(id);
        }
        if (id.startsWith(FEATURED + "/")) {
            String s = id.substring(FEATURED.length() + 1);
            return SECTION.matcher(s).matches() ? new Node(Kind.SECTION, id, null, null, null, s, null, null) : bad(id);
        }
        return bad(id);
    }

    private static Node bad(String id) { return n(Kind.BAD, id); }

    // ---------------------------------------------------------------- rows

    static final class Album {
        final String id, title, artist, artistId, genre;
        Album(String id, String title, String artist) { this(id, title, artist, "", ""); }
        Album(String id, String title, String artist, String artistId, String genre) {
            this.id = id; this.title = title == null ? "" : title; this.artist = artist == null ? "" : artist;
            this.artistId = artistId == null ? "" : artistId; this.genre = genre == null ? "" : genre;
        }
    }

    static final class Artist {
        final String id, name, coverAlbum;
        final int albums;
        Artist(String id, String name, String coverAlbum, int albums) { this.id = id; this.name = name; this.coverAlbum = coverAlbum; this.albums = albums; }
    }

    static final class Genre {
        final String slug, name;
        final int albums;
        Genre(String slug, String name, int albums) { this.slug = slug; this.name = name; this.albums = albums; }
    }

    /** Artists of a set of albums (by artist id), A-Z. */
    static List<Artist> artists(List<Album> albums) {
        java.util.LinkedHashMap<String, int[]> n = new java.util.LinkedHashMap<>();
        java.util.Map<String, Album> first = new java.util.HashMap<>();
        for (Album a : albums) {
            if (!RemotePaths.validId(a.artistId)) continue;
            int[] c = n.get(a.artistId);
            if (c == null) { c = new int[1]; n.put(a.artistId, c); first.put(a.artistId, a); }
            c[0]++;
        }
        List<Artist> out = new ArrayList<>();
        for (java.util.Map.Entry<String, int[]> e : n.entrySet()) out.add(new Artist(e.getKey(), first.get(e.getKey()).artist, first.get(e.getKey()).id, e.getValue()[0]));
        Collections.sort(out, new Comparator<Artist>() { @Override public int compare(Artist x, Artist y) { return fold(x.name).compareTo(fold(y.name)); } });
        return out;
    }

    /** "Jazz & Blues" -> "jazz-blues": the id of a genre (letters and digits of the folded name, at most 60 characters). "" for none. */
    static String slug(String genre) {
        String f = fold(genre).replace(' ', '-');
        return f.length() > 60 ? f.substring(0, 60).replaceAll("-+$", "") : f;
    }

    /** Genres of a set of albums, A-Z; two spellings that fold the same are one genre. */
    static List<Genre> genres(List<Album> albums) {
        java.util.LinkedHashMap<String, int[]> n = new java.util.LinkedHashMap<>();
        java.util.Map<String, String> name = new java.util.HashMap<>();
        for (Album a : albums) {
            String sl = slug(a.genre);
            if (sl.isEmpty()) continue;
            int[] c = n.get(sl);
            if (c == null) { c = new int[1]; n.put(sl, c); name.put(sl, a.genre.trim()); }
            c[0]++;
        }
        List<Genre> out = new ArrayList<>();
        for (java.util.Map.Entry<String, int[]> e : n.entrySet()) out.add(new Genre(e.getKey(), name.get(e.getKey()), e.getValue()[0]));
        Collections.sort(out, new Comparator<Genre>() { @Override public int compare(Genre x, Genre y) { return x.slug.compareTo(y.slug); } });
        return out;
    }

    static List<Album> ofArtist(List<Album> albums, String artistId) {
        List<Album> out = new ArrayList<>();
        for (Album a : albums) if (a.artistId.equals(artistId)) out.add(a);
        return sortedByTitle(out);
    }

    static List<Album> ofGenre(List<Album> albums, String slug) {
        List<Album> out = new ArrayList<>();
        for (Album a : albums) if (slug(a.genre).equals(slug)) out.add(a);
        return sorted(out);
    }

    static List<Album> sortedByTitle(List<Album> in) {
        List<Album> out = new ArrayList<>(in);
        Collections.sort(out, new Comparator<Album>() { @Override public int compare(Album x, Album y) { return fold(x.title).compareTo(fold(y.title)); } });
        return out;
    }

    static final class Station {
        final String id, name, sub, logo;
        Station(String id, String name, String sub, String logo) {
            this.id = id; this.name = name == null ? "" : name; this.sub = sub == null ? "" : sub; this.logo = logo == null ? "" : logo;
        }
    }

    /** One line of a list. icon is "cover/&lt;album&gt;" or "logo/&lt;station&gt;" (the CoverProvider's path), "" for none. */
    static final class Row {
        final String mediaId, title, subtitle, icon;
        final boolean browsable, playable;
        Row(String mediaId, String title, String subtitle, String icon, boolean browsable, boolean playable) {
            this.mediaId = mediaId; this.title = title; this.subtitle = subtitle; this.icon = icon; this.browsable = browsable; this.playable = playable;
        }
    }

    static Row albumRow(Album a) {
        return new Row(album(a.id), a.title.isEmpty() ? a.id : a.title, a.artist, "cover/" + a.id, true, false);
    }

    static Row stationRow(Station s) {
        return new Row(station(s.id), s.name.isEmpty() ? s.id : s.name, s.sub, s.logo.isEmpty() ? "" : "logo/" + s.id, false, true);
    }

    static Row trackRow(String album, String key, String title, String artist, int n) {
        return new Row(track(album, key), title.isEmpty() ? "" + n : title, artist, "cover/" + album, false, true);
    }

    static Row artistRow(Artist a) { return new Row(artist(a.id), a.name, "", "cover/" + a.coverAlbum, true, false); }

    static Row genreRow(Genre g) { return new Row(genre(g.slug), g.name, "", "", true, false); }

    /** A smart list of the server: its id, the name to show, the albums in its order, and whether it has a rule on what a phone holds. */
    static final class SmartList {
        final String id, name;
        final List<String> albums;
        final boolean phone, any;
        final List<Boolean> phoneRules;       // for each rule on what the phone holds: true = "downloaded", false = "not downloaded"
        SmartList(String id, String name, List<String> albums, boolean phone, boolean any, List<Boolean> phoneRules) {
            this.id = id; this.name = name == null ? "" : name; this.albums = albums; this.phone = phone; this.any = any; this.phoneRules = phoneRules;
        }
    }

    /** A list as a folder row: its name, how many albums, the cover of its first one. */
    static Row smartRow(SmartList l, String countText, String firstAlbum) {
        return new Row(smartList(l.id), l.name.isEmpty() ? l.id : l.name, countText, firstAlbum == null || firstAlbum.isEmpty() ? "" : "cover/" + firstAlbum, true, false);
    }

    /** The albums of a list for the car. A rule on what the phone holds (the server leaves it out) is applied with `held`: all the rules must hold, or, for a list
     *  that keeps what matches any rule, nothing is added or taken away. No server (live false): only what the phone holds. */
    static List<String> smartMembers(SmartList l, Set<String> held, boolean live) {
        List<String> out = new ArrayList<>();
        for (String id : l.albums) {
            boolean keep = true;
            if (l.phone && !l.any) for (Boolean yes : l.phoneRules) if (held.contains(id) != yes) keep = false;
            if (!live && !held.contains(id)) keep = false;
            if (keep) out.add(id);
        }
        return out;
    }

    static List<Row> albumRows(List<Album> albums) {
        List<Row> out = new ArrayList<>();
        for (Album a : albums) out.add(albumRow(a));
        return out;
    }

    // ---------------------------------------------------------------- paging

    /** {from, to} of the rows to send. No paging asked for (page < 0): the first PAGE_CAP. Otherwise page `page` of `size` rows (at most PAGE_CAP), inside LIST_CAP. */
    static int[] window(int total, int page, int size) {
        int cap = Math.min(Math.max(0, total), LIST_CAP);
        if (page < 0 || size <= 0) return new int[] { 0, Math.min(cap, PAGE_CAP) };
        int s = Math.min(size, PAGE_CAP);
        long from = (long) page * s;
        if (from >= cap) return new int[] { cap, cap };
        return new int[] { (int) from, (int) Math.min(cap, from + s) };
    }

    static <T> List<T> page(List<T> all, int page, int size) {
        int[] w = window(all.size(), page, size);
        return new ArrayList<>(all.subList(w[0], w[1]));
    }

    // ---------------------------------------------------------------- lists

    /** Case-insensitive artist, then title: the order of the Downloaded list. */
    static List<Album> sorted(List<Album> in) {
        List<Album> out = new ArrayList<>(in);
        Collections.sort(out, new Comparator<Album>() {
            @Override public int compare(Album x, Album y) {
                int c = fold(x.artist).compareTo(fold(y.artist));
                return c != 0 ? c : fold(x.title).compareTo(fold(y.title));
            }
        });
        return out;
    }

    /** Without the albums the phone does not hold (what the car can still play with no server). */
    static List<Album> held(List<Album> in, Set<String> heldIds) {
        List<Album> out = new ArrayList<>();
        for (Album a : in) if (heldIds.contains(a.id)) out.add(a);
        return out;
    }

    /** The albums for a list of ids, in the ids' order, from what is known; unknown ids and repeats are dropped. */
    static List<Album> resolve(List<String> ids, java.util.Map<String, Album> known) {
        List<Album> out = new ArrayList<>();
        java.util.Set<String> seen = new java.util.HashSet<>();
        for (String id : ids) {
            Album a = known.get(id);
            if (a != null && seen.add(id)) out.add(a);
        }
        return out;
    }

    // ---------------------------------------------------------------- what to say when nothing works

    enum Problem { NONE, NOT_PAIRED, UNREACHABLE }

    /** The error to show in the car: nothing paired and nothing on the phone, or a server that does not answer with nothing on the phone. */
    static Problem problem(boolean paired, int downloaded, boolean reachable) {
        if (downloaded > 0) return Problem.NONE;
        if (!paired) return Problem.NOT_PAIRED;
        return reachable ? Problem.NONE : Problem.UNREACHABLE;
    }

    /** The label of a radio section the server sends (home list keys), else the key itself; "" for the ones listed apart (favorites). */
    static String sectionKey(String key) {
        if (key == null || "favorites".equals(key) || "genres".equals(key) || !SECTION.matcher(key).matches()) return "";
        return key;
    }

    // ---------------------------------------------------------------- text helpers (shared with the search)

    /** Lower case, accents removed, anything but letters and digits turned into one space. */
    static String fold(String s) {
        if (s == null) return "";
        String n = Normalizer.normalize(s, Normalizer.Form.NFD).replaceAll("\\p{M}+", "");
        Matcher m = Pattern.compile("[^\\p{L}\\p{N}]+").matcher(n.toLowerCase(Locale.ROOT));
        return m.replaceAll(" ").trim();
    }
}
