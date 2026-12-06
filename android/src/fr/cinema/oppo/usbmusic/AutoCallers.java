package fr.cinema.oppo.usbmusic;

import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;

/**
 * Who may browse the library through the car's media service: Android Auto, the system UI, the voice assistant, the app itself and
 * the system. The package a caller claims must be one of the packages of its uid (the platform tells us the uid, not the name).
 * No Android classes: checked by android/test/LogicTest.java.
 */
final class AutoCallers {
    private AutoCallers() {}

    static final Set<String> ALLOWED = new HashSet<>(Arrays.asList(
            "com.google.android.projection.gearhead",      // Android Auto (phone app; the Desktop Head Unit goes through it too)
            "com.android.systemui",                        // the system's media controls
            "com.google.android.googlequicksearchbox",     // the Google Assistant
            "com.google.android.carassistant",             // the Assistant's driving mode
            "com.google.android.mediasimulator"));         // the "Media Controller Test" app of the Auto tools

    /** True when the caller may get the root. uid 1000 is the system, ownUid the app's own. */
    static boolean allowed(String pkg, int uid, String[] uidPackages, String ownPackage, int ownUid, int systemUid) {
        if (uid == systemUid || uid == 0) return true;
        if (pkg == null) return false;
        // a claimed name must belong to the uid (the platform checks this too; the list can be empty when package visibility hides it)
        if (uidPackages != null && uidPackages.length > 0 && !Arrays.asList(uidPackages).contains(pkg)) return false;
        if (uid == ownUid && pkg.equals(ownPackage)) return true;
        return ALLOWED.contains(pkg);
    }
}
