package fr.cinema.oppo.usbmusic;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

/** Foreground service (dataSync) that holds the process while the download queue is worked through (Downloads.drain). */
public class DownloadService extends Service {

    static final int ID = 7;
    static final String CHANNEL = "downloads";
    private Thread worker;

    private Notification build() {
        NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= 26 && nm != null) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, getString(R.string.channel_downloads), NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
        }
        Intent open = new Intent(this, DownloadsActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 7, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Intent cancelI = new Intent(this, DownloadService.class).setAction("cancel");
        PendingIntent cancelPi = PendingIntent.getService(this, 8, cancelI, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        String text = Downloads.progressText(this);
        Notification.Builder b = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, CHANNEL) : new Notification.Builder(this);
        b.setSmallIcon(R.drawable.ic_notification).setContentTitle(getString(R.string.downloading)).setContentText(text.isEmpty() ? getString(R.string.downloads_waiting) : text)
                .setContentIntent(pi).setOngoing(true).addAction(new Notification.Action.Builder(null, getString(R.string.cancel), cancelPi).build());
        if (Downloads.albumTotal > 0) b.setProgress(1000, (int) Math.min(1000, Downloads.albumDone * 1000 / Downloads.albumTotal), false);
        return b.build();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && "cancel".equals(intent.getAction())) { Downloads.cancelAll(this); return START_NOT_STICKY; }
        try {
            if (Build.VERSION.SDK_INT >= 29) startForeground(ID, build(), ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC); else startForeground(ID, build());
        } catch (RuntimeException e) {
            // refused (Android 12+ from the background): this service is not worth keeping; the work goes on, unmanaged, in the process
            stopSelf();
            Downloads.startUnmanaged(getApplicationContext());
            return START_NOT_STICKY;
        }
        if (worker == null || !worker.isAlive()) {
            final Context c = getApplicationContext();
            worker = new Thread(() -> {
                Thread ticker = new Thread(() -> {
                    NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
                    while (!Thread.currentThread().isInterrupted()) {
                        try { Thread.sleep(1500); } catch (InterruptedException e) { return; }
                        try { if (nm != null) nm.notify(ID, build()); } catch (RuntimeException ignored) { /* gone */ }
                    }
                }, "downloads-notification");
                ticker.setDaemon(true);
                ticker.start();
                try { Downloads.drain(c, null); } finally { ticker.interrupt(); stopForeground(true); stopSelf(); }
            }, "downloads");
            worker.start();
        }
        return START_NOT_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }
}
