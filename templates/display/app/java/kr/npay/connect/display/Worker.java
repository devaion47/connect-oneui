package kr.npay.connect.display;

import java.io.IOException;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/** 고른 것을 차례로 서비스에 보내고 답을 화면에 알린다. 밀리면 마지막 것만 보낸다. 되지 않은 것은 다시 보내지 않고 지금 색을 묻는다. */
final class Worker {
    /** 주 스레드에서 부른다. */
    interface Listener {
        void state(State s);
        void problem(boolean now);
    }

    private final ScheduledExecutorService thread = Executors.newSingleThreadScheduledExecutor();
    private final Listener out;
    private final Executor main;
    private int op;  // 보낼 것. 없으면 0
    private byte[] settings;
    private volatile boolean open;

    Worker(Listener out, Executor main) {
        this.out = out;
        this.main = main;
    }

    void start() {
        open = true;
        load();
    }

    /** 화면이 닫히기 직전에 고른 것까지는 보낸다. */
    void stop() { open = false; }

    void close() { thread.shutdown(); }

    void load() { put(Daemon.GET, new State()); }

    void put(int op, State s) {
        synchronized (this) {
            this.op = op;
            settings = s.bytes();
        }
        thread.execute(this::send);
    }

    private void send() {
        int now;
        byte[] what;
        synchronized (this) {
            now = op;
            what = settings;
            op = 0;
        }
        if (now == 0) return;
        try {
            State s = Daemon.call(now, what);
            boolean last;
            synchronized (this) { last = op == 0; }
            main.execute(() -> {
                out.problem(false);
                if (last) out.state(s);  // 그사이 새로 골랐으면 그 답을 보여 준다
            });
        } catch (IOException e) {
            main.execute(() -> out.problem(true));
            if (open) thread.schedule(this::ask, 1, TimeUnit.SECONDS);
        }
    }

    private void ask() {
        synchronized (this) {
            if (op == 0) {
                op = Daemon.GET;
                settings = new State().bytes();
            }
        }
        send();
    }
}
