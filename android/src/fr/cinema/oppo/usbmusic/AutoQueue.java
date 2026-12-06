package fr.cinema.oppo.usbmusic;

import java.util.ArrayList;
import java.util.List;

/**
 * The queue the car starts and the queue the car sees: which tracks of an album are played and where from, what to do when a voice
 * command names nothing, and the part of the queue sent to the head unit. No Android classes: checked by android/test/LogicTest.java.
 */
final class AutoQueue {
    private AutoQueue() {}

    /** Tracks the head unit is told about (it lists them): a window around the one playing. */
    static final int SHOWN = 50;
    static final int BEFORE = 5;

    /** A track of an album page, in the page's order (SACD or other tracks the phone cannot play have playable = false). */
    static final class Track {
        final String key, title, artist;
        final double seconds;
        final boolean playable;
        Track(String key, String title, String artist, double seconds, boolean playable) {
            this.key = key; this.title = title == null ? "" : title; this.artist = artist == null ? "" : artist; this.seconds = seconds; this.playable = playable;
        }
    }

    /** Only the playable tracks, order kept. */
    static List<Track> playable(List<Track> all) {
        List<Track> out = new ArrayList<>();
        for (Track t : all) if (t.playable && RemotePaths.validKey(t.key)) out.add(t);
        return out;
    }

    /** Where to start: the track asked for, else the first (a key that is not playable or not there starts at 0). */
    static int startIndex(List<Track> playable, String key) {
        if (key != null) for (int i = 0; i < playable.size(); i++) if (playable.get(i).key.equals(key)) return i;
        return 0;
    }

    /** The phone's own copy is used with no network round trip when it has the whole album; otherwise the server's list comes first (it knows every playable track). */
    static boolean useOwnFilesOnly(int heldTracks, int albumTracks) {
        return heldTracks > 0 && heldTracks >= albumTracks;
    }

    enum Plan { RESUME_QUEUE, LAST_PLAYED_ALBUM, SHUFFLE_DOWNLOADED, SERVER_HISTORY, NOTHING }

    /** What "play music" with no words does: go on with the queue, else the album played last on the phone (if downloaded or paired), else the downloaded albums shuffled, else the server's last album. */
    static Plan emptyVoice(boolean hasQueue, boolean hasLastAlbumHeld, int downloadedAlbums, boolean paired) {
        if (hasQueue) return Plan.RESUME_QUEUE;
        if (hasLastAlbumHeld) return Plan.LAST_PLAYED_ALBUM;
        if (downloadedAlbums > 0) return Plan.SHUFFLE_DOWNLOADED;
        if (paired) return Plan.SERVER_HISTORY;
        return Plan.NOTHING;
    }

    /** {from, to} of the queue entries shown to the head unit: SHOWN of them, starting a few before the current one. */
    static int[] shown(int size, int index) {
        if (size <= 0) return new int[] { 0, 0 };
        int from = Math.max(0, Math.min(index, size - 1) - BEFORE);
        return new int[] { from, Math.min(size, from + SHOWN) };
    }
}
