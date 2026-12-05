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
