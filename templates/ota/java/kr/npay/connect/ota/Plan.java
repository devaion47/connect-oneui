package kr.npay.connect.ota;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.zip.InflaterInputStream;

/** 계획(plans/<sha256>.txt): 새 system을 첫 바이트부터 끝까지 만드는 명령 줄. ota_format.py의 read_plan과 같은 규칙이다. */
public final class Plan {
    static final int BLOCK = 4096, OP_BLOCKS = 256, PART_LIMIT = 24 << 20;

    interface Parts { byte[] read(String hash, long size) throws IOException; }

    public final Map<String, Long> parts = new LinkedHashMap<>();  // {조각의 SHA-256: 크기}
    final String source, target;
    final long targetBytes;
    private final List<String> names = new ArrayList<>();  // 조각 번호 순서. 내용이 같은 조각은 이름도 같다
    private final List<String[]> ops = new ArrayList<>();

    public Plan(byte[] data) throws Refused {
        String[] lines = new String(data, StandardCharsets.US_ASCII).split("\n");
        check(lines.length > 3 && lines[0].equals("npay-ota-plan 1"));
        String[] from = lines[1].split(" "), to = lines[2].split(" ");
        check(from.length == 3 && from[0].equals("source") && (from[2].equals("-") || Index.isHash(from[2])));
        check(to.length == 3 && to[0].equals("target") && Index.isHash(to[2]));
        source = from[2];
        target = to[2];
        targetBytes = Index.parse(to[1]);
        long sourceBytes = Index.parse(from[1]), at = 0;
        for (int i = 3; i < lines.length; i++) {
            String[] w = lines[i].split(" ");
            if (w[0].equals("part")) {
                check(ops.isEmpty() && w.length == 3 && Index.isHash(w[2]) && Index.parse(w[1]) <= PART_LIMIT);
                names.add(w[2]);
                parts.put(w[2], Index.parse(w[1]));
                continue;
            }
            check(w.length == (w[0].equals("keep") || w[0].equals("zero") ? 3 : w[0].equals("copy") ? 4 : w[0].equals("data") ? 7 : -1));
            long first = Index.parse(w[1]), n = Index.parse(w[2]);
            check(first == at && n > 0 && n <= targetBytes / BLOCK - at);
            at += n;
            if (w[0].equals("keep")) check(at <= sourceBytes / BLOCK);
            if (w[0].equals("copy")) check(Index.parse(w[3]) + n <= sourceBytes / BLOCK);
            if (w[0].equals("data")) {
                long part = Index.parse(w[3]), offset = Index.parse(w[4]), length = Index.parse(w[5]);
                check(part < names.size() && n <= OP_BLOCKS && length > 0 && length <= n * BLOCK && offset + length <= parts.get(names.get((int) part)));
                check(w[6].equals("zlib") || w[6].equals("patch") || w[6].equals("raw") && length == n * BLOCK);
            }
            ops.add(w);
        }
        check(at * BLOCK == targetBytes);
    }

    private static void check(boolean ok) throws Refused { if (!ok) throw new Refused("damaged"); }

    /** 옛 system에 없는 바이트만 든 조각: 새 바이트의 길이와 내용, 베낄 길이와 옛 system에서의 자리를 번갈아 읽는다. */
    private static void patch(InputStream in, RandomAccessFile old, byte[] buffer, int size) throws IOException {
        for (int at = 0; at < size; ) {
            int before = at;
            long fresh = number(in);
            check(fresh <= size - at && in.readNBytes(buffer, at, (int) fresh) == fresh);
            at += (int) fresh;
            long count = number(in), place = number(in);
            check(count <= size - at && place <= old.length() - count);
            old.seek(place);
            old.readFully(buffer, at, (int) count);
            at += (int) count;
            check(at > before);
        }
        check(in.read() < 0);
    }

    private static long number(InputStream in) throws IOException {
        long value = 0;
        for (int shift = 0; shift < 63; shift += 7) {
            int b = in.read();
            check(b >= 0);
            value |= (long) (b & 127) << shift;
            if (b < 128) return value;
        }
        throw new Refused("damaged");
    }

    /** 새 system을 차례로 out에 쓴다. 조각과 전체의 해시는 부르는 쪽이 확인한다. */
    void run(RandomAccessFile old, Parts files, OutputStream out) throws IOException {
        byte[] buffer = new byte[OP_BLOCKS * BLOCK], part = null;
        int loaded = -1;
        for (String[] w : ops) {
            long left = Long.parseLong(w[2]) * BLOCK;
            if (w[0].equals("data")) {
                int p = Integer.parseInt(w[3]), size = (int) left;
                if (p != loaded) {
                    part = files.read(names.get(p), parts.get(names.get(p)));
                    loaded = p;
                }
                InputStream in = new ByteArrayInputStream(part, Integer.parseInt(w[4]), Integer.parseInt(w[5]));
                if (!w[6].equals("raw")) in = new InflaterInputStream(in);
                if (w[6].equals("patch")) {
                    patch(in, old, buffer, size);
                    out.write(buffer, 0, size);
                    continue;
                }
                check(in.readNBytes(buffer, 0, size) == size && in.read() < 0);
                out.write(buffer, 0, size);
                continue;
            }
            boolean zero = w[0].equals("zero");
            if (zero) Arrays.fill(buffer, (byte) 0);
            else old.seek(Long.parseLong(w[w[0].equals("copy") ? 3 : 1]) * BLOCK);
            for (int n; left > 0; left -= n) {
                n = (int) Math.min(left, buffer.length);
                if (!zero) old.readFully(buffer, 0, n);
                out.write(buffer, 0, n);
            }
        }
    }
}
