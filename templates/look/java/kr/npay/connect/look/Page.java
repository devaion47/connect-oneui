package kr.npay.connect.look;

import android.animation.ValueAnimator;
import android.content.Context;
import android.content.res.Configuration;
import android.util.AttributeSet;
import android.view.View;
import android.widget.FrameLayout;

/**
 * 삼성 설정처럼 맨 위에서 아래로 당기면 큰 제목이 나오는 화면. 처음에는 접혀 있다.
 * 첫 자식이 큰 제목, 둘째 자식이 나머지다. 그 안에서 태그가 title인 것은 큰 제목이 나올 때 흐려지고, bottom인 것은 화면 아래에 머문다.
 * 나머지는 크기를 바꾸지 않고 아래로 밀기만 한다. 큰 제목은 맨 위에서만 나오므로 밀려난 아래쪽을 보려면 먼저 접힌다.
 */
public final class Page extends FrameLayout {
    private static final int BAR = 64;  // 접힌 제목 줄의 높이(dp)

    private View big, body, small, bottom;
    private int most, open;  // 큰 제목이 차지할 수 있는 높이와 지금 높이(픽셀)
    private ValueAnimator settling;

    public Page(Context context, AttributeSet attributes) { super(context, attributes); }

    @Override protected void onFinishInflate() {
        super.onFinishInflate();
        big = getChildAt(0);
        body = getChildAt(1);
        small = body.findViewWithTag("title");
        bottom = body.findViewWithTag("bottom");
    }

    /** 창의 높이 가운데 펼친 제목 줄이 차지하는 비율. 낮은 창과 가로 화면에서는 펼치지 않는다. */
    private static float share(Configuration c) {
        int height = c.screenHeightDp;
        if (c.orientation != Configuration.ORIENTATION_PORTRAIT || height < 639) return 0;
        return height < 696 ? .48f : height < 780 ? .43f : height < 960 ? .36f : .25f;
    }

    @Override protected void onMeasure(int width, int height) {
        Configuration c = getResources().getConfiguration();
        most = Math.round(Math.max(0, c.screenHeightDp * share(c) - BAR) * getResources().getDisplayMetrics().density);
        big.getLayoutParams().height = most;
        super.onMeasure(width, height);
    }

    @Override protected void onLayout(boolean changed, int left, int top, int right, int bottom) {
        super.onLayout(changed, left, top, right, bottom);
        open(Math.min(open, most));
    }

    /** 뒤로 가는 화살표를 없애고 제목을 카드의 글과 나란히 둔다. */
    public void hideBack() {
        body.findViewWithTag("back").setVisibility(GONE);
        small.setPaddingRelative(Math.round(28 * getResources().getDisplayMetrics().density), 0, 0, 0);
    }

    /** 0은 접힘, 1은 펼침. */
    public void unfold(float part) { open(Math.round(most * part)); }

    private void open(int now) {
        open = now;
        float part = most == 0 ? 0 : (float) now / most;
        body.setTranslationY(now);
        big.setTranslationY((now - most) / 2f);
        big.setAlpha(Math.max(0, part * 2 - 1));
        if (small != null) small.setAlpha(Math.max(0, 1 - part * 2));
        if (bottom != null) bottom.setTranslationY(-now);
    }

    private void settle(int to) {
        halt();
        if (open == to) return;
        settling = ValueAnimator.ofInt(open, to).setDuration(250);
        settling.addUpdateListener(a -> open((int) a.getAnimatedValue()));
        settling.start();
    }

    private void halt() {
        if (settling != null) settling.cancel();
        settling = null;
    }

    // ---------------------------------------------------------------- 안에 있는 ScrollView가 부른다. 아래로 갈 때 dy가 양수다

    @Override public boolean onStartNestedScroll(View child, View target, int axes) {
        if ((axes & SCROLL_AXIS_VERTICAL) == 0 || most == 0) return false;
        halt();
        return true;
    }

    @Override public void onNestedPreScroll(View target, int dx, int dy, int[] consumed) {
        if (dy <= 0 || open == 0) return;
        consumed[1] = Math.min(dy, open);
        open(open - consumed[1]);
    }

    @Override public void onNestedScroll(View target, int dxUsed, int dyUsed, int dx, int dy) {
        if (dy < 0) open(Math.min(most, open - dy));
    }

    @Override public boolean onNestedPreFling(View target, float x, float y) {
        if (open == 0 || open == most && y < 0) return false;
        settle(y > 0 ? 0 : most);
        return true;
    }

    @Override public void onStopNestedScroll(View child) {
        super.onStopNestedScroll(child);
        if (settling == null) settle(open * 2 > most ? most : 0);
    }
}
