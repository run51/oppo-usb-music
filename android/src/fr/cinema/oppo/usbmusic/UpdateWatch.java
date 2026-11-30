package fr.cinema.oppo.usbmusic;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * In the background, every 3 hours: asks OPPO USB Music (GET /api/updates) and tells, once each, of a new version
 * of the app and the USB player, of a new Android app, and of the OPPO's player patch failing to update itself.
 * Touching the notification opens Settings › Updates. Nothing is sent anywhere else: only this phone's own server.
 */
public class UpdateWatch extends JobService {

    private static final int JOB = 42;
    private static final String CHANNEL = "updates";
    private static final long EVERY = 3 * 60 * 60 * 1000L;
    private static final String SEEN_APP = "notified_app", SEEN_APK = "notified_apk", SEEN_PATCH = "notified_patch";

    /** Schedules the check (again: it keeps its place), survives a restart of the phone. */
    static void schedule(Context context) {
        JobScheduler js = (JobScheduler) context.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (js == null || js.getPendingJob(JOB) != null) return;
        JobInfo job = new JobInfo.Builder(JOB, new ComponentName(context, UpdateWatch.class))
                .setPeriodic(EVERY)
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .build();
        js.schedule(job);
    }

    @Override
    public boolean onStartJob(final JobParameters params) {
        new Thread(() -> {
            try {
                check(getApplicationContext());
            } catch (Exception e) {
                // the server not reachable (another network, switched off): next time
            }
            jobFinished(params, false);
        }).start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        return true;
    }

    static void check(Context context) throws Exception {
        SharedPreferences p = context.getSharedPreferences(MainActivity.PREFS, Context.MODE_PRIVATE);
        String server = p.getString(MainActivity.KEY_SERVER, null);
        if (server == null || server.equals("http://")) return;
        JSONObject u = new JSONObject(get(server.replaceAll("/+$", "") + "/api/updates"));

        String latest = u.optString("latest", "");
        if (u.optBoolean("available") && !latest.isEmpty() && !latest.equals(p.getString(SEEN_APP, ""))) {
            notify(context, 1, context.getString(R.string.update_title, latest), context.getString(R.string.update_text));
            p.edit().putString(SEEN_APP, latest).apply();
        }

        String apk = u.optString("apk_version", "");
        String mine = version(context);
        if (!apk.isEmpty() && newer(apk, mine) && !apk.equals(p.getString(SEEN_APK, ""))) {
            notify(context, 2, context.getString(R.string.apk_title, apk), context.getString(R.string.apk_text));
            p.edit().putString(SEEN_APK, apk).apply();
        }

        JSONObject op = u.optJSONObject("oppo_patch");
        if (op != null && "failed".equals(op.optString("event"))) {
            String at = op.optString("at", "");
            if (!at.isEmpty() && !at.equals(p.getString(SEEN_PATCH, ""))) {
                notify(context, 3, context.getString(R.string.patch_title), context.getString(R.string.patch_text));
                p.edit().putString(SEEN_PATCH, at).apply();
            }
        }
    }

    private static String get(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(8000);
        c.setReadTimeout(15000);
        try (InputStream in = c.getInputStream()) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
            return out.toString("UTF-8");
        } finally {
            c.disconnect();
        }
    }

    static String version(Context context) {
        try {
            return context.getPackageManager().getPackageInfo(context.getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "0";
        }
    }

    /** "1.0.2-beta" newer than "1.0.1-beta"? A pre-release comes before its release (as the server compares). */
    static boolean newer(String a, String b) {
        long[] x = key(a), y = key(b);
        if (x == null || y == null) return false;
        for (int i = 0; i < 4; i++) if (x[i] != y[i]) return x[i] > y[i];
        return false;
    }

    private static long[] key(String v) {
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("^v?(\\d+)\\.(\\d+)(?:\\.(\\d+))?(?:-([0-9A-Za-z.]+))?$").matcher(v == null ? "" : v.trim());
        if (!m.matches()) return null;
        return new long[] { Long.parseLong(m.group(1)), Long.parseLong(m.group(2)), m.group(3) == null ? 0 : Long.parseLong(m.group(3)),
                m.group(4) == null ? 1 : 0 };
    }

    private static void notify(Context context, int id, String title, String text) {
        NotificationManager nm = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        Notification.Builder nb;
        if (Build.VERSION.SDK_INT >= 26) {
            if (nm.getNotificationChannel(CHANNEL) == null)
                nm.createNotificationChannel(new NotificationChannel(CHANNEL, context.getString(R.string.channel_updates), NotificationManager.IMPORTANCE_DEFAULT));
            nb = new Notification.Builder(context, CHANNEL);
        } else {
            nb = new Notification.Builder(context);
        }
        Intent open = new Intent(context, MainActivity.class)
                .putExtra(MainActivity.EXTRA_PATH, "#/settings")
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(context, id, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        nb.setSmallIcon(R.drawable.ic_notification)
          .setContentTitle(title)
          .setContentText(text)
          .setStyle(new Notification.BigTextStyle().bigText(text))
          .setContentIntent(pi)
          .setAutoCancel(true);
        nm.notify(CHANNEL, id, nb.build());
    }
}
