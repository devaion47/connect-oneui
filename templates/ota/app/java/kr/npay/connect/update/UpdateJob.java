package kr.npay.connect.update;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.net.Network;
import android.os.Handler;
import android.os.Looper;

import java.net.URL;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;

/** 하루에 한 번 새 버전을 찾고, 받고, root 쪽의 일이 끝났는지 본다. 요금이 드는 네트워크는 쓰지 않는다. */
public final class UpdateJob extends JobService {
    private static final int DAILY = 1, DOWNLOAD = 2, FOLLOW = 3;
    private static final long MINUTE = 60_000, DAY = 24 * 60 * MINUTE;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Map<Integer, AtomicBoolean> running = new ConcurrentHashMap<>();  // 작업마다 멈추라는 신호가 따로 있다

    /**
     * 한 번만 예약하고 다시 켜져도 남긴다. 다시 예약하면 24시간을 처음부터 세서, 밤마다 전원을 끄는 단말은 확인하지 못한다.
     * 이 단말은 배터리가 없는데도 늘 가득 찬 배터리로 보여서 충전이나 유휴 조건은 걸지 않는다.
     */
    static void daily(Context c) {
        if (jobs(c).getPendingJob(DAILY) == null) jobs(c).schedule(job(c, DAILY).setPeriodic(DAY, DAY / 4)
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_UNMETERED).setPersisted(true)
                .setBackoffCriteria(15 * MINUTE, JobInfo.BACKOFF_POLICY_EXPONENTIAL).build());
    }

    /** 단추로 시작한 다운로드는 보통 작업의 제한 시간(10분)보다 오래 할 수 있다. */
    static void download(Context c, long bytes) {
        jobs(c).schedule(job(c, DOWNLOAD).setUserInitiated(true).setRequiredNetworkType(JobInfo.NETWORK_TYPE_UNMETERED)
                .setEstimatedNetworkBytes(bytes, 0).build());
    }

    static void cancelDownload(Context c) { jobs(c).cancel(DOWNLOAD); }

    /** 설치를 부탁한 뒤와 켜진 뒤에, root 쪽의 일이 끝날 때까지 본다. 그쪽에서는 앱을 부를 수 없다. */
    static void follow(Context c) {
        jobs(c).schedule(job(c, FOLLOW).setBackoffCriteria(MINUTE / 2, JobInfo.BACKOFF_POLICY_LINEAR).build());
    }

    private static JobScheduler jobs(Context c) { return c.getSystemService(JobScheduler.class); }

    private static JobInfo.Builder job(Context c, int id) { return new JobInfo.Builder(id, new ComponentName(c, UpdateJob.class)); }

    @Override public boolean onStartJob(JobParameters p) {
        Updater u = Updater.of(this);
        int id = p.getJobId();
        AtomicBoolean stop = new AtomicBoolean();
        running.put(id, stop);
        if (id == DOWNLOAD) progress(p, u, stop);
        new Thread(() -> {
            Network network = p.getNetwork();
            Fetch.Opener net = network == null ? URL::openConnection : network::openConnection;
            boolean again = id == FOLLOW ? Updater.watch(() -> tell(u), stop::get) : work(u, net, id == DOWNLOAD, stop);
            running.remove(id, stop);
            if (!stop.getAndSet(true)) jobFinished(p, again);
        }, "update").start();
        return true;
    }

    /** 다시 해 볼 만하면 true다. 거절한 업데이트는 서버의 목록이 바뀔 때까지 거절이다. */
    private boolean work(Updater u, Fetch.Opener net, boolean asked, AtomicBoolean stop) {
        if (!u.check(net)) return u.mayRetry();
        if (!u.isNewer()) return false;
        if (asked || u.wantsDownload()) {
            if (!u.download(net, stop::get)) return !u.isPaused() && u.mayRetry();
            Notices.news(this, R.string.ready, getString(R.string.notify_ready));
        } else if (!u.isReturned() && !u.isPaused()) {
            Notices.news(this, R.string.available, getString(R.string.notify_available));
        }
        return false;
    }

    /** root 쪽의 일이 아직이면 true다. 끝났으면 어떻게 됐는지 한 번 알리고, 쓸모없어진 파일을 지운다. */
    private boolean tell(Updater u) {
        boolean isAsked = !u.saved.getString("step", "").isEmpty();
        if (u.goOn()) return true;
        State s = u.state();
        String now = Root.state()[0];
        boolean isDone = s.last.length == 4 && !s.last[3].equals(u.saved.getString("told", ""));
        if (now.equals("installing") || now.equals("finishing") || now.isEmpty()) return true;
        if (now.equals("restart")) Notices.news(this, R.string.restart, getString(R.string.restart_detail));
        else if (now.equals("failed")) Notices.news(this, s.onImage ? R.string.unfinished : R.string.install_failed, Screen.problem(this, s));
        else if (isDone && s.last[0].equals("ok")) Notices.news(this, R.string.done, getString(R.string.done_detail, Screen.version(this, s.version)));
        else if (isDone) Notices.news(this, R.string.returned, getString(R.string.returned_detail, Screen.version(this, s.version)));
        else if (isAsked && !s.problem.isEmpty()) Notices.news(this, R.string.install_failed, Screen.problem(this, s));
        if (isDone && now.equals("idle")) u.saved.edit().putString("told", s.last[3]).apply();
        u.tidy();
        return false;
    }

    /** 사용자가 시작한 작업은 알림을 보여야 한다. 끝날 때까지 2초마다 고친다. */
    private void progress(JobParameters p, Updater u, AtomicBoolean stop) {
        if (stop.get()) return;
        setNotification(p, Notices.PROGRESS, Notices.progress(this, u), JOB_END_NOTIFICATION_POLICY_REMOVE);
        main.postDelayed(() -> progress(p, u, stop), 2000);
    }

    @Override public boolean onStopJob(JobParameters p) {
        AtomicBoolean stop = running.remove(p.getJobId());
        if (stop != null) stop.set(true);
        if (p.getStopReason() == JobParameters.STOP_REASON_USER) Updater.of(this).pause();
        return !Updater.of(this).isPaused();
    }
}
