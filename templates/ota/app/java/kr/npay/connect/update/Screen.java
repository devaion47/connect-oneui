package kr.npay.connect.update;

import android.content.Context;
import android.text.SpannableStringBuilder;
import android.text.Spanned;
import android.text.format.DateUtils;
import android.text.format.Formatter;
import android.text.style.TextAppearanceSpan;
import android.view.View;
import android.widget.Button;
import android.widget.ProgressBar;
import android.widget.TextView;

import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;

/** State 한 벌로 화면을 채운다. 파일, 작업, 서비스를 몰라서 PC에서도 그대로 그려 볼 수 있다. */
final class Screen {
    interface Actions {
        void check();
        void download();
        void pause();
        void install();
        void restart();
        void freeSpace();
    }

    private final View root;
    private final Context context;
    private final Actions act;

    Screen(View root, Actions act) {
        this.root = root;
        this.context = root.getContext();
        this.act = act;
        ((TextView) root.findViewById(R.id.auto)).setText(new SpannableStringBuilder(string(R.string.auto_download)).append("\n")
                .append(string(R.string.auto_download_detail), new TextAppearanceSpan(context, R.style.Detail), Spanned.SPAN_EXCLUSIVE_EXCLUSIVE));
    }

    void show(State s) {
        boolean isRoot = s.kind == State.Kind.INSTALLING || s.kind == State.Kind.FINISHING;
        int percent = isRoot ? s.percent : s.total == 0 ? 0 : (int) (s.have * 100 / s.total);
        String amount = s.total == 0 ? "" : string(R.string.progress_line, size(s.have), size(s.total), percent);
        switch (s.kind) {
            case UNKNOWN:
            case CURRENT:
                String checked = s.checked == 0 ? string(R.string.never) : string(R.string.last_check, when(context, s.checked));
                page(!s.problem.isEmpty() ? R.string.check_failed : s.kind == State.Kind.CURRENT ? R.string.current : R.string.unknown,
                        s.onImage ? checked + "\n" + string(R.string.restart_frees) : checked);
                buttons(R.string.check, act::check, s.onImage ? R.string.restart_now : 0, act::restart);
                break;
            case CHECKING: page(R.string.checking, ""); buttons(0, null, 0, null); break;
            case AVAILABLE:
                page(R.string.available, string(R.string.package_line, version(context, s.newVersion), size(s.download)));
                buttons(R.string.download, act::download, R.string.check, act::check);
                break;
            case DOWNLOADING: page(R.string.downloading, amount); buttons(R.string.pause, act::pause, 0, null); break;
            case PAUSED: page(R.string.paused, amount); buttons(R.string.resume, act::download, 0, null); break;
            case WAITING: page(R.string.waiting, string(R.string.waiting_detail)); buttons(0, null, R.string.cancel, act::pause); break;
            case READY: page(R.string.ready, string(R.string.ready_detail)); buttons(R.string.install, act::install, 0, null); break;
            case INSTALLING: page(R.string.installing, string(R.string.installing_detail, percent)); buttons(0, null, 0, null); break;
            case RESTART: page(R.string.restart, string(R.string.restart_detail)); buttons(R.string.restart_now, act::restart, 0, null); break;
            case FINISHING: page(R.string.finishing, string(R.string.finishing_detail, percent)); buttons(0, null, 0, null); break;
        }
        switch (s.problem) {
            case "no_space":
                if (s.kind == State.Kind.READY) buttons(R.string.free_space, act::freeSpace, R.string.install, act::install);
                else buttons(R.string.free_space, act::freeSpace, R.string.resume, act::download);
                break;
            case "needs_pc": page(R.string.available, ""); break;
            case "unfinished": page(R.string.unfinished, ""); buttons(R.string.restart_now, act::restart, 0, null); break;
            case "restart_first": buttons(R.string.restart_now, act::restart, 0, null); break;
        }
        ProgressBar bar = root.findViewById(R.id.progress);
        boolean moving = isRoot || s.kind == State.Kind.CHECKING || s.kind == State.Kind.DOWNLOADING || s.kind == State.Kind.PAUSED;
        bar.setVisibility(moving ? View.VISIBLE : View.GONE);
        bar.setIndeterminate(s.kind == State.Kind.CHECKING);
        bar.setProgress(percent);
        text(R.id.problem, problem(context, s));
        text(R.id.notes, s.notes);
        root.findViewById(R.id.notes_card).setVisibility(s.notes.isEmpty() ? View.GONE : View.VISIBLE);
        text(R.id.version, string(R.string.version_line, s.base, version(context, s.version)));
        text(R.id.patch, s.patch);
        text(R.id.last, last(s.last));
    }

    private void page(int headline, String detail) {
        text(R.id.headline, string(headline));
        text(R.id.detail, detail);
    }

    /** 달라진 것만 바꾼다. 그러지 않으면 화면 낭독기가 같은 줄을 1초마다 읽는다. */
    private void text(int id, String value) {
        TextView view = root.findViewById(id);
        if (!view.getText().toString().equals(value)) view.setText(value);
        view.setVisibility(value.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void buttons(int first, Runnable a, int second, Runnable b) {
        button(R.id.first, first, a);
        button(R.id.second, second, b);
    }

    private void button(int id, int label, Runnable action) {
        Button view = root.findViewById(id);
        view.setVisibility(label == 0 ? View.GONE : View.VISIBLE);
        if (label == 0) return;
        if (!string(label).contentEquals(view.getText())) view.setText(label);
        view.setOnClickListener(v -> action.run());
    }

    private String last(String[] words) {
        if (words.length < 4) return string(R.string.none_yet);
        String at = when(context, Long.parseLong(words[3]) * 1000);
        return words[0].equals("ok") ? at : string(R.string.returned) + " · " + at;
    }

    /** 하지 못한 까닭의 문구. 이름은 Refused.code와 root 쪽의 상태에 쓰는 것과 같다. */
    static String problem(Context c, State s) {
        switch (s.problem) {
            case "": return "";
            case "no_network": return c.getString(R.string.no_network);
            case "server": return c.getString(R.string.server);
            case "signature": return c.getString(R.string.signature);
            case "changed": return c.getString(R.string.changed);
            case "damaged": return c.getString(R.string.damaged);
            case "fetch_full": return c.getString(R.string.fetch_full);
            case "no_space": return c.getString(R.string.no_space, Formatter.formatFileSize(c, s.missing));
            case "needs_pc": return c.getString(R.string.needs_pc);
            case "not_answered": return c.getString(R.string.not_answered);
            case "not_started": return c.getString(R.string.not_started);
            case "alarm_soon": return c.getString(R.string.alarm_soon);
            case "unfinished": return c.getString(R.string.unfinished_detail);
            case "restart_first": return c.getString(R.string.restart_first);
            case "returned": return c.getString(R.string.returned_detail, version(c, s.version));
            default: return c.getString(R.string.install_failed_detail);
        }
    }

    /** 버전은 빌드한 때(UTC yyyymmddHHMM)라서 이 단말의 날짜와 시각으로 보여 준다. 사용자가 다르게 정한 버전은 그대로 보여 준다. */
    static String version(Context c, String version) {
        try {
            LocalDateTime built = LocalDateTime.parse(version, DateTimeFormatter.ofPattern("yyyyMMddHHmm"));
            return when(c, built.toInstant(ZoneOffset.UTC).toEpochMilli());
        } catch (DateTimeParseException e) {
            return version;
        }
    }

    private static String when(Context c, long millis) {
        return DateUtils.formatDateTime(c, millis, DateUtils.FORMAT_SHOW_DATE | DateUtils.FORMAT_SHOW_YEAR | DateUtils.FORMAT_SHOW_TIME);
    }

    private String size(long bytes) { return Formatter.formatFileSize(context, bytes); }

    private String string(int id, Object... values) { return context.getString(id, values); }
}
