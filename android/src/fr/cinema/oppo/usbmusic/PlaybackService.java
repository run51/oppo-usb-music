package fr.cinema.oppo.usbmusic;

import android.app.Notification;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/**
 * Foreground service (type mediaPlayback) that keeps the process alive while the phone plays from the server and shows the
 * notification; the playing itself is LocalPlayer's. The notification's buttons come back here as commands.
 */
public class PlaybackService extends Service {
    static final String ACTION = "fr.cinema.oppo.usbmusic.LOCAL";

    static void start(Context c) {
        Intent i = new Intent(c, PlaybackService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i); else c.startService(i);
        } catch (RuntimeException e) {
            // not allowed to start from the background (Android 12+): playback goes on in the app's process while it lives
        }
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        try {
            LocalPlayer p = LocalPlayer.get(this);
            p.attach(this);
            if (intent != null && ACTION.equals(intent.getAction())) {
                String cmd = intent.getStringExtra("cmd");
                if (cmd != null) p.command(cmd);
            }
        } catch (Throwable e) {
            Diag.error("service start", e);
            try { foreground(2, LocalPlayer.get(this).minimalNotification()); } catch (Throwable ignored) { /* nothing to show */ }
            try { stopSelf(); } catch (Throwable ignored) { /* gone */ }
        }
        return START_NOT_STICKY;
    }

    void foreground(int id, Notification n) {
        try {
            if (Build.VERSION.SDK_INT >= 29) startForeground(id, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
            else startForeground(id, n);
        } catch (RuntimeException e) {
            // refused (a background start): the session still plays
        }
    }

    @Override
    public void onDestroy() {
        LocalPlayer.get(this).detach(this);
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }
}
