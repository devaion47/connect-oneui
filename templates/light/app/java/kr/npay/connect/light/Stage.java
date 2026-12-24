package kr.npay.connect.light;

import android.content.Context;
import android.graphics.BlendMode;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RadialGradient;
import android.graphics.Shader;
import android.util.AttributeSet;
import android.view.View;

/** 미리 보기: 어두운 방에 놓인 단말을 앞에서 본 모습. 서비스가 알려 준 색 그대로, 화면 오른쪽의 두 곳에서 빛이 번진다. */
public final class Stage extends View {
    private static final float SIDE = 80;  // 단말은 가운데보다 이만큼 왼쪽에 선다. 오른쪽에는 두 곳의 이름이 있다(dp)
    private static final float WIDTH = 56, HEIGHT = 80;  // 단말의 가운데에서 가장자리까지. 비율과 두 곳의 자리는 진짜 단말과 같다
    private static final float RAIL = 46;  // 두 곳은 화면의 오른쪽에 위아래로 있다
    private static final float[][] SLOTS = {{-80, -2}, {10, 55}};  // 카드 긁는 곳과 IC카드 꽂는 곳의 위 끝, 아래 끝
    private static final float[] FAR = {0, .05f, .12f, .25f, .45f, .7f, 1};  // 빛이 멀어지며 옅어지는 모양
    private static final float[] LIGHT = {1, .78f, .52f, .28f, .12f, .035f, 0};

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.DITHER_FLAG);
    private final int[] colors = new int[2];  // 0xRRGGBB. 꺼지면 0

    public Stage(Context context, AttributeSet attributes) { super(context, attributes); }

    /** now는 Daemon.watch의 답이다. */
    void show(byte[] now) {
        for (int zone = 0; zone < 2; zone++) {
            int rgb = (now[3 * zone] & 255) << 16 | (now[3 * zone + 1] & 255) << 8 | now[3 * zone + 2] & 255;
            if (rgb == colors[zone]) continue;
            colors[zone] = rgb;
            invalidate();
        }
    }

    @Override protected void onDraw(Canvas canvas) {
        float dp = getResources().getDisplayMetrics().density;
        canvas.translate(getWidth() / 2f, getHeight() / 2f);
        canvas.scale(dp, dp);
        canvas.translate(-SIDE, 0);
        for (int zone = 0; zone < 2; zone++) glow(canvas, zone, 180, 1 - .3f * Color.luminance(colors[zone]));  // 아주 밝은 빛도 옆의 글자를 덮지 않는다
        body(canvas, -WIDTH, WIDTH, HEIGHT, 14, R.color.edge);
        body(canvas, 1 - WIDTH, WIDTH - 1, HEIGHT - 1, 13, R.color.device);
        body(canvas, -47, 38, 72, 8, R.color.screen);
        for (int zone = 0; zone < 2; zone++) {
            glow(canvas, zone, 100, .4f);
            slot(canvas, zone);
        }
    }

    private void body(Canvas canvas, float left, float right, float y, float corner, int color) {
        paint.setColor(getContext().getColor(color));
        canvas.drawRoundRect(left, -y, right, y, corner, corner, paint);
    }

    /** 틈에서 번지는 빛. 틈이 길면 길게 번지고, 두 빛이 만나면 섞인다. */
    private void glow(Canvas canvas, int zone, float radius, float strength) {
        if (colors[zone] == 0) return;
        float top = SLOTS[zone][0], bottom = SLOTS[zone][1];
        int[] fade = new int[LIGHT.length];
        for (int i = 0; i < fade.length; i++) fade[i] = Math.round(255 * strength * LIGHT[i]) << 24 | colors[zone];
        canvas.save();
        canvas.translate(RAIL, (top + bottom) / 2);
        canvas.scale(1, (bottom - top) / 50);
        paint.setAlpha(255);  // 앞에서 그린 것의 투명도가 빛에 곱해진다
        paint.setShader(new RadialGradient(0, 0, radius, fade, FAR, Shader.TileMode.CLAMP));
        paint.setBlendMode(BlendMode.SCREEN);
        canvas.drawCircle(0, 0, radius, paint);
        paint.setShader(null);
        paint.setBlendMode(null);
        canvas.restore();
    }

    /** 카드가 들어가는 틈. 빛나는 곳은 눈부셔서 색이 조금 하얗게 보인다. */
    private void slot(Canvas canvas, int zone) {
        paint.setColor(getContext().getColor(R.color.slot));
        canvas.drawRoundRect(RAIL - 2, SLOTS[zone][0], RAIL + 2, SLOTS[zone][1], 2, 2, paint);
        float[] hsv = new float[3];
        Color.colorToHSV(colors[zone], hsv);
        int strength = Math.round(255 * (float) Math.sqrt(hsv[2]));
        hsv[1] *= .5f;
        hsv[2] = 1;
        paint.setColor(Color.HSVToColor(strength, hsv));
        canvas.drawRoundRect(RAIL - 2, SLOTS[zone][0], RAIL + 2, SLOTS[zone][1], 2, 2, paint);
    }
}
