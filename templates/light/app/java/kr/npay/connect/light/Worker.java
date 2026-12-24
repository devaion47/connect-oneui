package kr.npay.connect.light;

import java.io.IOException;
import java.util.concurrent.Executor;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

/** 화면이 보이는 동안 0.05초마다 바뀐 설정을 보내고 지금 나가는 색을 받는다. 답이 없으면 1초에 한 번만 다시 해 본다. */
final class Worker {
    /** 주 스레드에서 부른다. */
    interface Listener {
        void settings(Settings s);
        void light(byte[] now);
        /** answered는 답은 왔지만 하지 못했다는 뜻이다. 다시 되면 settings로 알린다. */
        void problem(boolean answered);
    }

    private static final long TURN = 50, REST = 1000;

    private final ScheduledExecutorService thread = Executors.newSingleThreadScheduledExecutor();
    private final Listener out;
    private final Executor main;  // 주 스레드
    private ScheduledFuture<?> turns;
    private byte[] next;  // 보낼 설정. 밀리면 마지막 것만 남는다
    private boolean save;
    private volatile int chosen;  // 화면에서 고른 횟수
    private volatile boolean known;  // 지금 설정을 받았다
    private long rest = System.nanoTime();  // 이때까지 쉰다

    Worker(Listener out, Executor main) {
        this.out = out;
        this.main = main;
    }

    void start() {
        refresh();
        turns = thread.scheduleWithFixedDelay(this::turn, 0, TURN, TimeUnit.MILLISECONDS);
    }

    /** 화면이 닫히기 직전에 바꾼 것까지는 보낸다. */
    void stop() {
        turns.cancel(false);
        thread.execute(() -> {
            try {
                send();
            } catch (IOException e) {
                // 알릴 화면이 없다. 다시 열면 서비스에 남아 있는 설정이 보인다
            }
        });
    }

    void close() { thread.shutdown(); }

    /** 설정을 새로 받는다. 화면 밖(빠른 설정의 타일)에서 바뀌었을 수 있다. */
    void refresh() { known = false; }

    synchronized void put(Settings s, boolean done) {
        next = s.bytes();
        save |= done;
        chosen++;
    }

    private void turn() {
        if (System.nanoTime() - rest < 0) return;
        int before = chosen;
        try {
            send();
            boolean ask = !known;
            if (ask) known = true;  // 묻는 사이에 refresh가 오면 다음 차례에 또 묻는다
            Settings s = ask ? Daemon.get() : null;
            byte[] now = Daemon.watch();
            main.execute(() -> {
                if (ask && chosen == before) out.settings(s);
                else if (ask) refresh();  // 그사이 화면에서 골랐으면 받은 것은 이미 지난 설정이다
                out.light(now);
            });
        } catch (IOException e) {
            known = false;
            rest = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(REST);
            main.execute(() -> out.problem(e instanceof Daemon.Failed));
        }
    }

    private void send() throws IOException {
        byte[] settings;
        boolean done;
        synchronized (this) {
            settings = next;
            done = save;
            next = null;
            save = false;
        }
        if (settings != null) Daemon.put(settings, done);
    }
}
