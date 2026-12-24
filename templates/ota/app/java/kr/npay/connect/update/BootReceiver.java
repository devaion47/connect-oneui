package kr.npay.connect.update;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 켜진 뒤 하루 한 번의 확인이 예약돼 있게 하고, 업데이트가 어떻게 끝났는지 지켜본다. */
public final class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        if (!Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) return;
        Updater.of(context).booted();
        UpdateJob.daily(context);
        UpdateJob.follow(context);
    }
}
