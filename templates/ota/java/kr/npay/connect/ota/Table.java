package kr.npay.connect.ota;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.BitSet;
import java.util.List;

/**
 * gsid가 이미지의 자리를 적어 둔 표(lp_metadata, liblp 형식). 순정 첫 단계 init은 이 표대로 새 system을 잇는다.
 * gsid의 표는 이미지 전체가 /data에 있다고 적는다. mixed는 바뀐 조각만 /data에서 읽고 나머지는 지금 system_a의 자리에서 읽게 고친다.
 * 검사는 liblp의 reader.cpp를 따른다. 아는 모양이 아니면 고치지 않는다.
 */
final class Table {
    private static final int SECTOR = 512, GEOMETRY = 4096, ENTRY = 24, DEVICE = 64;
    /** 표의 한 줄(24바이트)이 최대 이만큼이다. gsid의 표는 256KB까지다. */
    static final int RUNS = 1000;

    /** 이어진 구간 하나. 모두 섹터(512바이트)로 센다. */
    static final class Run {
        final long count, start;
        final int device;
        Run(long count, int device, long start) { this.count = count; this.device = device; this.start = start; }
    }

    private Table() {}

    /**
     * data는 gsid가 쓴 표, changed는 바뀐 조각의 번호, piece는 조각의 크기, size는 새 system의 크기다.
     * base는 super에 있는 system_a의 구간을 첫 바이트부터 차례로 적은 것이고, superBytes는 super의 크기다.
     */
    static byte[] mixed(byte[] data, BitSet changed, int piece, long size, List<Run> base, long superBytes) throws IOException {
        ByteBuffer in = little(data);
        check(data.length > GEOMETRY + 128 && in.getInt(0) == 0x616c4467 && in.getInt(4) == 52);
        int limit = in.getInt(40), at = GEOMETRY, headerSize = in.getInt(at + 8), tablesSize = in.getInt(at + 44), tables = at + headerSize;
        check(in.getInt(at) == 0x414c5030 && in.getShort(at + 4) == 10 && (headerSize == 128 || headerSize == 256));
        check(tablesSize > 0 && tablesSize <= limit && tables + tablesSize <= data.length);
        byte[] header = Arrays.copyOfRange(data, at, tables), sum = Arrays.copyOfRange(header, 12, 44);
        Arrays.fill(header, 12, 44, (byte) 0);
        check(Arrays.equals(sum, sha(header, 0, header.length)));
        check(Arrays.equals(Arrays.copyOfRange(header, 48, 80), sha(data, tables, tablesSize)));
        int[] offset = new int[4], count = new int[4], width = {52, ENTRY, 48, DEVICE};  // partitions, extents, groups, block_devices
        for (int i = 0; i < 4; i++) {
            offset[i] = in.getInt(at + 80 + 12 * i);
            count[i] = in.getInt(at + 84 + 12 * i);
            check(in.getInt(at + 88 + 12 * i) == width[i] && offset[i] >= 0 && count[i] > 0 && offset[i] + (long) count[i] * width[i] <= tablesSize);
        }
        int partition = tables + offset[0];
        check(count[0] == 1 && new String(data, partition, 36, StandardCharsets.US_ASCII).trim().equals("system_gsi"));
        check(in.getInt(partition + 40) == 0 && in.getInt(partition + 44) == count[1]);

        List<Run> image = new ArrayList<>();
        long held = 0;
        for (int i = 0; i < count[1]; i++) {
            int e = tables + offset[1] + i * ENTRY;
            check(in.getLong(e) > 0 && in.getInt(e + 8) == 0 && in.getInt(e + 20) == 0);  // linear, 첫 장치(/data의 파티션)
            image.add(new Run(in.getLong(e), 0, in.getLong(e + 12)));
            held += in.getLong(e);
        }
        List<Run> runs = new ArrayList<>();
        long used = 0;
        for (long from = 0; from < size; ) {
            int first = (int) (from / piece), last = changed.get(first) ? changed.nextClearBit(first) : changed.nextSetBit(first);
            long to = last < 0 ? size : Math.min(size, (long) last * piece), n = (to - from) / SECTOR;
            if (changed.get(first)) {
                cut(image, used, n, runs);
                used += n;
            } else {
                cut(base, from / SECTOR, n, runs);
            }
            from = to;
        }
        check(used == held && runs.size() <= RUNS);

        ByteBuffer out = little(new byte[52 + runs.size() * ENTRY + count[2] * 48 + 2 * DEVICE]);
        out.put(data, partition, 44).putInt(runs.size()).put(data, partition + 48, 4);
        for (Run r : runs) out.putLong(r.count).putInt(0).putLong(r.start).putInt(r.device);
        out.put(data, tables + offset[2], count[2] * 48);
        out.put(data, tables + offset[3], DEVICE);
        out.putLong(2048).putInt(1 << 20).putInt(0).putLong(superBytes).put(Arrays.copyOf("super".getBytes(StandardCharsets.US_ASCII), 36)).putInt(0);
        byte[] body = out.array();
        check(body.length <= limit);
        ByteBuffer h = little(header);
        h.putInt(44, body.length);
        int place = 0, number[] = {1, runs.size(), count[2], 2};
        for (int i = 0; i < 4; place += number[i] * width[i], i++) h.putInt(80 + 12 * i, place).putInt(84 + 12 * i, number[i]);
        System.arraycopy(sha(body, 0, body.length), 0, header, 48, 32);
        System.arraycopy(sha(header, 0, header.length), 0, header, 12, 32);
        return little(new byte[tables + body.length]).put(data, 0, GEOMETRY).put(header).put(body).array();
    }

    /** list를 이어 붙인 것에서 skip 다음의 n 섹터를 to에 더한다. */
    private static void cut(List<Run> list, long skip, long n, List<Run> to) throws IOException {
        for (Run r : list) {
            if (n == 0) return;
            if (skip >= r.count) { skip -= r.count; continue; }
            long take = Math.min(n, r.count - skip);
            to.add(new Run(take, r.device, r.start + skip));
            skip = 0;
            n -= take;
        }
        check(n == 0);
    }

    private static byte[] sha(byte[] data, int from, int n) {
        java.security.MessageDigest d = Hash.sha256();
        d.update(data, from, n);
        return d.digest();
    }

    private static ByteBuffer little(byte[] b) { return ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN); }

    private static void check(boolean ok) throws IOException { if (!ok) throw new IOException("unexpected lp_metadata"); }
}
