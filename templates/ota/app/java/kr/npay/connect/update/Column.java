package kr.npay.connect.update;

import android.content.Context;
import android.util.AttributeSet;
import android.widget.LinearLayout;

/** 넓은 화면에서도 읽기 좋은 너비를 넘지 않는 세로줄. */
public final class Column extends LinearLayout {
    public Column(Context context, AttributeSet attributes) { super(context, attributes); }

    @Override protected void onMeasure(int width, int height) {
        int most = getResources().getDimensionPixelSize(R.dimen.column);
        if (MeasureSpec.getSize(width) > most) width = MeasureSpec.makeMeasureSpec(most, MeasureSpec.EXACTLY);
        super.onMeasure(width, height);
    }
}
