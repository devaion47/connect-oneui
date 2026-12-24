package kr.npay.connect.display;

import android.app.TimePickerDialog;
import android.content.Context;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.format.DateFormat;
import android.text.style.TextAppearanceSpan;
import android.view.View;
import android.widget.SeekBar;
import android.widget.Switch;
import android.widget.TextView;

import java.util.Calendar;
import java.util.function.IntConsumer;

/** 화면 색을 보여 주고, 고른 것을 내보낸다. 소켓과 스레드를 몰라서 PC에서도 그대로 그려 볼 수 있다. */
final class Screen {
    interface Out {
        void put(int op, State s);
    }

    private final Context context;
    private final View root;
    private final Out out;
    private final SeekBar warmth, nightWarmth;
    private final Switch night, ambient;
    private final Runnable tick = this::tick;
    private State s = new State();
    private boolean dragging;

    Screen(Context context, View root, Out out) {
        this.context = context;
        this.root = root;
        this.out = out;
        warmth = bar(R.id.warmth, value -> s.warmth = snap(value));
        nightWarmth = bar(R.id.night_warmth, value -> s.nightWarmth = snap(value));
        night = root.findViewById(R.id.night);
        ambient = root.findViewById(R.id.ambient);
        night.setText(label(R.string.night, context.getString(R.string.night_detail), R.style.Detail));
        ambient.setText(label(R.string.ambient, context.getString(R.string.ambient_detail), R.style.Detail));
        night.setOnCheckedChangeListener((v, on) -> { if (on != s.night) change(() -> s.night = on); });
        ambient.setOnCheckedChangeListener((v, on) -> {
            if (on != s.ambient) change(() -> {
                s.ambient = on;
                s.room = on ? State.LOOKING : State.UNKNOWN;
            });
        });
        root.findViewById(R.id.from).setOnClickListener(v -> pick(s.from, minutes -> s.from = minutes));
        root.findViewById(R.id.until).setOnClickListener(v -> pick(s.until, minutes -> s.until = minutes));
        root.findViewById(R.id.keep).setOnClickListener(v -> out.put(Daemon.KEEP, s));
        root.findViewById(R.id.undo).setOnClickListener(v -> out.put(Daemon.UNDO, s));
        root.findViewById(R.id.reset).setOnClickListener(v -> out.put(Daemon.KEEP, new State()));  // 원래 색은 묻지 않는다
    }

    /** 서비스가 알려 준 설정과 상태. */
    void show(State now) {
        root.findViewById(R.id.choices).setVisibility(View.VISIBLE);
        root.removeCallbacks(tick);
        if (dragging) {
            s.seconds = now.seconds;
            s.room = now.room;
            s.shift = now.shift;
        } else {
            s = now;
        }
        fill();
        if (s.seconds > 0 || isLooking()) root.postDelayed(tick, 1000);
    }

    void problem(boolean now) { root.findViewById(R.id.problem).setVisibility(now ? View.VISIBLE : View.GONE); }

    void stop() { root.removeCallbacks(tick); }

    private boolean isLooking() { return s.ambient && s.room <= State.LOOKING; }

    private void tick() {
        if (s.seconds > 1) {
            s.seconds--;
            fill();
            root.postDelayed(tick, 1000);
        } else {
            out.put(Daemon.GET, s);  // 돌아갔는지, 빛을 다 봤는지는 서비스가 안다
        }
    }

    /** 색을 바꾸는 막대. 끄는 동안에도 색을 보여 주고, 손을 뗀 때부터 10초를 센다. */
    private SeekBar bar(int id, IntConsumer set) {
        SeekBar bar = root.findViewById(id);
        bar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar view, int value, boolean byUser) {
                if (!byUser) return;
                set.accept(value);
                fill();
                out.put(Daemon.TRY, s);
            }

            @Override public void onStartTrackingTouch(SeekBar view) { dragging = true; }

            @Override public void onStopTrackingTouch(SeekBar view) {
                dragging = false;
                out.put(Daemon.TRY, s);
            }
        });
        return bar;
    }

    /** 가운데에서는 살짝 붙는다. 그러지 않으면 원래 흰색으로 돌아가기 어렵다. */
    private static int snap(int value) { return Math.abs(value - State.NEUTRAL) <= 3 ? State.NEUTRAL : value; }

    /** 색이 아닌 것은 묻지 않고 저장한다. 확인을 기다리는 색이 있으면 그 색과 함께 묻는다. */
    private void change(Runnable set) {
        set.run();
        fill();
        out.put(s.seconds > 0 ? Daemon.TRY : Daemon.KEEP, s);
    }

    private void pick(int old, IntConsumer set) {
        new TimePickerDialog(context, (view, hour, minute) -> change(() -> set.accept(hour * 60 + minute)),
                old / 60, old % 60, DateFormat.is24HourFormat(context)).show();
    }

    private void fill() {
        warmth.setProgress(s.warmth);
        nightWarmth.setProgress(s.nightWarmth);
        night.setChecked(s.night);
        ambient.setChecked(s.ambient);
        for (int id : new int[] {R.id.from, R.id.until, R.id.night_color}) see(id, s.night);
        time(R.id.from, R.string.night_from, s.from);
        time(R.id.until, R.string.night_until, s.until);
        see(R.id.room, s.ambient);
        text(R.id.room, context.getString(isLooking() ? R.string.room_looking : s.room == State.FAILED ? R.string.room_failed
                : s.shift > 0 ? R.string.room_warmer : s.shift < 0 ? R.string.room_cooler : R.string.room_same));
        see(R.id.bottom, s.seconds > 0);
        see(R.id.reset_card, s.seconds == 0 && !s.isOriginal());
        if (s.seconds > 0) text(R.id.left, context.getResources().getQuantityString(R.plurals.left, s.seconds, s.seconds));
    }

    private void see(int id, boolean now) { root.findViewById(id).setVisibility(now ? View.VISIBLE : View.GONE); }

    /** 같은 글을 다시 넣으면 화면 낭독기가 또 읽는다. */
    private void text(int id, CharSequence text) {
        TextView view = root.findViewById(id);
        if (!text.toString().contentEquals(view.getText())) view.setText(text);
    }

    private void time(int id, int name, int minutes) {
        Calendar time = Calendar.getInstance();
        time.set(Calendar.HOUR_OF_DAY, minutes / 60);
        time.set(Calendar.MINUTE, minutes % 60);
        text(id, label(name, DateFormat.getTimeFormat(context).format(time.getTime()), R.style.Detail_Value));
    }

    /** 이름과 그 아래의 작은 글. */
    private CharSequence label(int name, String detail, int style) {
        return new SpannableStringBuilder(context.getString(name)).append("\n")
                .append(detail, new TextAppearanceSpan(context, style), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
    }
}
