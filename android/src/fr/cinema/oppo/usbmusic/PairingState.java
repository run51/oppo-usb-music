package fr.cinema.oppo.usbmusic;

/**
 * What the app's preferences say about the pairing, in one definition used by the page (RemoteClient.state) and by the
 * mode decision (RemoteClient.paired). A record that exists but cannot be used is "incomplete": it is never shown as
 * paired, and never cleared on its own (an update must not lose a pairing). No Android classes.
 */
final class PairingState {
    static final int NONE = 0, PAIRED = 1, INCOMPLETE = 2;

    private PairingState() {}

    /** NONE: nothing stored. PAIRED: certificate, server pin, home address and the key are all there. Else INCOMPLETE. */
    static int evaluate(String cert, String pin, String lan, boolean keyPresent) {
        if (cert == null && pin == null && lan == null) return NONE;
        if (cert != null && pin != null && Endpoints.clean(lan) != null && keyPresent) return PAIRED;
        return INCOMPLETE;
    }

    private static final java.util.regex.Pattern REVOKED_ALERT = java.util.regex.Pattern.compile(
            "(?i)certificate[_ ]unknown|certificate[_ ]required|certificate[_ ]revoked|bad[_ ]certificate|unknown[_ ]ca|unknown device|revoked|unknown_certificate");

    /**
     * Did the server refuse this phone's certificate (it was revoked or never known), as opposed to being out of reach? A TLS
     * refusal of the client certificate ("certificate unknown", "bad certificate", "unknown ca"...) or an HTTP 403 says so;
     * a timeout, a refused connection, a name that does not resolve or a pin mismatch do not.
     * className/message: of the exception of the hello (either may be null); status: the HTTP status, 0 when there was none.
     */
    static boolean looksRevoked(String className, String message, int status) {
        if (status == 403) return true;
        boolean tls = className != null && (className.contains("SSL") || className.contains("Certificate"));
        return tls && message != null && REVOKED_ALERT.matcher(message).find();
    }

    static final int SCREEN_PAGE = 0, SCREEN_REVOKED_HOME = 1, SCREEN_REVOKED_AWAY = 2, SCREEN_NOT_PAIRED = 3, SCREEN_ASK_ADDRESS = 4;

    /**
     * What the app shows when the page cannot simply be loaded. Paired and revoked: at home (the plain service answers) the message with
     * a "Pair again" button that opens the home page; away, the message alone. Never paired and the home server not reachable: "Not paired
     * yet: connect to your home Wi-Fi", not "server unreachable". Otherwise (an incomplete pairing, a server that is only unreachable) the
     * page or the address dialog as before.
     */
    static int screen(int pairing, boolean revoked, boolean homeReachable) {
        if (pairing == PAIRED && revoked) return homeReachable ? SCREEN_REVOKED_HOME : SCREEN_REVOKED_AWAY;
        if (pairing == NONE && !homeReachable) return SCREEN_NOT_PAIRED;
        if (pairing == NONE) return SCREEN_PAGE;
        return pairing == INCOMPLETE && !homeReachable ? SCREEN_ASK_ADDRESS : SCREEN_PAGE;
    }

    /** Which part is missing, for the diagnostic ("" when complete). */
    static String missing(String cert, String pin, String lan, boolean keyPresent) {
        StringBuilder b = new StringBuilder();
        if (cert == null) b.append("cert ");
        if (pin == null) b.append("pin ");
        if (Endpoints.clean(lan) == null) b.append("lan ");
        if (!keyPresent) b.append("key ");
        return b.toString().trim();
    }

    /**
     * The home address of a pairing made by an older build that did not keep it: the host of the configured server
     * (serverUrl, "http://host:8098") with the port of an Internet address the pairing did keep (the router maps the
     * same port in the default setup). A valid address is returned as it is; null when nothing can be said.
     */
    static String migrateLan(String lan, String serverUrl, String wan, String wan6) {
        String ok = Endpoints.clean(lan);
        if (ok != null) return ok;
        String port = null;
        for (String e : new String[] { wan, wan6 }) {
            String c = Endpoints.clean(e);
            if (c != null) { port = c.substring(c.lastIndexOf(':') + 1); break; }
        }
        if (port == null || serverUrl == null) return null;
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("^https?://([A-Za-z0-9.\\-]+)(?::[0-9]+)?/*$").matcher(serverUrl.trim());
        if (!m.find()) return null;
        return Endpoints.clean(m.group(1) + ":" + port);
    }
}
