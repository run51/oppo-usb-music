package fr.cinema.oppo.usbmusic;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import javax.net.ssl.HttpsURLConnection;

/**
 * Smart downloads: once a day, on an unmetered network (by default also charging and idle), asks the server what the phone
 * should keep (GET /r/v1/smart: favourites, recently played, discoveries and the members of the smart lists kept downloaded, sized at the download quality for the budget left after the
 * manual downloads), evicts the smart albums that left the list (oldest first, never one played this week, never a manual download)
 * and downloads what is missing. The rules are OfflinePolicy's.
 */
public class SmartDownloadJob extends JobService {
    private static final int JOB = 43, JOB_RESUME = 44;
    private volatile boolean stopped;

    static void schedule(Context c) {
        JobScheduler js = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (js == null) return;
        JobInfo.Builder b = new JobInfo.Builder(JOB, new ComponentName(c, SmartDownloadJob.class))
                .setPeriodic(24L * 60 * 60 * 1000)
                .setRequiredNetworkType(Downloads.wifiOnly(c) ? JobInfo.NETWORK_TYPE_UNMETERED : JobInfo.NETWORK_TYPE_ANY)
                .setRequiresCharging(Downloads.smartCharging(c))
                .setPersisted(true);
        if (Downloads.smartIdle(c)) b.setRequiresDeviceIdle(true);
        js.schedule(b.build());                         // replaces the one waiting: new constraints apply
    }

    /** A one-shot job that takes the queue up again when the network allows: on Wi-Fi (unmetered) or on any network. */
    static void scheduleResume(Context c, boolean unmetered) {
        JobScheduler js = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (js == null) return;
        try {
            JobInfo have = js.getPendingJob(JOB_RESUME);
            int type = unmetered ? JobInfo.NETWORK_TYPE_UNMETERED : JobInfo.NETWORK_TYPE_ANY;
            if (have != null && have.getNetworkType() == type) return;              // already waiting for it (or running: it reschedules itself)
            js.schedule(new JobInfo.Builder(JOB_RESUME, new ComponentName(c, SmartDownloadJob.class)).setRequiredNetworkType(type).build());
        } catch (RuntimeException e) {
            Diag.error("download resume job", e);
        }
    }

    static void cancel(Context c) {
        JobScheduler js = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (js != null) js.cancel(JOB);
    }

    @Override
    public boolean onStartJob(final JobParameters params) {
        stopped = false;
        final boolean resume = params.getJobId() == JOB_RESUME;
        new Thread(() -> {
            boolean again = false;
            try {
                if (!resume) run(getApplicationContext(), () -> stopped);               // only queues: the drain below does the work, in this job's time
                Downloads.drain(getApplicationContext(), () -> stopped);
                again = resume && !stopped && Downloads.waitingForNetwork(getApplicationContext());
            } catch (Throwable t) {
                Diag.error("smart job", t);
            }
            jobFinished(params, again);
        }, "smart-downloads").start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        stopped = true;
        return true;                                     // run again later: the queue is kept
    }

    /** The "Run smart downloads now" button: everything but the job's constraints (Wi-Fi only still applies). Blocking. */
    static String runNow(Context c) {
        try {
            String r = run(c, null);
            Downloads.start(c);
            return r;
        } catch (Throwable t) {
            Diag.error("smart now", t);
            return "error";
        }
    }

    /** One planning pass: evicts, queues. Returns a short outcome ("ok:<albums to fetch>:<evicted>", "off", "not_paired", "network"). */
    static String run(Context c, Downloads.Stop stop) throws IOException {
        if (!Downloads.smartActive(c)) return "off";
        String sources = Downloads.smartOn(c) ? Downloads.smartSources(c) : "";            // lists kept alone: their members only
        String kept = String.join(",", Downloads.keptLists(c));
        if (sources.isEmpty() && kept.isEmpty()) return "no_sources";
        if (!RemoteClient.paired(c)) return "not_paired";
        long limit = Downloads.limit(c);
        List<OfflineStore.Entry> held = OfflineStore.all(c);
        List<OfflinePolicy.Track> tracks = new ArrayList<OfflinePolicy.Track>(held);
        long budget = OfflinePolicy.smartBudget(limit, OfflinePolicy.totalOf(tracks, false), Downloads.smartLimit(c));
        StringBuilder skip = new StringBuilder();
        java.util.HashSet<String> manual = new java.util.HashSet<>();
        for (OfflinePolicy.Track t : tracks) if (!t.smart() && manual.add(t.album) && manual.size() <= 200) skip.append(skip.length() > 0 ? "," : "").append(t.album);
        String path = RemotePaths.smartPath(budget, Downloads.quality(c), sources, kept, skip.toString());
        HttpsURLConnection h = RemoteClient.request(c, "GET", path, null, null, 8000, 60000);
        int code = h.getResponseCode();
        byte[] body = RemoteClient.body(h, 8 << 20);
        if (code != 200) return "http_" + code;
        List<OfflinePolicy.Wanted> wanted = new ArrayList<>();
        try {
            JSONArray a = new JSONObject(new String(body, "UTF-8")).getJSONArray("albums");
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                if (RemotePaths.validId(o.optString("album"))) wanted.add(new OfflinePolicy.Wanted(o.getString("album"), o.optLong("bytes")));
            }
        } catch (org.json.JSONException e) {
            return "bad_answer";
        }
        if (stop != null && stop.stopped()) return "stopped";
        OfflinePolicy.Plan plan = OfflinePolicy.plan(wanted, tracks, OfflineStore.lastPlayed(c), System.currentTimeMillis(), budget, Downloads.freeBytes(c), 500L << 20);
        OfflineStore.remove(c, plan.evict, true);
        for (String id : plan.download) Downloads.enqueue(c, id, null, OfflinePolicy.SMART, false);       // queued only: the caller starts the worker
        return "ok:" + plan.download.size() + ":" + plan.evict.size();
    }
}
