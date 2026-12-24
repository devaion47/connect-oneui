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
import java.util.BitSet;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 업데이트의 root 쪽. npay-ota가 app_process로 `install <목록의 SHA-256>`이나 `boot`를 부른다. Android 클래스를 쓰지 않아
 * PC에서도 그대로 시험한다.
 *
 * 새 system은 지금 system이 도는 동안 /data에 DSU 이미지로 쓰고 한 번만 시험으로 켠다. 잘 켜지면 쓰이지 않는 system_a로 옮긴다.
 * eMMC를 아끼려고 지금 system_a와 다른 조각만 쓰고, 나머지는 system_a에서 읽게 잇는다(Table). 조각을 /data에서 읽는 자리에만 옮겨
 * 쓰므로, 옮기는 동안에도 켜진 system은 바뀌지 않는다. 그렇게 할 수 없거나 지난번에 켜지지 않았으면 전체를 쓴다.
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
    private static final File NOTE = at("/metadata/npay-ota/update"), MIXED = new File(NOTE.getParentFile(), "mixed"), KNOWN = new File(NOTE.getParentFile(), "system"), RELEASE = at("/system/etc/npay-ota");
    private static final File BOX = at("/data/user_de/0/kr.npay.connect.update/files/outbox");
    private static final int PIECE = 1 << 20;
    /** 바뀐 조각이 이보다 많으면 메모리에 들고 있지 않고 저장할 때 다시 만든다. */
    private static final int HELD = 64;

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
        Plan plan = null;
        Changes changed = null;
        if (KNOWN.exists() && !MIXED.exists()) {  // 지난번에 옮기고 확인한 해시를 믿어 본다. 그사이 바뀌었으면 만든 것의 해시가 달라서 아래로 간다
            try {
                plan = plan(index, text(KNOWN), size);
                if (!plan.source.equals("-")) changed = changes(plan, system);
            } catch (Refused e) {
                plan = null;
            }
        }
        if (plan == null) {
            plan = plan(index, hash(system, ext4Bytes(system), "installing", 0, 20), size);
            if (!plan.source.equals("-") && !MIXED.exists()) changed = changes(plan, system);
        }
        undo();
        String words = " " + own.version + " " + index.number("version") + " " + size + " " + plan.target;
        if (changed == null || !tryStage(plan, system, words, changed)) {
            room(size);
            tryStage(plan, system, words, null);
        }
        state("restart");
    }

    private static void room(long bytes) throws Refused {
        long missing = bytes + Release.SPARE - at("/data").getUsableSpace();
        if (missing > 0) throw new Refused("no_space", missing);
    }

    /** 바뀐 조각만 쓰다가 뜻밖의 일이 생기면 false다. 그때는 전체를 쓴다. 꾸러미가 틀렸거나(Refused) 전체를 쓰던 때면 그대로 던진다. */
    private static boolean tryStage(Plan plan, File system, String words, Changes changed) throws Exception {
        try {
            stage(plan, system, words, changed);
            return true;
        } catch (IOException | RuntimeException e) {
            undo();
            if (changed == null || e instanceof Refused) throw e;
            e.printStackTrace();
            return false;
        }
    }

    /** 지금 system_a와 다른 조각의 번호. 많지 않으면 내용도 data에 들고 있어, 저장할 때 새 system을 한 번 더 만들지 않는다. */
    private static final class Changes extends BitSet {
        Map<Integer, byte[]> data = new HashMap<>();
    }

    /** 아무것도 쓰지 않고 새 system을 끝까지 만들어 본다. 지금 system_a와 많이 다르면 null이고, 전체를 쓴다. */
    private static Changes changes(Plan plan, File system) throws Exception {
        Changes found = new Changes();
        int pieces = (int) ((plan.targetBytes + PIECE - 1) / PIECE);
        MessageDigest digest = Hash.sha256();
        try (RandomAccessFile old = new RandomAccessFile(system, "r"); RandomAccessFile now = new RandomAccessFile(system, "r")) {
            plan.run(old, Ota::part, new OutputStream() {
                private final byte[] made = new byte[PIECE], mine = new byte[PIECE];
                private long at;

                @Override public void write(int b) { throw new UnsupportedOperationException(); }

                @Override public void write(byte[] b, int from, int n) throws IOException {
                    digest.update(b, from, n);
                    for (int i = 0; i < n; ) {
                        int inside = (int) (at % PIECE), take = Math.min(n - i, PIECE - inside);
                        System.arraycopy(b, from + i, made, inside, take);
                        i += take;
                        progress("installing", 20, 90, at, at += take, plan.targetBytes);
                        if (inside + take == PIECE || at == plan.targetBytes) compare((int) ((at - 1) / PIECE), inside + take);
                    }
                }

                private void compare(int piece, int n) throws IOException {
                    now.seek((long) piece * PIECE);
                    now.readFully(mine, 0, n);
                    if (Arrays.equals(made, 0, n, mine, 0, n)) return;
                    found.set(piece);
                    if (found.cardinality() > HELD) found.data = null;
                    else found.data.put(piece, Arrays.copyOf(made, n));
                }
            });
        }
        if (!Hash.hex(digest.digest()).equals(plan.target)) throw new Refused("damaged");
        // 파이프에 다 들어가지 않는 양이라야 표를 고칠 때 gsid가 이미지를 이미 연 뒤다(stage). 마지막 조각은 짧을 수 있어 앞에서 더한다
        for (int i = 0; i < pieces && found.cardinality() < 4; i++) found.set(i);
        int runs = 0;
        for (int i = found.nextSetBit(0); i >= 0; i = found.nextSetBit(found.nextClearBit(i))) runs++;
        return found.cardinality() * 10 < pieces * 9 && runs < Table.RUNS / 4 ? found : null;
    }

    /** 설치된 system에 꼭 맞는 작은 꾸러미, 없으면 전체 꾸러미. 앱이 둘 다 받아 두지 않았으면 fetch_full로 전체를 받게 하고, 전체가 없는 목록이면 PC로 설치하게 한다. */
    private static Plan plan(Index index, String installed, long size) throws IOException {
        for (Index.Pack pack : new Index.Pack[] {index.delta(installed), index.full()}) {
            File file = pack == null ? null : new File(BOX, pack.plan + ".txt");
            if (file == null || !file.isFile()) continue;
            byte[] text = small(file, 8 << 20);
            if (!Hash.of(text).equals(pack.plan)) throw new Refused("damaged");
            Plan plan = new Plan(text);
            if (!plan.target.equals(index.text("system_sha256")) || plan.targetBytes != size) throw new Refused("damaged");
            if (plan.source.equals("-") || plan.source.equals(installed)) return plan;
        }
        if (index.full() == null) throw new Refused("needs_pc");
        throw new Refused("fetch_full");
    }

    /**
     * 이미지의 마지막 블록은 전체 해시가 맞고 쪽지까지 쓴 뒤에 넘긴다. 그 블록이 와야 gsid가 이미지를 완성으로 보고 다음 부팅에 걸어 둔다.
     * changed가 있으면 그 조각만 넘기고, 마지막 블록 앞에서 이미지의 표를 고친다. gsid는 표를 읽어 이미지를 연 다음에야 파이프를 읽고,
     * 그 뒤로는 열어 둔 장치에만 쓴다. 그래서 파이프가 담을 수 있는 것보다 많이 넘긴 뒤라면, 표를 고쳐도 super에 쓰는 일은 없다.
     */
    private static void stage(Plan plan, File system, String words, Changes changed) throws Exception {
        long size = plan.targetBytes, bytes = size;
        if (changed != null) {
            bytes = (long) changed.cardinality() * PIECE;
            if (changed.length() * (long) PIECE > size) bytes -= changed.length() * (long) PIECE - size;
            room(bytes);
        }
        write(NOTE, "staging" + words);
        Process gsi = new ProcessBuilder("gsi_tool", "create-partition", "--partition-name", "system", "--size", String.valueOf(bytes))
                .redirectOutput(ProcessBuilder.Redirect.INHERIT).redirectError(ProcessBuilder.Redirect.INHERIT).start();
        try (RandomAccessFile old = new RandomAccessFile(system, "r"); OutputStream pipe = gsi.getOutputStream()) {
            Held out = new Held(pipe, size, bytes, changed);
            if (changed != null && changed.data != null) {
                for (int i = changed.nextSetBit(0); i >= 0; i = changed.nextSetBit(i + 1)) {
                    byte[] piece = changed.data.get(i);  // changes가 전체 해시를 확인한 내용이다
                    if (piece == null) {  // 수를 채우려고 더한, 지금 system과 같은 조각
                        old.seek((long) i * PIECE);
                        old.readFully(piece = new byte[(int) Math.min(PIECE, size - (long) i * PIECE)]);
                    }
                    out.send(piece, 0, piece.length);
                }
            } else {
                plan.run(old, Ota::part, out);
                if (!Hash.hex(out.digest.digest()).equals(plan.target)) throw new Refused("damaged");
            }
            if (changed != null) mix(changed, size);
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

    /** 바뀐 조각은 /data의 이미지에서, 나머지는 system_a에서 읽게 표를 고친다. 아직 걸어 두기 전이라 쓰다가 끊겨도 지금 system으로 켜진다. */
    private static void mix(BitSet changed, long size) throws IOException {
        List<File> tables = tables();
        if (tables.size() != 1) throw new IOException("no lp_metadata");
        long whole = Long.parseLong(output("blockdev", "--getsize64", at("/dev/block/by-name/super").getPath()).trim());
        byte[] mixed = Table.mixed(small(tables.get(0), 1 << 20), changed, PIECE, size, inSuper(size), whole);
        write(MIXED, "");  // 이번 시험이 받아들여지면 지운다. 남아 있으면 다음에는 전체를 쓴다
        try (RandomAccessFile out = new RandomAccessFile(tables.get(0), "rw")) {  // 같은 파일에 써서 SELinux 라벨을 그대로 둔다
            out.write(mixed);
            out.setLength(mixed.length);
            out.getFD().sync();
        }
    }

    private static List<File> tables() {
        List<File> found = new ArrayList<>();
        File[] slots = DSU.listFiles();
        for (File slot : slots == null ? new File[0] : slots) if (new File(slot, "lp_metadata").isFile()) found.add(new File(slot, "lp_metadata"));
        return found;
    }

    /** 앱이 파일을 바꿀 수 있으므로, 조각은 메모리에 읽어 확인하고 그 메모리를 쓴다. */
    private static byte[] part(String hash, long size) throws IOException {
        byte[] data = small(new File(BOX, hash + ".bin"), (int) size);
        if (data.length != size || !Hash.of(data).equals(hash)) throw new Refused("damaged");
        return data;
    }

    /** size 바이트를 모두 해시하고, changed의 조각만(없으면 전부) 넘긴다. 넘길 것의 마지막 블록은 last에 남긴다. */
    private static final class Held extends OutputStream {
        final MessageDigest digest = Hash.sha256();
        final byte[] last = new byte[Plan.BLOCK];
        private final OutputStream out;
        private final BitSet changed;
        private final long size, end;
        private long at, sent;

        Held(OutputStream out, long size, long bytes, BitSet changed) {
            this.out = out;
            this.size = size;
            this.end = bytes - last.length;
            this.changed = changed;
        }

        @Override public void write(int b) { throw new UnsupportedOperationException(); }

        @Override public void write(byte[] b, int from, int n) throws IOException {
            digest.update(b, from, n);
            for (int i = 0; i < n; ) {
                int piece = (int) ((at + i) / PIECE), to = changed == null ? n : (int) Math.min(n, (piece + 1L) * PIECE - at);
                if (changed == null || changed.get(piece)) send(b, from + i, to - i);
                i = to;
            }
            progress("installing", changed == null ? 20 : 90, 100, at, at += n, size);
        }

        private void send(byte[] b, int from, int n) throws IOException {
            int pass = (int) Math.max(0, Math.min(n, end - sent));
            out.write(b, from, pass);
            if (n > pass) System.arraycopy(b, from + pass, last, (int) (sent + pass - end), n - pass);
            sent += n;
        }
    }

    // ---------------------------------------------------------------- 켜진 뒤마다: 시험을 판단하고 옮기고 치운다

    private static void boot() throws Exception {
        String[] note = text(NOTE).split(" ");
        if (note.length != 5) { state("idle"); return; }
        if (!BOOTED.exists()) { settle(note); return; }
        File image = at(MAPPER + "system_gsi");
        long size = Index.parse(note[3]);
        boolean checked = false;
        if (text(STATUS).equals("disabled")) {
            state("finishing 0");
            waitUntilHealthy();
            if (!hash(image, size, "finishing", 0, 40).equals(note[4])) throw new Refused("damaged");  // 받아들이지 않으면 guard가 다시 켜고, 옛 system으로 돌아간다
            checked = true;
            write(STATUS, "ok");  // 이때부터 전원이 끊겨도 새 system이다
        }
        if (text(STATUS).equals("ok")) {
            copy(image, size, note[4], checked);
            write(KNOWN, note[4]);
            run("gsi_tool", "wipe");  // 이미지로 켜진 동안에는 다음 부팅에 지우라는 표시만 한다
            run("sync");  // 표시가 먼저 남아야 한다. 쪽지는 그다음이다
            result(note, true);
            delete(MIXED);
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

    /**
     * system_a는 읽기 전용으로 이어져 있어, super의 같은 구간을 쓰기용으로 한 번 더 잇는다. 이미지에만 있는 조각을 옮긴다.
     * checked면 이번에 켜진 뒤 image 전체의 해시를 확인했다. system_a의 자리에서 바로 읽는 조각은 그때 확인한 것이라, 옮긴 조각만 다시 읽어 견준다.
     */
    private static void copy(File image, long size, String hash, boolean checked) throws Exception {
        int pieces = (int) ((size + PIECE - 1) / PIECE);
        BitSet moved = onlyInImage(size, pieces);
        List<String> create = new ArrayList<>(Arrays.asList("dmctl", "create", "npay_system_a"));
        long first = 0;
        for (Table.Run r : inSuper(size)) {
            create.addAll(Arrays.asList("linear", String.valueOf(first), String.valueOf(r.count), "/dev/block/by-name/super", String.valueOf(r.start)));
            first += r.count;
        }
        output("dmctl", "delete", "npay_system_a");  // 이번에 켜진 뒤 이 프로그램이 도중에 죽었으면 남아 있다
        run(create.toArray(new String[0]));
        String target = output("dmctl", "getpath", "npay_system_a").trim();
        for (int i = 0; i < 50 && !new File(target).exists(); i++) Thread.sleep(100);  // 장치 파일은 ueventd가 만든다
        try (RandomAccessFile from = new RandomAccessFile(image, "r"); RandomAccessFile to = new RandomAccessFile(target, "rw")) {
            each(moved, from, to, size, 40, 80, (at, a, n, same) -> {
                if (same) return;
                to.seek(at);
                to.write(a, 0, n);
            });
            to.getFD().sync();
        } finally {
            run("blockdev", "--flushbufs", target);
            run("dmctl", "delete", "npay_system_a");
        }
        Files.write(at("/proc/sys/vm/drop_caches").toPath(), "3".getBytes(StandardCharsets.US_ASCII));  // 메모리가 아니라 저장장치에서 읽어 확인한다
        File system = at(MAPPER + "system_a");
        if (!checked || moved.cardinality() * 2 > pieces) {
            if (!hash(system, size, "finishing", 80, 100).equals(hash)) throw new IOException("system_a differs");
            return;
        }
        try (RandomAccessFile from = new RandomAccessFile(image, "r"); RandomAccessFile to = new RandomAccessFile(system, "r")) {
            each(moved, from, to, size, 80, 100, (at, a, n, same) -> { if (!same) throw new IOException("system_a differs"); });
        }
    }

    private interface Piece { void take(long at, byte[] data, int n, boolean same) throws IOException; }

    /** which의 조각마다 from의 내용과, to의 내용이 그것과 같은지를 알린다. */
    private static void each(BitSet which, RandomAccessFile from, RandomAccessFile to, long size, int start, int end, Piece out) throws IOException {
        byte[] a = new byte[PIECE], b = new byte[PIECE];
        int done = 0, all = which.cardinality();
        for (int i = which.nextSetBit(0); i >= 0; i = which.nextSetBit(i + 1)) {
            long at = (long) i * PIECE;
            int n = (int) Math.min(PIECE, size - at);
            from.seek(at);
            from.readFully(a, 0, n);
            to.seek(at);
            to.readFully(b, 0, n);
            out.take(at, a, n, Arrays.equals(a, 0, n, b, 0, n));
            progress("finishing", start, end, done, ++done, all);
        }
    }

    /** 지금 켜진 이미지가 system_a의 제자리에서 읽지 않는 조각. 알 수 없으면 전부다. */
    private static BitSet onlyInImage(long size, int pieces) throws IOException {
        BitSet found = new BitSet();
        List<Table.Run> mine = inSuper(size), now = linear("system_gsi");
        long at = 0, end = size / 512, i = 0, j = 0;  // i와 j는 구간 안에서 지난 섹터
        for (int m = 0, n = 0; at < end; ) {
            if (n == now.size()) {
                found.set(0, pieces);
                return found;
            }
            Table.Run a = mine.get(m), b = now.get(n);
            long take = Math.min(end - at, Math.min(a.count - i, b.count - j));
            if (b.device != 1 || b.start + j != a.start + i) found.set((int) (at * 512 / PIECE), (int) (((at + take) * 512 - 1) / PIECE) + 1);
            at += take;
            if ((i += take) == a.count) { m++; i = 0; }
            if ((j += take) == b.count) { n++; j = 0; }
        }
        return found;
    }

    /** super에서 system_a가 차지한 구간. 첫 섹터부터 차례로다. size보다 작으면 안 된다. */
    private static List<Table.Run> inSuper(long size) throws IOException {
        List<Table.Run> found = linear("system_a");
        long sectors = 0;
        for (Table.Run r : found) {
            if (r.device != 1) throw new IOException("system_a is not in super");
            sectors += r.count;
        }
        if (sectors * 512 < size) throw new IOException("system_a is too small");
        return found;
    }

    /** 장치가 이어 붙인 구간. device는 super면 1, 아니면 0이다. 빈틈이 있으면 그 앞까지만 돌려준다. */
    private static List<Table.Run> linear(String name) throws IOException {
        List<Table.Run> found = new ArrayList<>();
        Matcher m = Pattern.compile("(?m)^(\\d+)-(\\d+): linear, (\\d+:\\d+) (\\d+)$").matcher(output("dmctl", "table", name));
        for (long end = 0; m.find() && Long.parseLong(m.group(1)) == end; end = Long.parseLong(m.group(2))) {
            File device = at("/sys/dev/block/" + m.group(3) + "/uevent");
            found.add(new Table.Run(Long.parseLong(m.group(2)) - end, text(device).contains("\nPARTNAME=super\n") ? 1 : 0, Long.parseLong(m.group(4))));
        }
        return found;
    }

    // ---------------------------------------------------------------- 작은 것들

    private static File at(String path) { return new File(ROOT + path); }

    /** 이미지와 쪽지를 지운다. 이미지가 없으면 gsi_tool이 오류를 내지만 괜찮다. 고친 표가 남으면 gsid가 다음 이미지에 이어 쓰므로 함께 지운다. */
    private static void undo() throws IOException {
        output("gsi_tool", "wipe");
        if (!STATUS.exists()) for (File table : tables()) delete(table);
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
