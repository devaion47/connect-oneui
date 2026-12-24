package kr.npay.connect.update;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.storage.StorageManager;
import android.view.View;
import android.view.WindowInsets;
import android.widget.Switch;

import kr.npay.connect.look.Page;

import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** 설정 > 소프트웨어 업데이트의 화면. 인텐트에서 아무것도 읽지 않아서, 다른 앱은 이 화면을 열 수만 있다. */
public final class UpdateActivity extends Activity implements Screen.Actions {
    static volatile boolean visible;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Runnable tick = new Runnable() {
        @Override public void run() {
            State state = updater.state();
            state.patch = Build.VERSION.SECURITY_PATCH;
            screen.show(state);
            main.postDelayed(this, 1000);
        }
    };
    private Updater updater;
    private Screen screen;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        updater = Updater.of(this);
        getWindow().setHideOverlayWindows(true);  // 다른 앱이 설치 단추를 가릴 수 없게 한다
        setContentView(R.layout.update);
        View page = findViewById(R.id.page), back = findViewById(R.id.back);
        screen = new Screen(page, this);
        page.setOnApplyWindowInsetsListener((view, insets) -> {
            Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(i.left, i.top, i.right, i.bottom);
            return WindowInsets.CONSUMED;
        });
        back.setOnClickListener(v -> finish());
        boolean isPane = !isInMultiWindowMode() && getWindowManager().getCurrentWindowMetrics().getBounds().width()
                < getWindowManager().getMaximumWindowMetrics().getBounds().width();
        if (isPane) ((Page) page).hideBack();  // 가로 화면의 설정은 목록 옆에 이 화면을 보여 준다
        Switch auto = findViewById(R.id.auto);
        auto.setChecked(updater.saved.getBoolean("auto", true));
        auto.setOnCheckedChangeListener((v, on) -> updater.saved.edit().putBoolean("auto", on).apply());
        UpdateJob.daily(this);
    }

    @Override protected void onStart() {
        super.onStart();
        visible = true;
        Notices.clear(this);
        tick.run();
    }

    @Override protected void onStop() {
        visible = false;
        main.removeCallbacks(tick);
        super.onStop();
    }

    @Override protected void onDestroy() {
        worker.shutdown();
        super.onDestroy();
    }

    // ---------------------------------------------------------------- 단추

    @Override public void check() { worker.execute(() -> updater.check(URL::openConnection)); }

    @Override public void download() {
        askToNotify();
        updater.want();
        UpdateJob.download(this, updater.size());
    }

    @Override public void pause() {
        updater.pause();
        UpdateJob.cancelDownload(this);
    }

    @Override public void install() {
        confirm(R.string.ask_install_title, Root.isOnImage() ? R.string.ask_install_twice : R.string.ask_install, R.string.install, () -> {
            runOnUiThread(this::askToNotify);  // 스스로 받아 둔 업데이트는 여기서 처음 묻는다
            updater.install();
            UpdateJob.follow(this);
        });
    }

    @Override public void restart() {
        confirm(R.string.ask_restart_title, Root.isOnImage() ? R.string.ask_restart : R.string.ask_restart_new, R.string.restart_now, updater::restart);
    }

    @Override public void freeSpace() { startActivity(new Intent(StorageManager.ACTION_MANAGE_STORAGE)); }

    /** 다 받았을 때와 설치가 끝났을 때 알린다. 데이터를 두고 올라온 단말에는 이미지의 기본 권한이 주어지지 않는다. */
    private void askToNotify() {
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, 1);
    }

    private void confirm(int title, int message, int yes, Runnable action) {
        new AlertDialog.Builder(this).setTitle(title).setMessage(message).setNegativeButton(R.string.later, null)
                .setPositiveButton(yes, (dialog, which) -> worker.execute(action)).show();
    }
}
