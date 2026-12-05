package fr.cinema.oppo.usbmusic;

import android.app.Application;

/** The crash reporter is in place before any component runs (the activity, the playback service, a boot receiver). */
public class App extends Application {
    @Override
    public void onCreate() {
        super.onCreate();
        Diag.install(this);
    }
}
