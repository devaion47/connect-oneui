package kr.npay.connect.update;

import kr.npay.connect.ota.Hash;
import kr.npay.connect.ota.Index;
import kr.npay.connect.ota.Plan;
import kr.npay.connect.ota.Refused;
import kr.npay.connect.ota.Release;

import android.app.AlarmManager;
import android.content.Context;
import android.content.SharedPreferences;
import android.net.ConnectivityManager;
import android.os.storage.StorageManager;

import java.io.File;
import java.io.IOException;
import java.net.URL;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.function.BooleanSupplier;

/** 화면과 작업이 함께 쓰는 일: 확인하고, 받고, root 쪽에 넘긴다. 프로세스마다 하나다. */
final class Updater {
    private static final long ANSWER = 20_000_000_000L;  // root 쪽은 부탁을 받으면 이 시간(나노초) 안에 상태를 바꾼다
    private static final long MINUTE = 60_000, FRESH = 30 * MINUTE, ALARM = 60 * MINUTE;
    private static final long LOOK = Long.getLong("npay.look", 3000), LOOKS = 160;  // 8분. 보통 작업은 10분이면 끊긴다
    private static Updater one;

    final SharedPreferences saved;
    private final Release release;
    private final Context context;
    private final StorageManager storage;
    private final File box;  // root 쪽이 읽는 폴더. 그쪽이 일하는 동안에는 건드리지 않는다
    private volatile Index index;  // 마지막으로 확인한 목록. 서명을 확인한 것만 둔다
    private volatile String seen = "";  // 그 목록의 SHA-256
    private volatile Map<String, Long> parts = Map.of();  // 받을 조각 {SHA-256: 크기}. 계획을 받기 전에는 비어 있다
    private volatile boolean checking, downloading;
    private volatile boolean leaving;  // 다시 켜 달라고 부탁했다. 정말 꺼지기까지 몇 초가 걸린다
    private volatile long asked;  // 설치를 부탁하고 답을 기다리기 시작한 때(nanoTime). 기다리지 않으면 0이다

    static synchronized Updater of(Context c) {
        if (one == null) one = new Updater(c.getApplicationContext(), new File("/system/etc/npay-ota"));
        return one;
    }

    Updater(Context c, File folder) {
        try {
            release = new Release(folder);
        } catch (IOException e) {
            throw new IllegalStateException(e);  // 빌드가 이 앱과 함께 넣는다
        }
        context = c.createDeviceProtectedStorageContext();  // 잠금을 풀기 전에도 읽을 수 있다
        saved = context.getSharedPreferences("update", Context.MODE_PRIVATE);
        storage = context.getSystemService(StorageManager.class);
        box = new File(context.getFilesDir(), "outbox");
        box.mkdirs();
        try {
            byte[] data = Files.readAllBytes(new File(box, "update.txt").toPath());
            index = Index.read(data, release.keys);
            seen = Hash.of(data);
            readPlan(pack());
        } catch (IOException e) {
            // 아직 받은 것이 없다
        }
    }

    // ---------------------------------------------------------------- 화면이 보여 주는 것

    /** 지금 보여 줄 값. root 쪽의 답도 여기서 받아들인다. */
    State state() {
        listen();
        State s = new State();
        String[] root = Root.state();
        s.kind = kind(root[0]);
        s.percent = root.length == 2 ? Integer.parseInt(root[1]) : 0;
        s.onImage = Root.isOnImage();
        s.problem = saved.getString("problem", "");
        if (s.onImage && root[0].equals("failed")) s.problem = "unfinished";
        else if (s.onImage && s.problem.equals("no_space")) s.problem = "restart_first";  // 다시 켜면 이미지의 자리도 비워진다
        else if (s.problem.isEmpty() && isReturned() && Set.of(State.Kind.AVAILABLE, State.Kind.PAUSED, State.Kind.READY).contains(s.kind)) s.problem = "returned";
        s.missing = saved.getLong("missing", 0);
        s.checked = saved.getLong("checked", 0);
        s.version = release.values.get("version");
        s.base = release.values.get("base");
        s.last = Root.last();
        s.have = have();
        s.total = total();
        if (isNewer()) {
            s.newVersion = index.text("version");
            s.notes = index.text("notes");
            s.download = size();
        }
        return s;
    }

    private State.Kind kind(String root) {
        if (root.equals("installing") || asked != 0 || isWaiting()) return State.Kind.INSTALLING;
        if (root.equals("restart")) return State.Kind.RESTART;
        if (root.equals("finishing")) return State.Kind.FINISHING;
        if (checking) return State.Kind.CHECKING;
        if (!isNewer()) return saved.contains("checked") ? State.Kind.CURRENT : State.Kind.UNKNOWN;
        if (downloading) return State.Kind.DOWNLOADING;
        if (!parts.isEmpty() && have() == total()) return State.Kind.READY;
        if (saved.getBoolean("wanted", false)) return State.Kind.WAITING;
        return have() > 0 ? State.Kind.PAUSED : State.Kind.AVAILABLE;
    }

    /** 이 단말이 받을 꾸러미의 크기. */
    long size() {
        try {
            return pack().bytes;
        } catch (Refused e) {
            return 0;
        }
    }

    long total() { return parts.values().stream().mapToLong(Long::longValue).sum(); }

    long have() {
        return parts.keySet().stream().mapToLong(name -> new File(box, name + ".bin").length() + new File(box, name + ".bin.part").length()).sum();
    }

    boolean isNewer() {
        try {
            return index != null && index.number("version") > release.version;
        } catch (Refused e) {
            return false;
        }
    }

    /** root 쪽이 쓰거나 읽고 있다. 이미지로 켜졌으면 새 버전을 받아들일 때까지다. 받아들이지 않으면 옛 버전이 같은 파일로 다시 설치한다. */
    private boolean isBusy() {
        String root = Root.state()[0];
        return asked != 0 || isWaiting() || root.equals("installing") || root.equals("restart") || Root.isOnImage() && !root.equals("idle");
    }

    /** 한 번 설치했지만 켜지지 않은 버전이다. 보여 주되 스스로 다시 받지는 않는다. */
    boolean isReturned() {
        String[] last = Root.last();
        return index != null && last[0].equals("returned") && last[2].equals(index.text("version"));
    }

    /** 사용자가 멈췄다. 단추를 누르거나 다른 버전이 나올 때까지 스스로 이어서 받지 않는다. */
    boolean isPaused() { return saved.getBoolean("paused", false); }

    boolean wantsDownload() { return saved.getBoolean("wanted", false) || saved.getBoolean("auto", true) && !isPaused() && !isReturned(); }

    /** 나중에 다시 해 볼 만한가. 다른 까닭은 서버의 목록이 바뀌기 전에는 달라지지 않는다. */
    boolean mayRetry() { return Set.of("server", "no_network").contains(saved.getString("problem", "")); }

    void pause() { saved.edit().remove("wanted").putBoolean("paused", true).apply(); }

    void want() { saved.edit().putBoolean("wanted", true).remove("paused").remove("problem").apply(); }

    // ---------------------------------------------------------------- 하는 일. 오래 걸려서 주 스레드에서 부르지 않는다

    synchronized boolean check(Fetch.Opener net) {
        if (isBusy()) return false;
        checking = true;
        try {
            byte[] data = Fetch.small(net, url("update.txt"), Index.LIMIT);
            Index next = Index.read(data, release.keys);
            if (next.number("version") > release.version) next.accept(release);
            File tmp = new File(box, "update.txt.new");
            Files.write(tmp.toPath(), data);
            Files.move(tmp.toPath(), new File(box, "update.txt").toPath(), StandardCopyOption.ATOMIC_MOVE);
            if (index == null || !index.text("version").equals(next.text("version"))) saved.edit().remove("paused").apply();
            index = next;
            seen = Hash.of(data);
            parts = Map.of();
            if (isNewer()) readPlan(pack()); else clear(Set.of());
            saved.edit().putLong("checked", System.currentTimeMillis()).remove("problem").apply();
            return true;
        } catch (IOException e) {
            problem(e, context.getSystemService(ConnectivityManager.class).getActiveNetwork() == null ? "no_network" : "server");
            return false;
        } finally {
            checking = false;
        }
    }

    /** 모두 받았으면 true다. 이미 받은 조각은 다시 받지 않는다. */
    synchronized boolean download(Fetch.Opener net, BooleanSupplier stop) {
        if (isBusy() || !isNewer()) return false;
        downloading = true;
        BooleanSupplier halt = () -> stop.getAsBoolean() || isPaused();
        try {
            Index.Pack pack = pack();
            Fetch.file(net, url(place("plans", pack.plan + ".txt")), new File(box, pack.plan + ".txt"), pack.planBytes, pack.plan, halt);
            readPlan(pack);
            Set<String> keep = new HashSet<>(Set.of(pack.plan + ".txt"));
            for (String name : parts.keySet()) keep.addAll(Set.of(name + ".bin", name + ".bin.part"));
            clear(keep);
            requireSpace(total() - have() + room());  // 다 받고 나서 설치할 자리가 없다고 하지 않게 미리 본다
            for (Map.Entry<String, Long> p : parts.entrySet())
                Fetch.file(net, url(place("parts", p.getKey() + ".bin")), new File(box, p.getKey() + ".bin"), p.getValue(), p.getKey(), halt);
            saved.edit().remove("wanted").remove("problem").apply();
            return true;
        } catch (Fetch.Stopped e) {
            return false;
        } catch (IOException e) {
            problem(e, context.getSystemService(ConnectivityManager.class).getActiveNetwork() == null ? "no_network" : "server");
            return false;
        } finally {
            downloading = false;
        }
    }

    /**
     * 단추 한 번으로 끝까지 간다: 지난 업데이트의 이미지로 켜져 있으면 먼저 다시 켜고, 설치하고, 새 버전으로 다시 켠다.
     * 다음에 할 일(step)은 install이나 restart이고, 나머지는 goOn이 잇는다.
     */
    synchronized void install() {
        if (isBusy() || isAlarmSoon()) return;
        if (!Root.isOnImage()) {
            start();
            return;
        }
        step("install");
        asked = System.nanoTime();
        restart();
    }

    /** 사용자가 시킨 설치의 다음 일을 한다. 아직 기다릴 것이 있으면 true다. */
    synchronized boolean goOn() {
        listen();
        String step = saved.getString("step", ""), root = Root.state()[0];
        if (step.isEmpty()) return leaving;
        if (!isFresh()) {
            step("");
            return false;
        }
        if (step.equals("install")) {
            if (Root.isOnImage() || !root.equals("idle")) return true;  // 다시 켜지기를, 켜진 뒤에는 root 쪽을 기다린다
            boolean isSame = seen.equals(saved.getString("step_index", ""));
            step("");
            if (!isSame) problem(new Refused("changed"), "");
            else if (!isAlarmSoon()) start();
            return asked != 0;
        }
        if (!root.equals("restart")) return asked != 0 || root.equals("installing");
        step("");
        if (isAlarmSoon()) return false;  // 다시 시작하는 단추가 남는다
        leaving = true;
        restart();
        return leaving;
    }

    /** 기다릴 것이 없어질 때까지 몇 초마다 본다. 제한 시간이 다 돼서 그만두면 true다. 작업을 새로 예약하면 몇 분씩 늦어질 때가 있다. */
    static boolean watch(BooleanSupplier isOpen, BooleanSupplier stop) {
        for (int i = 0; i < LOOKS; i++) {
            if (!isOpen.getAsBoolean()) return false;
            if (stop.getAsBoolean()) return true;
            try {
                Thread.sleep(LOOK);
            } catch (InterruptedException e) {
                return true;
            }
        }
        return true;
    }

    /** 앱들의 캐시를 비워 설치할 자리를 만들고 root 쪽에 부탁한다. 받은 파일은 그쪽이 처음부터 다시 확인한다. */
    private void start() {
        asked = System.nanoTime();
        step("restart");
        saved.edit().remove("problem").apply();
        try {
            requireSpace(room());
            storage.allocateBytes(StorageManager.UUID_DEFAULT, room());
            Root.ask(box, "install", seen);
            asked = System.nanoTime();
        } catch (IOException e) {
            asked = 0;
            step("");
            problem(e, "io");
        }
    }

    void restart() {
        try {
            Root.ask(box, "restart", "");
        } catch (IOException e) {
            leaving = false;
            asked = 0;
            step("");
            problem(e, "io");
        }
    }

    /**
     * 다시 켜기 전의 문제는 잊는다. root 쪽의 답은 켤 때마다 비므로, 실패는 이번에 켜진 뒤의 일이고 화면이 이미 받아들였을 수 있다.
     * 이어갈 설치는 지난 업데이트를 마치고 켜진 때뿐이다. 새 버전이 켜지지 않아 돌아왔을 때 이으면 설치를 끝없이 되풀이한다.
     */
    void booted() {
        if (!isWaiting() || Root.isOnImage()) step("");
        if (!Root.state()[0].equals("failed")) saved.edit().remove("problem").apply();
    }

    /** 업데이트가 끝나 쓸모없어진 파일을 지운다. */
    synchronized void tidy() { if (index != null && !isNewer() && !isBusy()) clear(Set.of()); }

    // ---------------------------------------------------------------- 작은 것들

    private void step(String next) {
        saved.edit().putString("step", next).putString("step_index", seen).putLong("step_at", System.currentTimeMillis()).apply();
    }

    /** 단추를 누른 지 오래됐거나 시계가 틀리면 잇지 않는다. 한참 뒤에 켜진 단말이 갑자기 다시 켜지면 안 된다. */
    private boolean isFresh() { return Math.abs(System.currentTimeMillis() - saved.getLong("step_at", 0)) < FRESH; }

    /** 지난 업데이트를 마치려고 다시 켜는 중이거나, 켜진 뒤 설치를 시작하기 전이다. */
    private boolean isWaiting() { return saved.getString("step", "").equals("install") && isFresh(); }

    /** 곧 울릴 알람이 있으면 스스로 다시 켜지 않는다. 켜지지 않거나 늦게 켜지면 알람을 놓친다. */
    private boolean isAlarmSoon() {
        AlarmManager.AlarmClockInfo next = context.getSystemService(AlarmManager.class).getNextAlarmClock();
        if (next == null || next.getTriggerTime() - System.currentTimeMillis() > ALARM) return false;
        problem(new Refused("alarm_soon"), "");
        return true;
    }

    /** 설치를 부탁한 뒤의 답을 기다린다. 못 한 까닭은 속성에 계속 남아 있어서, 적힌 때를 보고 한 번만 받아들인다. */
    private void listen() {
        String[] root = Root.state();
        if (root[0].equals("installing") || root[0].equals("restart")) asked = 0;
        if (asked != 0 && System.nanoTime() - asked > ANSWER) {
            asked = 0;
            step("");
            problem(new Refused("not_answered"), "");
        }
        if (!root[0].equals("failed") || Root.isOnImage() || root[2].equals(saved.getString("failed", ""))) return;
        asked = 0;
        step("");
        saved.edit().putString("failed", root[2]).apply();
        problem(new Refused(root[1], Long.parseLong(root[3])), "");
        if (root[1].equals("damaged")) clear(Set.of());
        if (root[1].equals("fetch_full")) {
            saved.edit().putString("whole", index == null ? "" : index.text("version")).apply();
            parts = Map.of();
        }
    }

    /** GitHub 릴리즈에는 폴더가 없어, 그런 곳을 보는 빌드(release.txt의 flat)는 이름만 쓴다. 이름이 내용의 해시라 겹치지 않는다. */
    private String place(String folder, String name) { return "yes".equals(release.values.get("flat")) ? name : folder + "/" + name; }

    private URL url(String path) throws IOException { return new URL(new URL(release.values.get("server")), path); }

    /** 지금 버전에 맞는 작은 꾸러미. 없거나, 설치된 system에 맞지 않는다고 root 쪽이 알려 줬으면 전체다. */
    private Index.Pack pack() throws Refused {
        Index.Pack small = index.text("version").equals(saved.getString("whole", "")) ? null : index.delta(release.version);
        Index.Pack pack = small == null ? index.full() : small;
        if (pack == null) throw new Refused("needs_pc");
        return pack;
    }

    /** 설치하는 동안 /data에 있어야 하는 자리: 새 system의 이미지와 여유. */
    private long room() throws Refused { return index.number("system_bytes") + Release.SPARE; }

    private void requireSpace(long bytes) throws IOException {
        long missing = bytes - storage.getAllocatableBytes(StorageManager.UUID_DEFAULT);
        if (missing > 0) throw new Refused("no_space", missing);
    }

    private void readPlan(Index.Pack pack) throws IOException {
        File plan = new File(box, pack.plan + ".txt");
        if (plan.length() == pack.planBytes) parts = new Plan(Files.readAllBytes(plan.toPath())).parts;
    }

    private void clear(Set<String> keep) {
        String[] names = box.list();
        for (String name : names == null ? new String[0] : names)
            if (!keep.contains(name) && !name.equals("update.txt")) new File(box, name).delete();
    }

    private void problem(IOException e, String otherwise) {
        Refused why = e instanceof Refused ? (Refused) e : new Refused(otherwise);
        saved.edit().putString("problem", why.code).putLong("missing", why.bytes).apply();
    }
}
