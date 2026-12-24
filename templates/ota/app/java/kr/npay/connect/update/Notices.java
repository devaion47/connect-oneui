package kr.npay.connect.update;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;

/** 알림. 누르면 화면만 열린다. 알림에서 바로 설치하거나 다시 시작하지 않는다. */
final class Notices {
    static final int PROGRESS = 2;
    private static final int NEWS = 1;

    static void news(Context c, int title, String text) {
        if (UpdateActivity.visible) return;  // 화면에 같은 내용이 있다
        manager(c).notify(NEWS, builder(c, "updates", R.string.channel_updates, NotificationManager.IMPORTANCE_DEFAULT)
                .setContentTitle(c.getString(title)).setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text))
                .setAutoCancel(true).build());
    }

    static void clear(Context c) { manager(c).cancel(NEWS); }

    static Notification progress(Context c, Updater u) {
        long total = u.total();
        return builder(c, "progress", R.string.channel_progress, NotificationManager.IMPORTANCE_LOW).setContentTitle(c.getString(R.string.downloading))
                .setOngoing(true).setOnlyAlertOnce(true).setProgress(100, total == 0 ? 0 : (int) (u.have() * 100 / total), total == 0).build();
    }

    private static Notification.Builder builder(Context c, String channel, int name, int importance) {
        manager(c).createNotificationChannel(new NotificationChannel(channel, c.getString(name), importance));
        PendingIntent open = PendingIntent.getActivity(c, 0, new Intent(c, UpdateActivity.class), PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(c, channel).setSmallIcon(R.drawable.ic_update).setColor(c.getColor(R.color.accent)).setContentIntent(open);
    }

    private static NotificationManager manager(Context c) { return c.getSystemService(NotificationManager.class); }
}
