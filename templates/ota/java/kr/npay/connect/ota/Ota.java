package kr.npay.connect.ota;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 업데이트의 root 쪽. npay-ota가 app_process로 `install <목록의 SHA-256>`이나 `boot`를 부른다. Android 클래스를 쓰지 않아
 * PC에서도 그대로 시험한다.
 *
 * 새 system은 지금 system이 도는 동안 /data에 DSU 이미지로 쓰고 한 번만 시험으로 켠다. 잘 켜지면 쓰이지 않는 system_a로 옮긴다.
 * 어느 때 전원이 끊겨도 온전한 system이 하나는 남는다. 단계는 gsid와 순정 첫 단계 init이 쓰는 install_status가 말해 준다.
 *   0         다음 부팅에 한 번 켜 본다
 *   disabled  시험으로 켜는 중이거나 시험이 끝났다. 다음 부팅은 옛 system이다
 *   ok        이미지가 system이다. system_a로 옮기는 중이라 전원이 끊겨도 이미지로 다시 켜진다
 *   wipe      system_a가 완성됐다. 다음 부팅은 system_a이고 gsid가 이미지를 지운다
 * 우리 쪽지(NOTE)는 어느 버전에서 어느 버전으로 가는지만 기억한다: `staging|trial <옛 버전> <새 버전> <크기> <SHA-256>`
 */
public final class Ota {
    private static final String ROOT = System.getenv().getOrDefault("NPAY_OTA_ROOT", ""), MAPPER = "/dev/block/mapper/";
    private static final File DSU = at("/metadata/gsi/dsu"), STATUS = new File(DSU, "install_status"), BOOTED = new File(DSU, "booted");
    private static final File NOTE = at("/metadata/npay-ota/update"), RELEASE = at("/system/etc/npay-ota");
    private static final File BOX = at("/data/user_de/0/kr.npay.connect.update/files/outbox");
    private static final int PIECE = 1 << 20;

    public static void main(String[] a) throws Exception {
        try {
            if (a[0].equals("install")) install(a[1]);
            else boot();
        } catch (IOException | RuntimeException e) {
            e.printStackTrace();
            Refused why = e instanceof Refused ? (Refused) e : new Refused("io");
            state("failed " + why.code + " " + System.currentTimeMillis() + " " + why.bytes);
            System.exit(1);
        }
    }

    // ---------------------------------------------------------------- 옛 system에서: 새 system을 /data에 쓴다

    /** seen은 사용자가 화면에서 본 목록의 SHA-256이다. 앱이 쓴 것은 아무것도 믿지 않고 여기서 모두 다시 확인한다. */
    private static void install(String seen) throws Exception {
        if (BOOTED.exists()) throw new Refused("restart_first");  // 이미지로 켜진 동안에는 gsid가 새 이미지를 받지 않는다
        state("installing 0");
        Release own = new Release(RELEASE);
        byte[] list = small(new File(BOX, "update.txt"), Index.LIMIT);
        if (!Hash.of(list).equals(seen)) throw new Refused("changed");
        Index index = Index.read(list, own.keys);
        index.accept(own);
        File system = at(MAPPER + "system_a");
        long size = index.number("system_bytes");
        if (size < Plan.BLOCK || size > Long.parseLong(output("blockdev", "--getsize64", system.getPath()).trim())) throw new Refused("needs_pc");
        long missing = size + Release.SPARE - at("/data").getUsableSpace();
        if (missing > 0) throw new Refused("no_space", missing);
        Plan plan = plan(index, hash(system, ext4Bytes(system), "installing", 0, 20));
        if (!plan.target.equals(index.text("system_sha256")) || plan.targetBytes != size) throw new Refused("damaged");
        undo();
        try {
            stage(plan, system, " " + own.version + " " + index.number("version") + " " + size + " " + plan.target);
        } catch (IOException | RuntimeException e) {
            undo();
            throw e;
        }
        state("restart");
    }

    /** 설치된 system에 꼭 맞는 작은 꾸러미, 없으면 전체 꾸러미. 앱이 둘 다 받아 두지 않았으면 fetch_full로 전체를 받게 하고, 전체가 없는 목록이면 PC로 설치하게 한다. */
    private static Plan plan(Index index, String installed) throws IOException {
        for (Index.Pack pack : new Index.Pack[] {index.delta(installed), index.full()}) {
            File file = pack == null ? null : new File(BOX, pack.plan + ".txt");
            if (file == null || !file.isFile()) continue;
            byte[] text = small(file, 8 << 20);
            if (!Hash.of(text).equals(pack.plan)) throw new Refused("damaged");
            Plan plan = new Plan(text);
            if (plan.source.equals("-") || plan.source.equals(installed)) return plan;
        }
        if (index.full() == null) throw new Refused("needs_pc");
        throw new Refused("fetch_full");
    }

    /** 이미지의 마지막 블록은 전체 해시가 맞고 쪽지까지 쓴 뒤에 넘긴다. 그 블록이 와야 gsid가 이미지를 완성으로 보고 다음 부팅에 걸어 둔다. */
    private static void stage(Plan plan, File system, String words) throws Exception {
        write(NOTE, "staging" + words);
        Process gsi = new ProcessBuilder("gsi_tool", "create-partition", "--partition-name", "system", "--size", String.valueOf(plan.targetBytes))
                .redirectOutput(ProcessBuilder.Redirect.INHERIT).redirectError(ProcessBuilder.Redirect.INHERIT).start();
        try (RandomAccessFile old = new RandomAccessFile(system, "r"); OutputStream pipe = gsi.getOutputStream()) {
            Held out = new Held(pipe, plan.targetBytes);
            plan.run(old, Ota::part, out);
            if (!Hash.hex(out.digest.digest()).equals(plan.target)) throw new Refused("damaged");
            write(NOTE, "trial" + words);
            pipe.write(out.last);
        } catch (IOException e) {
            gsi.destroy();
            throw e;
        } finally {
            gsi.waitFor();
        }
        run("sync");
        if (gsi.exitValue() != 0 || !text(STATUS).equals("0") || !new File(DSU, "one_shot_boot").exists()) throw new IOException("not armed");
    }

    /** 앱이 파일을 바꿀 수 있으므로, 조각은 메모리에 읽어 확인하고 그 메모리를 쓴다. */
    private static byte[] part(String hash, long size) throws IOException {
        byte[] data = small(new File(BOX, hash + ".bin"), (int) size);
        if (data.length != size || !Hash.of(data).equals(hash)) throw new Refused("damaged");
        return data;
    }

    /** 마지막 블록만 남기고 넘긴다. */
    private static final class Held extends OutputStream {
        final MessageDigest digest = Hash.sha256();
        final byte[] last = new byte[Plan.BLOCK];
        private final OutputStream out;
        private final long size;
        private long at;

        Held(OutputStream out, long size) { this.out = out; this.size = size; }

        @Override public void write(int b) { throw new UnsupportedOperationException(); }

        @Override public void write(byte[] b, int from, int n) throws IOException {
            digest.update(b, from, n);
            long end = size - last.length;
            int pass = (int) Math.max(0, Math.min(n, end - at));
            out.write(b, from, pass);
            if (n > pass) System.arraycopy(b, from + pass, last, (int) (at + pass - end), n - pass);
            progress("installing", 20, 100, at, at += n, size);
        }
    }

    // ---------------------------------------------------------------- 켜진 뒤마다: 시험을 판단하고 옮기고 치운다

    private static void boot() throws Exception {
        String[] note = text(NOTE).split(" ");
        if (note.length != 5) { state("idle"); return; }
        if (!BOOTED.exists()) { settle(note); return; }
        File image = at(MAPPER + "system_gsi");
        long size = Index.parse(note[3]);
        if (text(STATUS).equals("disabled")) {
            state("finishing 0");
            waitUntilHealthy();
            if (!hash(image, size, "finishing", 0, 40).equals(note[4])) throw new Refused("damaged");  // 받아들이지 않으면 guard가 다시 켜고, 옛 system으로 돌아간다
            write(STATUS, "ok");  // 이때부터 전원이 끊겨도 새 system이다
        }
        if (text(STATUS).equals("ok")) {
            copy(image, size, note[4]);
            run("gsi_tool", "wipe");  // 이미지로 켜진 동안에는 다음 부팅에 지우라는 표시만 한다
            run("sync");  // 표시가 먼저 남아야 한다. 쪽지는 그다음이다
            result(note, true);
            delete(NOTE);
        }
        state("idle");
    }

    /** system_a로 켜졌는데 쪽지가 남아 있다: 재부팅을 기다리는 중이거나, 시험에 실패했거나, 쓰다가 전원이 끊겼다. */
    private static void settle(String[] note) throws Exception {
        if (text(STATUS).equals("0")) {
            if (!output("getprop", "npay.update.state").trim().isEmpty()) { state("restart"); return; }  // 이번에 켜진 뒤 걸어 둔 것이다
            undo();
            throw new Refused("not_started");  // 다시 켰는데도 첫 단계 init이 이미지를 쓰지 않았다
        }
        boolean isNew = String.valueOf(new Release(RELEASE).version).equals(note[2]);
        if (isNew || text(STATUS).equals("disabled")) result(note, isNew);  // 아니면 쓰다가 끊긴 것이라 알릴 결과가 없다
        undo();
        state("idle");
    }

    /**
     * system_server와 SystemUI가 한동안 죽지 않고, 다음 업데이트를 받을 앱이 있으면 잘 켜진 것으로 본다. /proc과 파일만 읽는다.
     * SELinux 정책이 system_server와 우리 사이의 응답을 막아서 pm, cmd, am, settings, dumpsys를 부르면 멈춘다.
     */
    private static void waitUntilHealthy() throws Exception {
        String before = "";
        for (int same = 0; same < Integer.getInteger("npay.healthy", 6); ) {
            Thread.sleep(Integer.getInteger("npay.step", 10_000));
            String server = output("pidof", "system_server").trim(), screen = output("pidof", "com.android.systemui").trim(), now = server + " " + screen;
            boolean good = !server.isEmpty() && !screen.isEmpty() && ("\n" + text(at("/data/system/packages.list"))).contains("\nkr.npay.connect.update ");
            same = good && now.equals(before) ? same + 1 : 0;
            before = now;
        }
    }

    /** system_a는 읽기 전용으로 이어져 있어, super의 같은 구간을 쓰기용으로 한 번 더 잇는다. 내용이 다른 조각만 써서 짧게 끝낸다. */
    private static void copy(File image, long size, String hash) throws Exception {
        List<String> create = new ArrayList<>(Arrays.asList("dmctl", "create", "npay_system_a"));
        Matcher m = Pattern.compile("(?m)^(\\d+)-(\\d+): linear, (\\d+:\\d+) (\\d+)$").matcher(output("dmctl", "table", "system_a"));
        long end = 0;
        while (m.find()) {
            long first = Long.parseLong(m.group(1));
            boolean inSuper = text(at("/sys/dev/block/" + m.group(3) + "/uevent")).contains("\nPARTNAME=super\n");
            if (first != end || !inSuper) throw new IOException("system_a is not in super");
            end = Long.parseLong(m.group(2));
            create.addAll(Arrays.asList("linear", String.valueOf(first), String.valueOf(end - first), "/dev/block/by-name/super", m.group(4)));
        }
        if (end * 512 < size) throw new IOException("system_a is too small");
        output("dmctl", "delete", "npay_system_a");  // 이번에 켜진 뒤 이 프로그램이 도중에 죽었으면 남아 있다
        run(create.toArray(new String[0]));
        String target = output("dmctl", "getpath", "npay_system_a").trim();
        for (int i = 0; i < 50 && !new File(target).exists(); i++) Thread.sleep(100);  // 장치 파일은 ueventd가 만든다
        try (RandomAccessFile from = new RandomAccessFile(image, "r"); RandomAccessFile to = new RandomAccessFile(target, "rw")) {
            byte[] a = new byte[PIECE], b = new byte[PIECE];
            for (long at = 0; at < size; at += PIECE) {
                int n = (int) Math.min(PIECE, size - at);
                from.readFully(a, 0, n);
                to.seek(at);
                to.readFully(b, 0, n);
                if (!Arrays.equals(a, 0, n, b, 0, n)) {
                    to.seek(at);
                    to.write(a, 0, n);
                }
                progress("finishing", 40, 80, at, at + n, size);
            }
            to.getFD().sync();
        } finally {
            run("blockdev", "--flushbufs", target);
            run("dmctl", "delete", "npay_system_a");
        }
        Files.write(at("/proc/sys/vm/drop_caches").toPath(), "3".getBytes(StandardCharsets.US_ASCII));  // 메모리가 아니라 저장장치에서 읽어 확인한다
        if (!hash(at(MAPPER + "system_a"), size, "finishing", 80, 100).equals(hash)) throw new IOException("system_a differs");
    }

    // ---------------------------------------------------------------- 작은 것들

    private static File at(String path) { return new File(ROOT + path); }

    /** 이미지와 쪽지를 지운다. 이미지가 없으면 gsi_tool이 오류를 내지만 괜찮다. */
    private static void undo() throws IOException {
        output("gsi_tool", "wipe");
        delete(NOTE);
    }

    /** 앱이 읽는 결과: `ok|returned <옛 버전> <새 버전> <때(초)>`. returned면 옛 버전으로 돌아온 것이다. */
    private static void result(String[] note, boolean ok) throws IOException {
        run("setprop", "persist.npay.update.last", (ok ? "ok " : "returned ") + note[1] + " " + note[2] + " " + System.currentTimeMillis() / 1000);
    }

    /** 앱이 읽는 지금 상태: idle, installing <퍼센트>, restart, finishing <퍼센트>, failed <까닭> <때(밀리초)> <모자라는 크기>. */
    private static void state(String value) throws IOException { run("setprop", "npay.update.state", value); }

    private static void progress(String word, int from, int to, long before, long now, long size) throws IOException {
        long percent = from + (to - from) * now / size;
        if (percent != from + (to - from) * before / size) state(word + " " + percent);
    }

    private static String hash(File device, long size, String word, int from, int to) throws IOException {
        MessageDigest d = Hash.sha256();
        byte[] b = new byte[PIECE];
        try (RandomAccessFile in = new RandomAccessFile(device, "r")) {
            for (long at = 0; at < size; ) {
                int n = (int) Math.min(b.length, size - at);
                in.readFully(b, 0, n);
                d.update(b, 0, n);
                progress(word, from, to, at, at += n, size);
            }
        }
        return Hash.hex(d.digest());
    }

    /** system_a가 그 안의 system보다 클 수 있어, 크기를 ext4의 superblock에서 읽는다. */
    private static long ext4Bytes(File device) throws IOException {
        byte[] b = new byte[1024];
        try (RandomAccessFile in = new RandomAccessFile(device, "r")) {
            in.seek(1024);
            in.readFully(b);
        }
        ByteBuffer s = ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN);
        if ((s.getShort(56) & 0xffff) != 0xef53) throw new IOException("not ext4");
        return (s.getInt(4) & 0xffffffffL) << (10 + s.getInt(24));
    }

    private static byte[] small(File f, int limit) throws IOException {
        try (InputStream in = new FileInputStream(f)) {
            byte[] data = in.readNBytes(limit + 1);
            if (data.length > limit) throw new Refused("damaged");
            return data;
        }
    }

    private static String text(File f) throws IOException {
        return f.exists() ? new String(Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8) : "";
    }

    /** 전원이 끊겨도 옛 내용이나 새 내용 가운데 하나가 온전히 남는다. */
    private static void write(File f, String text) throws IOException {
        f.getParentFile().mkdirs();
        File tmp = new File(f.getPath() + ".tmp");
        try (FileOutputStream out = new FileOutputStream(tmp)) {
            out.write(text.getBytes(StandardCharsets.UTF_8));
            out.getFD().sync();
        }
        Files.move(tmp.toPath(), f.toPath(), StandardCopyOption.ATOMIC_MOVE);
        run("sync");
    }

    private static void delete(File f) throws IOException {
        Files.deleteIfExists(f.toPath());
        run("sync");
    }

    private static void run(String... command) throws IOException {
        if (start(command, null) != 0) throw new IOException(String.join(" ", command));
    }

    private static String output(String... command) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        start(command, out);
        return out.toString("UTF-8");
    }

    private static int start(String[] command, OutputStream out) throws IOException {
        ProcessBuilder b = new ProcessBuilder(command).redirectError(ProcessBuilder.Redirect.INHERIT);
        if (out == null) b.redirectOutput(ProcessBuilder.Redirect.INHERIT);
        Process p = b.start();
        p.getOutputStream().close();
        if (out != null) p.getInputStream().transferTo(out);
        try {
            return p.waitFor();
        } catch (InterruptedException e) {
            throw new IOException(e);
        }
    }
}
