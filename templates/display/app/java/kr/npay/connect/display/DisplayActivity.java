package kr.npay.connect.display;

import android.app.Activity;
import android.graphics.Insets;
import android.os.Bundle;
import android.view.View;
import android.view.WindowInsets;

import kr.npay.connect.look.Page;

/** 설정 > 디스플레이 > 화면 색. 인텐트에서 아무것도 읽지 않아서, 다른 앱은 이 화면을 열 수만 있다. */
public final class DisplayActivity extends Activity implements Worker.Listener {
    private final Worker worker = new Worker(this, this::runOnUiThread);
    private Screen screen;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        setContentView(R.layout.display);
        View page = findViewById(R.id.page), back = findViewById(R.id.back);
        screen = new Screen(this, page, worker::put);
        page.setOnApplyWindowInsetsListener((view, insets) -> {
            Insets i = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            view.setPadding(i.left, i.top, i.right, i.bottom);
            return WindowInsets.CONSUMED;
        });
        back.setOnClickListener(v -> finish());
        boolean isPane = !isInMultiWindowMode() && getWindowManager().getCurrentWindowMetrics().getBounds().width()
                < getWindowManager().getMaximumWindowMetrics().getBounds().width();
        if (isPane) ((Page) page).hideBack();  // 가로 화면의 설정은 목록 옆에 이 화면을 보여 준다
    }

    @Override protected void onStart() {
        super.onStart();
        worker.start();
    }

    @Override protected void onStop() {
        worker.stop();
        screen.stop();
        super.onStop();
    }

    @Override protected void onDestroy() {
        worker.close();
        super.onDestroy();
    }

    @Override public void state(State s) { screen.show(s); }

    @Override public void problem(boolean now) { screen.problem(now); }
}
