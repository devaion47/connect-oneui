"""scripts/f2fs.py의 호스트 테스트. 리더가 보는 구조만 갖춘 작은 F2FS 이미지를 손으로 만들어 읽는다.

Android platform-tools에는 빈 이미지를 만드는 make_f2fs만 있고 파일을 넣는 sload_f2fs는 없다. 구조의 자리는 삼성 펌웨어의
userdata와 실제 단말의 metadata를 읽어 대조했다. 이미지를 만드는 함수는 다른 테스트에서도 가져다 쓴다.
"""
import io
import itertools
import random
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
from f2fs import F2fs  # noqa: E402
from odin import FirmwareError, Store  # noqa: E402

BLOCK, PER_NODE = 4096, 1018  # 간접 노드 하나에 블록 번호 1018개가 든다
# 블록 번호. 체크포인트와 NAT는 두 벌이 512블록 간격으로 놓인다. ROOT는 루트 폴더의 노드 번호다
CHECKPOINT, NAT, MAIN, ROOT = 2, 1026, 2050, 3
VERSION = 0x5A5A5A5B
DIR, FILE = 0o040755, 0o100644
INLINE_XATTR, INLINE_DATA, INLINE_DENTRY, EXTRA_ATTR = 0x01, 0x02, 0x04, 0x20
COMPRESSED = 0x4
ENCRYPTED = 0x04  # i_advise
FLEXIBLE_XATTR = 0x40  # 슈퍼블록의 feature
UMOUNT, COMPACT, FASTBOOT, LARGE_NAT = 0x01, 0x04, 0x20, 0x400  # 체크포인트의 flags


def noise(size, seed=0):
    """늘 같은 임의 내용. 블록이 뒤바뀌면 값이 달라진다."""
    return random.Random(seed).randbytes(size)


def inode(mode, size=0, blocks=(), nids=(), inline=0, flags=0, extra=0, xattr=0, advise=0, inside=b""):
    """아이노드의 본문. blocks는 데이터 블록 번호들, nids는 간접 노드 번호들(둘은 한 층, 둘은 두 층, 하나는 세 층)이다.
    inside는 블록 대신 아이노드 안에 두는 내용이다(첫 블록 번호 자리는 비워 둔다)."""
    raw = bytearray(BLOCK - 24)
    struct.pack_into("<HBB", raw, 0, mode, advise, inline)
    struct.pack_into("<Q", raw, 16, size)
    struct.pack_into("<I", raw, 80, flags)
    struct.pack_into("<HH", raw, 360, extra, xattr)
    struct.pack_into(f"<{len(blocks)}I", raw, 360 + extra, *blocks)
    raw[364 + extra:364 + extra + len(inside)] = inside
    struct.pack_into(f"<{len(nids)}I", raw, 4052, *nids)
    return bytes(raw)


def node(body, nid):
    """노드 블록 하나. 꼬리의 첫 값이 노드 번호다."""
    return body.ljust(BLOCK - 24, b"\0") + struct.pack("<IIIQI", nid, nid, 0, VERSION, 0)


def pointers(numbers):
    """블록 번호나 노드 번호를 담은 간접 노드의 본문."""
    return struct.pack(f"<{len(numbers)}I", *numbers)


def dentries(entries, length=BLOCK):
    """폴더 내용 한 벌(length바이트). 이름은 8바이트 칸에 이어 놓고, 지운 이름처럼 쓰지 않는 칸도 하나 남긴다."""
    slots = length * 8 // 153
    table, rows = bytearray(length), length - 19 * slots
    rest = iter([(b"deleted", 77, False), *((name, nid, True) for name, nid in entries)])
    slot = 0
    for name, nid, used in rest:
        step = -(-len(name) // 8)
        for i in range(slot, slot + step):
            table[i // 8] |= used << i % 8
        struct.pack_into("<IIH", table, rows + 11 * slot, 0, nid, len(name))
        at = rows + 11 * slots + 8 * slot
        table[at:at + len(name)] = name
        slot += step
    assert slot <= slots
    return bytes(table)


def checkpoint(version=VERSION, flags=UMOUNT | COMPACT, second=(), moved=(), payload=0, whole=True):
    """체크포인트 한 벌의 블록들. second는 둘째 사본을 쓰는 NAT 블록들, moved는 아직 NAT에 옮기지 않은 {노드: 블록}이다."""
    sit_bytes, summaries = 64, 7 if flags & (UMOUNT | FASTBOOT) else 4
    total = 3 if flags & COMPACT else 1 + summaries
    head = bytearray(BLOCK)
    struct.pack_into("<Q", head, 0, version)
    struct.pack_into("<3I", head, 132, flags, total, 1)
    struct.pack_into("<2I", head, 156, sit_bytes, 64)
    bitmap = 196 if flags & LARGE_NAT else 192 if payload else 192 + sit_bytes
    if bitmap == 192 + sit_bytes:
        head[192:bitmap] = b"\xff" * sit_bytes  # SIT의 표시를 NAT의 것으로 읽으면 안 된다
    for block in second:
        head[bitmap + block // 8] |= 0x80 >> block % 8
    journal = struct.pack("<H", len(moved)) + b"".join(struct.pack("<IBII", nid, 0, nid, at) for nid, at in dict(moved).items())
    blocks = [bytes(head)] + [bytes(BLOCK)] * (total - 2) + [struct.pack("<Q", version if whole else version - 1).ljust(BLOCK, b"\0")]
    place, at = (1, 0) if flags & COMPACT else (total - summaries, 3584)
    blocks[place] = (bytes(at) + journal).ljust(BLOCK, b"\0")
    return blocks


def volume(main, packs=None, nat=None, payload=0, feature=FLEXIBLE_XATTR):
    """main(블록들)이 MAIN번 블록부터 이어지는 이미지. NAT는 main에 든 노드 블록의 꼬리를 보고 적고(같은 노드가 둘이면 뒤의 것),
    nat로 {(사본, 노드): 블록}을 따로 줄 수 있다. packs는 두 체크포인트다."""
    raw = bytearray(MAIN * BLOCK)
    raw[1024:1028] = b"\x10\x20\xf5\xf2"
    struct.pack_into("<IIII", raw, 1024 + 8, 9, 3, 12, 9)  # 섹터, 블록, 세그먼트 크기의 로그값
    struct.pack_into("<6I", raw, 1024 + 76, CHECKPOINT, 0, NAT, 0, MAIN, ROOT)
    struct.pack_into("<I", raw, 1024 + 1664, payload)
    struct.pack_into("<I", raw, 1024 + 2180, feature)
    for i, pack in enumerate(packs or (checkpoint(), [])):
        for j, block in enumerate(pack):
            at = (CHECKPOINT + 512 * i + j) * BLOCK
            raw[at:at + BLOCK] = block
    if nat is None:
        nat = {(0, struct.unpack_from("<I", block, BLOCK - 24)[0]): MAIN + i for i, block in enumerate(main)}
    for (copy, nid), block in nat.items():
        if nid < 455 * 512:
            struct.pack_into("<BII", raw, (NAT + 512 * copy + nid // 455) * BLOCK + nid % 455 * 9, 0, nid, block)
    return bytes(raw) + b"".join(main)


def f2fs_image(files, direct=923, inline=0, feature=FLEXIBLE_XATTR, inside=False, **layout):
    """{경로: 내용}이 든 이미지. 폴더는 경로를 보고 만들고, 0뿐인 블록은 쓰지 않고 구멍으로 둔다.

    direct는 아이노드에 바로 적는 블록 번호의 수이고, layout은 inode()의 extra, xattr다. inside면 짧은 파일과 폴더를
    아이노드 안에 둔다(단말의 metadata가 그렇다)."""
    main, free = [], itertools.count(ROOT + 1)
    tree = {}

    def put(block):
        main.append(block)
        return MAIN + len(main) - 1

    def indirect(rows, depth):
        """블록 번호들(rows)을 가리키는 노드를 쓰고 그 번호를 돌려준다. 모두 구멍이면 쓰지 않고 0이다."""
        if not any(rows):
            return 0
        if depth:
            rows = [indirect(rows[i:i + PER_NODE], 0) for i in range(0, len(rows), PER_NODE)]
        nid = next(free)
        put(node(pointers(rows), nid))
        return nid

    def add(mode, content, nid, limit):
        if inside and len(content) <= limit:
            flag = INLINE_DENTRY if mode == DIR else INLINE_DATA
            put(node(inode(mode, len(content), inline=inline | flag, inside=content, **layout), nid))
            return
        blocks = [content[at:at + BLOCK].ljust(BLOCK, b"\0") for at in range(0, len(content), BLOCK)]
        rows = [put(block) if block.strip(b"\0") else 0 for block in blocks]
        second = direct + PER_NODE
        third = second + PER_NODE
        children = indirect(rows[direct:second], 0), indirect(rows[second:third], 0), indirect(rows[third:], 1)
        put(node(inode(mode, len(content), rows[:direct], children, inline=inline, **layout), nid))

    for path, content in files.items():
        *folders, name = path.strip("/").split("/")
        parent = tree
        for part in folders:
            parent = parent.setdefault(part, {})
        parent[name] = content
    room = 4 * (direct - 1)

    def write(folder, nid, parent):
        entries = [(b".", nid), (b"..", parent)]
        for name, content in folder.items():
            child = next(free)
            entries.append((name.encode(), child))
            if isinstance(content, dict):
                write(content, child, nid)
            else:
                add(FILE, content, child, room)
        add(DIR, dentries(entries, room if inside else BLOCK), nid, room)

    write(tree, ROOT, ROOT)
    return volume(main, feature=feature)


def paths(fs, folder=""):
    out = []
    for name in fs.listdir(folder):
        out.append(f"{folder}/{name}")
        try:
            out += paths(fs, out[-1])
        except FirmwareError:  # 폴더가 아니다
            pass
    return out


class F2fsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.count = itertools.count()

    def mount(self, image, step=BLOCK):
        """이미지를 연다. 블록이 step바이트인 sparse 이미지에서 읽은 것처럼 Store에는 빈 블록이 없다."""
        store = Store(self.folder / str(next(self.count)))
        self.addCleanup(store.close)  # Windows는 열어 둔 파일이 있는 폴더를 지우지 못한다
        for at in range(0, len(image), step):
            if image[at:at + step].strip(b"\0"):
                store.add(at, image[at:at + step])
        return F2fs(store)

    def test_names_and_contents(self):
        """블록 크기의 배수인 파일, 빈 파일, 뒤가 모두 구멍이라 간접 노드가 없는 파일, 여러 칸을 쓰는 긴 이름도 그대로 읽는다."""
        files = {"/small.bin": noise(5 * BLOCK + 123), "/apps/exact.bin": noise(2 * BLOCK, 1), "/apps/empty": b"",
                 "/apps/한글 폴더/hole": b"x" + bytes((923 + 5 * PER_NODE + 1) * BLOCK), "/apps/" + "긴" * 85: b"long"}
        fs = self.mount(f2fs_image(files))
        self.assertEqual(sorted(paths(fs)), sorted([*files, "/apps", "/apps/한글 폴더"]))
        for path, content in files.items():
            with fs.open(path) as f:
                self.assertEqual(f.read(), content, path)

    def test_short_files_and_folders_inside_the_inode(self):
        """단말의 metadata는 폴더와 짧은 파일을 아이노드 안에 둔다. 추가 속성과 xattr가 차지하는 만큼 자리가 준다."""
        files = {"/npay-log/current/short.txt": b"kernel\n", "/npay-log/current/empty": b"", "/npay-log/long.txt": noise(3 * BLOCK)}
        for direct, inline, extra, xattr, feature in ((914, EXTRA_ATTR, 36, 0, FLEXIBLE_XATTR), (873, 0, 0, 0, 0),
                                                      (864, EXTRA_ATTR | INLINE_XATTR, 36, 50, FLEXIBLE_XATTR),
                                                      (864, EXTRA_ATTR | INLINE_XATTR, 36, 0, 0)):
            with self.subTest(direct=direct, feature=feature):
                fs = self.mount(f2fs_image(files, direct, inline=inline, extra=extra, xattr=xattr, feature=feature, inside=True))
                self.assertEqual(fs.listdir("/npay-log/current"), ["empty", "short.txt"])
                for path, content in files.items():
                    self.assertEqual(fs.open(path).read(), content, path)

    def test_sparse_blocks_smaller_than_a_page(self):
        """sparse 이미지의 블록이 4096바이트보다 작으면 노드 블록의 앞이나 가운데가 비어 있을 수 있다."""
        content = noise(2 * BLOCK + 9)
        for step in (512, 1024):
            with self.mount(f2fs_image({"/apps/file": content}), step).open("/apps/file") as f:
                self.assertEqual(f.read(), content, step)

    def test_blocks_behind_indirect_nodes(self):
        """직접, 한 층, 두 층 노드가 바뀌는 자리의 앞뒤 블록에만 내용이 있는 파일. 나머지는 구멍이라 0으로 읽힌다."""
        first, second, third = 923, 923 + PER_NODE, 923 + 2 * PER_NODE
        edges = [0, first - 1, first, second - 1, second, third - 1, third, third + PER_NODE, third + PER_NODE + 2]
        content = bytearray(edges[-1] * BLOCK + 100)
        for i in edges:
            content[i * BLOCK:(i + 1) * BLOCK] = noise(min(BLOCK, len(content) - i * BLOCK), i)
        with self.mount(f2fs_image({"/big": bytes(content)})).open("/big") as f:
            self.assertEqual(f.read(), content)
            raw = f.raw  # 버퍼가 가리지 않게 여기서 옮겨 다니며 블록 경계에 걸친 구간을 읽는다
            for i in edges:
                for start, n in ((i * BLOCK, 10), ((i + 1) * BLOCK - 5, 3 * BLOCK), (max(0, i - 3) * BLOCK + 7, 5 * BLOCK)):
                    self.assertEqual((raw.seek(start), raw.read(n)), (start, content[start:start + n]), (i, n))
            for offset, whence, start in ((8, io.SEEK_SET, 8), (first * BLOCK, io.SEEK_CUR, first * BLOCK + 9),
                                          (-7, io.SEEK_END, len(content) - 7), (5, io.SEEK_END, len(content) + 5)):
                self.assertEqual((raw.seek(offset, whence), raw.read(1)), (start, content[start:start + 1]))

    def test_extra_attributes_move_the_block_numbers(self):
        """추가 속성은 블록 번호의 시작을 뒤로 밀고, 아이노드 안의 xattr는 그 끝을 앞당긴다."""
        for direct, inline, extra, xattr, feature in ((873, INLINE_XATTR, 0, 0, 0), (914, EXTRA_ATTR, 36, 0, FLEXIBLE_XATTR),
                                                      (864, EXTRA_ATTR | INLINE_XATTR, 36, 0, 0),
                                                      (897, EXTRA_ATTR | INLINE_XATTR, 24, 20, FLEXIBLE_XATTR)):
            with self.subTest(direct):
                content = bytes((direct - 1) * BLOCK) + noise(2 * BLOCK)
                image = f2fs_image({"/file": content}, direct, inline=inline, extra=extra, xattr=xattr, feature=feature)
                with self.mount(image).open("/file") as f:
                    self.assertEqual(f.read(), content)

    def test_only_the_last_whole_checkpoint_counts(self):
        """고쳐 쓴 노드의 옛 사본은 자리와 상관없이 쓰지 않는다. 쓰다 만 체크포인트는 버리고 그 앞의 것을 쓴다."""
        def file(block):
            return node(inode(FILE, BLOCK, [MAIN + block]), 4)

        main = [node(inode(DIR, BLOCK, [MAIN + 1]), ROOT), dentries([(b"file", 4)]), noise(BLOCK), noise(BLOCK, 1), noise(BLOCK, 2),
                file(2), file(3), file(4)]
        nat = {(0, ROOT): MAIN, (1, ROOT): MAIN, (0, 4): MAIN + 5, (1, 4): MAIN + 6}
        first, second, journal = main[2], main[3], main[4]
        for name, packs, want in (
                ("첫째 NAT", (checkpoint(), []), first),
                ("둘째 NAT", (checkpoint(second=[0]), []), second),
                ("NAT보다 새 변경", (checkpoint(second=[0], moved={4: MAIN + 7}), []), journal),
                ("뒤의 체크포인트가 새것", (checkpoint(VERSION), checkpoint(VERSION + 1, second=[0])), second),
                ("앞의 체크포인트가 새것", (checkpoint(VERSION + 1), checkpoint(VERSION, second=[0])), first),
                ("새것을 쓰다가 멈춤", (checkpoint(VERSION), checkpoint(VERSION + 1, second=[0], whole=False)), first)):
            with self.subTest(name):
                self.assertEqual(self.mount(volume(main, packs, nat)).open("/file").read(), want)
        with self.assertRaises(FirmwareError):
            self.mount(volume(main, (checkpoint(whole=False), []), nat))

    def test_checkpoint_layouts(self):
        """변경 목록은 압축한 요약의 처음이나 첫 요약 블록의 뒤에 있고, NAT 표시의 자리도 포맷 때의 옵션에 따라 다르다."""
        main = [node(inode(DIR, BLOCK, [MAIN + 1]), ROOT), dentries([(b"file", 460)]), noise(BLOCK), noise(BLOCK, 1),
                node(inode(FILE, BLOCK, [MAIN + 2]), 460), node(inode(FILE, BLOCK, [MAIN + 3]), 460)]
        nat = {(0, ROOT): MAIN, (0, 460): MAIN + 4, (1, 460): MAIN + 5}  # 460은 둘째 NAT 블록에 있다
        for flags, payload in ((0, 0), (UMOUNT, 0), (FASTBOOT, 0), (COMPACT, 0), (COMPACT, 1), (LARGE_NAT, 0), (LARGE_NAT | COMPACT, 1)):
            with self.subTest(flags=flags, payload=payload):
                pack = checkpoint(flags=flags, second=[1], payload=payload)
                self.assertEqual(self.mount(volume(main, (pack, []), nat, payload)).open("/file").read(), main[3])
                pack = checkpoint(flags=flags, second=[1], payload=payload, moved={460: MAIN + 4})
                self.assertEqual(self.mount(volume(main, (pack, []), nat, payload)).open("/file").read(), main[2])

    def test_space_kept_for_a_file_reads_as_zero(self):
        """자리만 잡아 두고 아직 쓰지 않은 블록이 있는 파일."""
        main = [node(inode(DIR, BLOCK, [MAIN + 1]), ROOT), dentries([(b"file", 4)]), noise(BLOCK),
                node(inode(FILE, 2 * BLOCK, [0xFFFFFFFF, MAIN + 2]), 4)]
        self.assertEqual(self.mount(volume(main)).open("/file").read(), bytes(BLOCK) + main[2])

    def test_unknown_files_are_refused(self):
        """내용이 다른 꼴로 저장됐거나 노드를 찾지 못하면 틀린 내용을 주지 않고 멈춘다."""
        names = [b"compressed", b"encrypted", b"lost-inode", b"lost-node", b"folder"]
        main = [node(inode(DIR, BLOCK, [MAIN + 1]), ROOT), dentries([(name, 4 + i) for i, name in enumerate(names)]),
                node(inode(FILE, 5, flags=COMPRESSED), 4), node(inode(FILE, 5, advise=ENCRYPTED), 5),
                node(inode(FILE, 924 * BLOCK, nids=[99]), 7), node(inode(DIR, BLOCK), 8)]
        fs = self.mount(volume(main))
        for path in ("/compressed", "/encrypted", "/lost-inode", "/lost-node", "/folder", "/missing", "/folder/missing"):
            with self.subTest(path), self.assertRaises(FirmwareError):
                fs.open(path)
        for path in ("/missing", "/compressed"):
            with self.subTest(path), self.assertRaises(FirmwareError):
                fs.listdir(path)
        with self.assertRaises(FirmwareError):
            self.mount(noise(BLOCK))

    def test_zip_inside(self):
        """import_firmware.py는 userdata에 든 zip을 풀지 않고 여기서 바로 연다."""
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as z:
            z.writestr("A/A.apk", noise(3 * BLOCK))
            z.writestr("B/B.apk", noise(BLOCK, 1))
        fs = self.mount(f2fs_image({"/backup/apps.zip": packed.getvalue()}))
        with fs.open("/backup/apps.zip") as f, zipfile.ZipFile(f) as z:
            self.assertEqual(z.namelist(), ["A/A.apk", "B/B.apk"])
            self.assertEqual(z.read("B/B.apk"), noise(BLOCK, 1))
            self.assertEqual(z.read("A/A.apk"), noise(3 * BLOCK))


if __name__ == "__main__":
    unittest.main()
