package kr.npay.connect.light;

import android.app.Activity;
import android.graphics.Insets;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;

/** 설정 > LED 조명의 화면. 인텐트에서 아무것도 읽지 않아서, 다른 앱은 이 화면을 열 수만 있다. */
public final class LightActivity extends Activity implements Worker.Listener {
    private final Worker worker = new Worker(this, this::runOnUiThread);
    private Screen screen;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        setContentView(R.layout.light);
        View page = findViewById(R.id.page), choices = findViewById(R.id.choices), back = findViewById(R.id.back);
        screen = new Screen(page, worker::put);
        page.setOnApplyWindowInsetsListener((view, insets) -> {
            Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(i.left, i.top, i.right, 0);
            choices.setPadding(0, 0, 0, i.bottom);
            return WindowInsets.CONSUMED;
        });
        back.setOnClickListener(v -> finish());
        boolean isPane = !isInMultiWindowMode() && getWindowManager().getCurrentWindowMetrics().getBounds().width()
                < getWindowManager().getMaximumWindowMetrics().getBounds().width();
        back.setVisibility(isPane ? View.GONE : View.VISIBLE);  // 가로 화면의 설정은 목록 옆에 이 화면을 보여 준다
    }

    @Override protected void onStart() {
        super.onStart();
        worker.start();
    }

    /** 빠른 설정을 열어 타일로 켜고 껐을 수 있다. */
    @Override public void onWindowFocusChanged(boolean focused) { if (focused) worker.refresh(); }

    @Override protected void onStop() {
        worker.stop();
        super.onStop();
    }

    @Override protected void onDestroy() {
        worker.close();
        super.onDestroy();
    }

    // ---------------------------------------------------------------- 일꾼이 알리는 것

    @Override public void settings(Settings s) { screen.show(s); }

    @Override public void light(byte[] now) { screen.light(now); }

    @Override public void problem(boolean answered) { screen.problem(answered ? R.string.failed : R.string.no_answer); }
}
