package kr.npay.connect.light;

import android.app.TimePickerDialog;
import android.content.Context;
import android.content.res.ColorStateList;
import android.content.res.TypedArray;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.LayerDrawable;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.format.DateFormat;
import android.text.style.TextAppearanceSpan;
import android.util.TypedValue;
import android.view.View;
import android.view.ViewGroup;
import android.widget.GridLayout;
import android.widget.RadioButton;
import android.widget.SeekBar;
import android.widget.Switch;
import android.widget.TextView;

import java.text.NumberFormat;
import java.util.Calendar;
import java.util.function.IntConsumer;

/** 설정 한 벌로 화면을 채우고, 고른 것을 그 설정에 적어 내보낸다. 소켓과 스레드를 몰라서 PC에서도 그대로 그려 볼 수 있다. */
final class Screen {
    interface Out {
        /** done이 아니면 막대를 끄는 동안이다. */
        void put(Settings s, boolean done);
    }

    private static final int[] PLACES = {7, 3, 1, 2};  // R.array.places의 순서로 적은 zones의 값. 앞의 둘은 두 곳을 다 켠다
    private static final int[] TIMES = {R.id.always, R.id.screen_on, R.id.screen_off};  // when의 값 순서

    private final View root;
    private final Context context;
    private final Out out;
    private final Stage stage;
    private final Switch on, quiet;
    private final View problem, choices;
    private final GridLayout places, zones, palette, effects;
    private final SeekBar hue, depth, level, speed;
    private final int[] swatches;
    private final String[] names;

    private Settings s;
    private boolean broken = true;  // 서비스와 이야기가 되지 않는다
    private boolean dragging;
    private int taken;  // 다른 앱이 쓰고 있는 곳의 비트
    private int zone;  // 색을 고르고 있는 곳
    private final float[] hsv = {0, 0, 1};  // 고르고 있는 색. 흰색에는 색상이 없어서 막대의 자리를 따로 기억한다

    Screen(View root, Out out) {
        this.root = root;
        this.out = out;
        context = root.getContext();
        stage = root.findViewById(R.id.stage);
        on = root.findViewById(R.id.on);
        quiet = root.findViewById(R.id.quiet);
        problem = root.findViewById(R.id.problem);
        choices = root.findViewById(R.id.choices);
        places = root.findViewById(R.id.places);
        zones = root.findViewById(R.id.zones);
        palette = root.findViewById(R.id.swatches);
        effects = root.findViewById(R.id.effects);
        swatches = context.getResources().getIntArray(R.array.swatches);
        names = strings(R.array.swatch_names);

        on.setOnCheckedChangeListener((v, value) -> { if (value != s.on) change(() -> s.on = value, true); });
        quiet.setOnCheckedChangeListener((v, value) -> { if (value != s.quiet) change(() -> s.quiet = value, true); });
        tiles(places, R.array.place_pictures, i -> s.place(PLACES[i], zone));
        tiles(effects, R.array.effect_pictures, i -> s.effect = i);
        for (int i = 0; i < 2; i++) {
            int slot = i;
            option(zones, R.style.Tile_Slot, () -> zone = slot);
        }
        for (int i = 0; i < swatches.length; i++) {
            int rgb = swatches[i] & 0xFFFFFF;
            RadioButton swatch = option(palette, R.style.Swatch, () -> s.paint(zone, rgb));
            GridLayout.LayoutParams cell = (GridLayout.LayoutParams) swatch.getLayoutParams();
            cell.width = cell.height = size(R.dimen.swatch);
            cell.columnSpec = GridLayout.spec(GridLayout.UNDEFINED, GridLayout.CENTER, 1f);
            swatch.setContentDescription(names[i]);
            swatch.setBackgroundTintList(ColorStateList.valueOf(swatches[i]));
            swatch.setButtonTintList(ColorStateList.valueOf(Color.luminance(swatches[i]) > .3f ? Color.BLACK : Color.WHITE));
        }
        for (int i = 0; i < TIMES.length; i++) {
            int when = i;
            root.findViewById(TIMES[i]).setOnClickListener(v -> change(() -> s.when = when, true));
        }
        hue = bar(R.id.hue, value -> {
            hsv[0] = value;
            if (hsv[1] == 0) hsv[1] = 1;  // 흰색에서 색상을 고르면 그 색이 보여야 한다
            mix();
        });
        depth = bar(R.id.depth, value -> {
            hsv[1] = value / 100f;
            mix();
        });
        level = bar(R.id.level, value -> s.level = value);
        speed = bar(R.id.speed, value -> s.speed = value);
        track(hue, Color.RED, Color.YELLOW, Color.GREEN, Color.CYAN, Color.BLUE, Color.MAGENTA, Color.RED);
        root.findViewById(R.id.from).setOnClickListener(v -> pick(true));
        root.findViewById(R.id.until).setOnClickListener(v -> pick(false));
    }

    /** 서비스에서 받은 설정. */
    void show(Settings s) {
        this.s = s;
        broken = false;
        problem.setVisibility(View.GONE);
        on.setVisibility(View.VISIBLE);
        choices.setVisibility(View.VISIBLE);
        fill();
    }

    /** 지금 나가는 색. Daemon.watch의 답이다. */
    void light(byte[] now) {
        stage.show(now);
        if (taken == now[6]) return;
        taken = now[6];
        fill();
    }

    /** 조명이 되지 않는 까닭을 알린다. 다시 show가 불릴 때까지 아무것도 고를 수 없다. */
    void problem(int reason) {
        broken = true;
        dragging = false;  // 막대가 잠기면 손을 떼는 것을 알려 주지 않는다
        taken = 0;
        stage.show(new byte[Settings.SIZE]);
        text(R.id.problem_name, string(reason));
        problem.setVisibility(View.VISIBLE);
        on.setVisibility(View.GONE);
        if (s != null) fill();
    }

    // ---------------------------------------------------------------- 채우기

    private void fill() {
        if (!s.isBoth()) zone = (s.zones & 3) - 1;
        if ((Color.HSVToColor(hsv) & 0xFFFFFF) != s.color[zone]) {
            float old = hsv[0];
            Color.colorToHSV(s.color[zone], hsv);
            if (hsv[1] == 0) hsv[0] = old;
        }
        boolean usable = s.on && !broken;
        enable(choices, usable);
        enable(root.findViewById(R.id.palette), usable && s.usesColor());
        enable(speed, usable && s.usesSpeed());
        enable(root.findViewById(R.id.times), usable && s.quiet);

        on.setChecked(s.on);
        on.setText(s.on ? R.string.on : R.string.off);
        text(R.id.swipe, label(string(R.string.swipe), state(0), R.style.RoomDetail));
        text(R.id.chip, label(string(R.string.chip), state(1), R.style.RoomDetail));

        String[] place = strings(R.array.places);
        int here = !s.isBoth() ? 1 + (s.zones & 3) : s.isSame() ? 0 : 1;
        boolean needsBoth = Settings.needsBoth(s.effect);
        for (int i = 0; i < PLACES.length; i++) {
            RadioButton tile = (RadioButton) places.getChildAt(i);
            text(tile, place[i]);
            tile.setChecked(i == here);
            enable(tile, usable && (i < 2 || !needsBoth));
        }
        text(R.id.place_note, needsBoth ? string(R.string.uses_both) : "");

        text(R.id.color_note, s.usesColor() ? name(s.color[zone]) : string(R.string.own_colors));
        zones.setVisibility(s.isBoth() && !s.isSame() ? View.VISIBLE : View.GONE);
        for (int i = 0; i < 2; i++) {
            RadioButton tile = (RadioButton) zones.getChildAt(i);
            text(tile, label(string(i == 0 ? R.string.swipe : R.string.chip), name(s.color[i]), R.style.TileDetail));
            tile.setCompoundDrawableTintList(ColorStateList.valueOf(s.color[i] | Color.BLACK));
            tile.setChecked(i == zone);
        }
        for (int i = 0; i < swatches.length; i++)
            ((RadioButton) palette.getChildAt(i)).setChecked((swatches[i] & 0xFFFFFF) == s.color[zone]);
        int pure = Color.HSVToColor(new float[] {hsv[0], 1, 1});
        track(depth, Color.WHITE, pure);
        move(hue, Math.round(hsv[0]), name(pure & 0xFFFFFF));
        move(depth, Math.round(hsv[1] * 100), percent(Math.round(hsv[1] * 100)));
        thumb(hue, pure);
        thumb(depth, s.color[zone] | Color.BLACK);

        move(level, s.level, percent(s.level));
        text(R.id.level_value, percent(s.level));

        String[] effect = strings(R.array.effects), detail = strings(R.array.effect_details);
        if (!s.isSame()) detail[Settings.BLEND] = string(R.string.blend_detail_different);
        for (int i = 0; i < effect.length; i++) {
            RadioButton tile = (RadioButton) effects.getChildAt(i);
            text(tile, label(effect[i], detail[i], R.style.TileDetail));
            tile.setChecked(i == s.effect);
            enable(tile, usable && (s.isBoth() || !Settings.needsBoth(i)));
        }
        text(R.id.effect_note, s.isBoth() ? "" : string(R.string.needs_both));
        move(speed, s.speed, percent(s.speed));
        text(R.id.speed_value, s.usesSpeed() ? percent(s.speed) : string(R.string.no_speed));

        ((RadioButton) root.findViewById(TIMES[s.when])).setChecked(true);
        quiet.setChecked(s.quiet);
        text(R.id.quiet, label(string(R.string.quiet), string(s.quiet && s.from == s.until ? R.string.quiet_never : R.string.quiet_detail), R.style.Detail));
        text(R.id.from, label(string(R.string.quiet_from), time(s.from), R.style.Detail_Value));
        text(R.id.until, label(string(R.string.quiet_until), time(s.until), R.style.Detail_Value));
    }

    /** 미리 보기에서 한 곳의 이름 아래에 적는 것. */
    private String state(int zone) {
        if ((taken >> zone & 1) != 0) return string(R.string.taken);
        if (broken) return "";
        if (!s.on || (s.zones >> zone & 1) == 0) return string(R.string.unlit);
        return s.keepsColor() ? name(s.color[zone]) : strings(R.array.effects)[s.effect];
    }

    /** 색의 이름. 견본에 없는 색은 색상이 가장 가까운 견본의 이름으로 부른다. */
    private String name(int rgb) {
        float[] color = new float[3], swatch = new float[3];
        Color.colorToHSV(rgb, color);
        int best = 0;
        float least = 360;
        for (int i = 0; i < swatches.length; i++) {
            if ((swatches[i] & 0xFFFFFF) == rgb) return names[i];
            Color.colorToHSV(swatches[i], swatch);
            if (swatch[1] < .7f) continue;  // 흰색들
            float far = Math.abs(color[0] - swatch[0]);
            far = Math.min(far, 360 - far);
            if (far < least) {
                least = far;
                best = i;
            }
        }
        return color[1] < .15f ? string(R.string.white) : names[best];
    }

    /** 지금 고를 수 없는 것은 감추지 않고 흐리게 둔다. 감추면 그 아래에 있는 것이 튄다. */
    private static void enable(View view, boolean usable) {
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) enable(group.getChildAt(i), usable);
        } else {
            view.setEnabled(usable);
            view.setAlpha(usable ? 1 : .4f);
        }
    }

    private void text(int id, CharSequence value) { text(root.findViewById(id), value); }

    /** 달라진 것만 바꾼다. 그러지 않으면 화면 낭독기가 같은 줄을 또 읽는다. */
    private static void text(TextView view, CharSequence value) {
        if (!view.getText().toString().contentEquals(value)) view.setText(value);
    }

    /** 이름과 그 아래의 다른 모양의 글. */
    private CharSequence label(String name, String detail, int style) {
        SpannableStringBuilder text = new SpannableStringBuilder(name);
        if (!detail.isEmpty()) text.append("\n").append(detail, new TextAppearanceSpan(context, style), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
        return text;
    }

    /** 막대의 자리와, 화면 낭독기가 읽을 값. */
    private static void move(SeekBar bar, int value, String spoken) {
        bar.setProgress(value);
        bar.setStateDescription(spoken);
    }

    private static void thumb(SeekBar bar, int color) { ((LayerDrawable) bar.getThumb().mutate()).getDrawable(1).setTint(color); }

    private static void track(SeekBar bar, int... colors) { ((GradientDrawable) bar.getProgressDrawable().mutate()).setColors(colors); }

    private static String percent(int value) { return NumberFormat.getPercentInstance().format(value / 100.); }

    private String time(int minutes) {
        Calendar time = Calendar.getInstance();
        time.set(Calendar.HOUR_OF_DAY, minutes / 60);
        time.set(Calendar.MINUTE, minutes % 60);
        return DateFormat.getTimeFormat(context).format(time.getTime());
    }

    private int size(int id) { return context.getResources().getDimensionPixelSize(id); }

    private String string(int id) { return context.getString(id); }

    private String[] strings(int id) { return context.getResources().getStringArray(id); }

    // ---------------------------------------------------------------- 고르기

    private void change(Runnable edit, boolean done) {
        edit.run();
        fill();
        out.put(s, done);
    }

    private void mix() { s.paint(zone, Color.HSVToColor(hsv) & 0xFFFFFF); }

    private void tiles(GridLayout grid, int pictures, IntConsumer choose) {
        TypedValue mark = new TypedValue();
        context.getTheme().resolveAttribute(android.R.attr.listChoiceIndicatorSingle, mark, true);
        TypedArray picture = context.getResources().obtainTypedArray(pictures);
        for (int i = 0; i < picture.length(); i++) {
            int value = i;
            RadioButton tile = option(grid, R.style.Tile, () -> choose.accept(value));  // 그림, 이름, 그 아래에 동그란 단추
            tile.setCompoundDrawablesRelativeWithIntrinsicBounds(null, context.getDrawable(picture.getResourceId(i, 0)), null, context.getDrawable(mark.resourceId));
        }
        picture.recycle();
    }

    private RadioButton option(GridLayout grid, int style, Runnable choose) {
        RadioButton view = new RadioButton(context, null, 0, style);
        view.setOnClickListener(v -> change(choose, true));
        GridLayout.LayoutParams cell = new GridLayout.LayoutParams(GridLayout.spec(GridLayout.UNDEFINED, GridLayout.FILL),
                GridLayout.spec(GridLayout.UNDEFINED, GridLayout.FILL, 1f));
        int gap = size(R.dimen.gap);
        cell.setMargins(gap, gap, gap, gap);
        cell.width = 0;
        grid.addView(view, cell);
        return view;
    }

    private SeekBar bar(int id, IntConsumer choose) {
        SeekBar bar = root.findViewById(id);
        bar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar view, int value, boolean byUser) {
                if (byUser) change(() -> choose.accept(value), !dragging);  // 키보드와 화면 낭독기는 끌지 않고 바로 바꾼다
            }

            @Override public void onStartTrackingTouch(SeekBar view) { dragging = true; }

            @Override public void onStopTrackingTouch(SeekBar view) {
                dragging = false;
                out.put(s, true);
            }
        });
        return bar;
    }

    private void pick(boolean from) {
        int old = from ? s.from : s.until;
        new TimePickerDialog(context, (view, hour, minute) -> change(() -> {
            if (from) s.from = hour * 60 + minute;
            else s.until = hour * 60 + minute;
        }, true), old / 60, old % 60, DateFormat.is24HourFormat(context)).show();
    }
}
