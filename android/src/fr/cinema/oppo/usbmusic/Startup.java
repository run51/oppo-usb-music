package fr.cinema.oppo.usbmusic;

import java.util.Map;

/**
 * What the app decides at start from what an earlier version left on the phone, with no Android classes so that a test can run it
 * on the state an older build wrote (preferences as a map). Two questions: what the stored pairing says (paired, incomplete, none,
 * revoked), and, once the network has been asked, which page to load. The second one never answers "nothing": every plan loads a page
 * (the page itself, or a native one that says what is wrong).
 */
final class Startup {
    private Startup() {}

    /** What the "remote" preferences say. */
    static final class Pairing {
        int state = PairingState.NONE;
        String lan;                       // the home address to use (completed from an older record when it lacked one), null when none
        boolean revoked;                  // the flag of the last refusal (absent in what older builds wrote)
        boolean completed;                // lan was restored from the configured server: the caller stores it
    }

    private static String str(Map<String, ?> m, String k) {
        Object v = m.get(k);
        return v instanceof String ? (String) v : null;
    }

    /** Reads the preferences as an older or the current build wrote them. A value of an unexpected type counts as absent (never an exception). */
    static Pairing pairing(Map<String, ?> remote, String configuredServer, boolean keyPresent) {
        Pairing p = new Pairing();
        String cert = str(remote, "cert"), pin = str(remote, "pin"), lan = str(remote, "lan");
        String wan = str(remote, "wan"), wan6 = str(remote, "wan6");
        if (cert != null && pin != null && Endpoints.clean(lan) == null) {
            String fixed = PairingState.migrateLan(lan, configuredServer, wan, wan6);
            if (fixed != null) { lan = fixed; p.completed = true; }
        }
        p.lan = Endpoints.clean(lan);
        p.state = PairingState.evaluate(cert, pin, lan, keyPresent);
        Object r = remote.get("revoked");
        p.revoked = r instanceof Boolean && (Boolean) r;
        return p;
    }

    /** The decision of the mode check. */
    static final class Plan {
        String target = "home";           // "home" (plain page of the service) or "remote" (the page through the paired connection)
        String reason = "";
        boolean revokedPage;              // show the native "revoked" page instead of loading
        boolean loads = true;             // always true: a plan that loads nothing is the bug this class exists to prevent
    }

    /**
     * paired: the pairing is usable. homeHello: the pinned hello to the home address worked. revoked: the server refused this phone.
     * homeReachable: the plain service answers (asked only when it matters). was: the mode before ("" at start).
     */
    static Plan plan(boolean hasServerKey, boolean paired, boolean homeHello, boolean revoked, boolean homeReachable) {
        Plan p = new Plan();
        if (paired) {
            p.target = homeHello ? "home" : "remote";
            p.reason = homeHello ? "home: encrypted hello OK" : "away: home unreachable";
            if (!homeHello && revoked) {
                p.target = homeReachable ? "home" : "remote";
                p.revokedPage = true;
                p.reason = "revoked by the server" + (homeReachable ? ": home page (pairing possible)" : ": home unreachable");
            }
        } else {
            p.reason = (hasServerKey ? "" : "no configured address, ") + (homeReachable ? "not paired: the local service answers" : "not paired: the local service does not answer");
        }
        return p;
    }

    /** The watchdog's question: a load was asked at `askedAt` and nothing has been shown since (`shownAt` is 0), `limitMs` later it is overdue. */
    static boolean overdue(long askedAt, long shownAt, long now, long limitMs) {
        return askedAt > 0 && shownAt < askedAt && now - askedAt >= limitMs;
    }

    /**
     * Can the home address be reached from the network the phone is on? Wi-Fi, Ethernet and a VPN can; mobile data alone cannot,
     * and asking it only costs the time of a timeout. When the transports are not known, ask (never skip a try on a guess).
     */
    static boolean lanPossible(boolean known, boolean wifi, boolean ethernet, boolean vpn) {
        return !known || wifi || ethernet || vpn;
    }

    // ---- the home decision on Wi-Fi: a longer budget, always a second try, and a periodic re-check from the remote mode

    static final int LAN_HELLO_MS = 4000;          // connect and read budget of the pinned hello (the TLS signature of a keystore key can be slow after idle)
    static final long LAN_RETRY_UNTIL_MS = 6000;   // the second try starts only when the first ended before this (the whole check stays well under the 20 s watchdog)

    /** Budget (ms) of try number `attempt` (0, 1) of the pinned hello, `elapsed` ms after the check began; 0 = do not try. */
    static int lanHelloBudget(int attempt, long elapsed) {
        if (attempt == 0) return LAN_HELLO_MS;
        return attempt == 1 && elapsed < LAN_RETRY_UNTIL_MS ? LAN_HELLO_MS : 0;
    }

    /** Delay before the next re-check of the home network while in remote mode on Wi-Fi: 30 s, then 60 s, then 120 s after consecutive failures. */
    static long lanRecheckDelayMs(int failures) {
        return failures <= 0 ? 30000 : failures == 1 ? 60000 : 120000;
    }

    /** A re-check runs only in the foreground, in remote mode, on a network that can reach home, and when no check is running. */
    static boolean lanRecheckDue(boolean foreground, String mode, boolean lanPossible, boolean checking) {
        return foreground && "remote".equals(mode) && lanPossible && !checking;
    }

    // ---- the stall watchdog: what to do when a page was asked for and nothing is on the screen yet

    static final int STALL_NONE = 0, STALL_TO_REMOTE = 1, STALL_OFFLINE = 2, STALL_PROBLEM = 3;
    static final long HOME_STALL_MS = 6000;       // the home page (plain, over the local network) has not come: go through the paired connection, which has the copy
    static final long OFFLINE_MS = 5000;          // the remote page has not come: show the copy now, switch to the server when it answers
    static final long PROBLEM_MS = 20000;         // the last resort

    /**
     * What to do now. Nothing is on the screen when shownAt < askedAt. A paired phone that has something to show (a kept copy of the
     * page: haveCopy) is never sent to the problem page: it gets the copy (offline view, with the downloads) or, from home mode, the
     * remote mode that serves it. offlineTried: the copy was already asked for (do not loop). The problem page is for the dead ends:
     * not paired, or no copy.
     */
    static int stall(long askedAt, long shownAt, long now, String mode, boolean paired, boolean haveCopy, boolean offlineTried) {
        if (askedAt <= 0 || shownAt >= askedAt) return STALL_NONE;
        long waited = now - askedAt;
        if (paired && "home".equals(mode) && waited >= HOME_STALL_MS) return STALL_TO_REMOTE;
        if (paired && haveCopy && !offlineTried && !"home".equals(mode) && waited >= OFFLINE_MS) return STALL_OFFLINE;
        if (paired && haveCopy && !offlineTried && waited >= PROBLEM_MS) return STALL_OFFLINE;       // home mode that went on this long
        if (waited >= PROBLEM_MS) return STALL_PROBLEM;
        return STALL_NONE;
    }

    /** Two reloads for "the server answered" must be at least minGapMs apart (a flapping connection must not make the page blink). */
    static boolean reloadDue(long lastAt, long now, long minGapMs) {
        return lastAt <= 0 || now - lastAt >= minGapMs;
    }

    /** At home the page comes straight from the server, so the copy that airplane mode / a lost network will show is not renewed by loading it:
     *  while paired and in home mode it is asked for in the background (a 304 when it is current), at most once every minGapMs. */
    static boolean pageCopyDue(boolean paired, String mode, long lastAt, long now, long minGapMs) {
        return paired && "home".equals(mode) && reloadDue(lastAt, now, minGapMs);
    }

    /** The decision says "remote" while the home page is on the screen and the phone has no network at all (airplane mode), and there is no copy
     *  of the page to switch to (the copy has the offline banner and the downloads): the page on the screen stays, instead of an error screen.
     *  The mode check runs again when a network comes back. */
    static boolean keepPageOffline(boolean first, String mode, String target, boolean networkUp, boolean pageShown, boolean errorShown, boolean hasCopy) {
        return !hasCopy && !first && "home".equals(mode) && "remote".equals(target) && !networkUp && pageShown && !errorShown;
    }
}
