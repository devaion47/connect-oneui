"""scripts/erofs.py의 호스트 테스트. mkfs.erofs가 없어도 되게 작은 EROFS 이미지를 손으로 만들어 읽는다.

make_erofs는 리눅스 커널의 erofs_fs.h에 적힌 구조를 그대로 쓴다. 리더가 쓰지 않는 칸에는 0이 아닌 값을 넣어 엉뚱한
칸을 읽으면 드러나게 한다. 다른 테스트도 make_erofs와 folder, file, link를 불러 쓴다.
"""
import random
import stat
import struct
import sys
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
import erofs  # noqa: E402
from odin import FirmwareError  # noqa: E402

SUPER, CHUNKED_FILE, SECURITY = 1024, 0x4, 6
PLAIN, INLINE, CHUNKS = 0, 2, 4  # 내용의 배치
NOWHERE = 0xFFFFFFFF  # 빈 구간이거나 블록이 없는 파일
KINDS = {stat.S_IFREG: 1, stat.S_IFDIR: 2, stat.S_IFLNK: 7}
LABEL = {"selinux": b"u:object_r:system_file:s0\0"}
CAPABILITY = {"capability": struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0)}


@dataclass(eq=False)
class Entry:
    """make_erofs에 줄 파일, 폴더, 링크 하나. data는 내용(bytes)이고 폴더면 {이름(bytes): Entry}다."""
    mode: int
    data: object
    uid: int = 0
    gid: int = 0
    xattrs: dict = field(default_factory=lambda: LABEL)
    shared: tuple = ()  # 여러 파일이 함께 쓰는 영역에 둘 속성의 이름
    extended: bool = False  # 64바이트 아이노드. uid나 gid가 65535를 넘으면 이 값과 상관없이 쓴다
    layout: int | None = None  # 비우면 mkfs.erofs처럼 꼬리를 아이노드 뒤에 붙이고, 한 블록에 들어가지 않으면 PLAIN이다
    chunk: int = 0  # CHUNKS에서 조각 하나는 2**chunk 블록이다
    index: bool = False  # CHUNKS의 표를 4바이트 대신 8바이트 항목으로 쓴다


def folder(children, mode=0o755, **more):
    return Entry(stat.S_IFDIR | mode, children, **more)


def file(data, mode=0o644, **more):
    return Entry(stat.S_IFREG | mode, data, **more)


def link(target, **more):
    return Entry(stat.S_IFLNK | 0o777, target, **more)


def padded(data, unit):
    return data + bytes(-len(data) % unit)


def attribute(name, value):
    return padded(struct.pack("<BBH", len(name), SECURITY, len(value)) + name.encode() + value, 4)


def shared_area(entries):
    """여러 파일이 함께 쓰는 속성의 영역과 {(이름, 값): 번호}. 번호는 4바이트 단위의 위치다."""
    area, ids = bytes(4), {}
    for item in sorted({item for entry in entries for item in entry.xattrs.items() if item[0] in entry.shared}):
        ids[item] = len(area) // 4
        area += attribute(*item)
    return area, ids


def attributes(entry, ids):
    """아이노드 뒤에 붙는 속성. 함께 쓰는 것은 번호만, 나머지는 통째로 적는다."""
    if not entry.xattrs:
        return b""
    shared = [ids[item] for item in entry.xattrs.items() if item[0] in entry.shared]
    own = [attribute(*item) for item in entry.xattrs.items() if item[0] not in entry.shared]
    return struct.pack(f"<IB7x{len(shared)}I", 0x8888, len(shared), *shared) + b"".join(own)


def directory(rows, block):
    """(이름, nid, 종류)들을 이름순으로 담은 폴더의 내용. 블록마다 항목 표가 앞에, 이름들이 뒤에 온다."""
    blocks, room = [], 0
    for row in sorted(rows):
        need = 12 + len(row[0])
        if need > room:
            blocks.append([])
            room = block
        blocks[-1].append(row)
        room -= need
    out = b""
    for rows in blocks:
        table, names = b"", b""
        for name, nid, kind in rows:
            table += struct.pack("<QHBB", nid, 12 * len(rows) + len(names), kind, 0x11)
            names += name
        out = padded(out, block) + table + names
    return out


def content(entry, parent, nids, block):
    if not stat.S_ISDIR(entry.mode):
        return entry.data
    rows = {b".": entry, b"..": parent, **entry.data}
    return directory([(name, nids[e], KINDS[stat.S_IFMT(e.mode)]) for name, e in rows.items()], block)


def inode(entry, layout, size, where, own):
    """아이노드와 그 뒤의 속성. 링크 수, 시각, 번호처럼 리더가 쓰지 않는 칸에는 0이 아닌 값을 넣는다."""
    count = (len(own) - 8) // 4 if own else 0  # 머리(12바이트)가 하나, 그 뒤는 4바이트마다 하나
    extended = entry.extended or max(entry.uid, entry.gid) > 0xFFFF
    head = struct.pack("<HHHH", layout << 1 | extended, count, entry.mode, 0x2222)
    if extended:
        head += struct.pack("<QIIIIQII16x", size, where, 0x3333, entry.uid, entry.gid, 0x4444, 0x5555, 0x6666)
    else:
        head += struct.pack("<IIIIHHI", size, 0x4444, where, 0x3333, entry.uid, entry.gid, 0x7777)
    return head + own


def lay_out(entries, parents, nids, bits):
    """이미지와 {Entry: nid}. 폴더에는 받은 nids를 적는다. 슈퍼블록, 함께 쓰는 속성, 내용, 아이노드 순서로 놓는다."""
    block, image, meta, places = 1 << bits, bytearray(SUPER + 128), bytes(32), {}

    def put(data):
        """새 블록부터 쓰고 그 블록 번호를 돌려준다."""
        image.extend(bytes(-len(image) % block) + data)
        return (len(image) - len(data)) // block

    area, ids = shared_area(entries)
    shared_at = put(area)
    for entry in entries:
        data, own = content(entry, parents[entry], nids, block), attributes(entry, ids)
        size, tail = len(data), (len(data) - 1) % block + 1 if data else 0
        fits = len(inode(entry, INLINE, size, NOWHERE, own)) + tail <= block
        layout, where, extra = entry.layout, NOWHERE, b""
        if layout is None:
            layout = INLINE if tail and fits else PLAIN
        if layout == CHUNKS:
            step = block << entry.chunk
            pieces = [data[at:at + step] for at in range(0, size, step)]
            numbers = [put(piece) if any(piece) else NOWHERE for piece in pieces]
            where = entry.chunk | 0x20 * entry.index
            extra = b"".join(struct.pack("<HHI", 0, 0, n) if entry.index else struct.pack("<I", n) for n in numbers)
        else:
            if layout == INLINE:
                assert fits, "꼬리는 블록 경계를 넘지 못한다"
                data, extra = data[:-tail], data[-tail:]
            if data:
                where = put(data)
        record = padded(inode(entry, layout, size, where, own), 8 if entry.index else 4) + extra
        meta = padded(meta, 32)
        if layout == INLINE and len(meta) % block + len(record) > block:
            meta = padded(meta, block)
        places[entry] = len(meta) // 32
        meta += record
    meta_at = put(padded(meta, block))
    struct.pack_into("<IIIBBHQQIIII", image, SUPER, 0xE0F5E1E2, 0x9999, 0x7, bits, 0, places[entries[0]], len(entries),
                     0x4444, 0x5555, len(image) // block, meta_at, shared_at)
    struct.pack_into("<I", image, SUPER + 80, CHUNKED_FILE)
    return bytes(image), places


def make_erofs(tree, bits=12):
    """tree(folder로 만든 Entry)를 담은 압축하지 않은 EROFS 이미지(bytes). 블록은 2**bits 바이트다."""
    entries, parents = [tree], {tree: tree}
    for entry in entries:  # 도는 동안 뒤에 붙는다
        if stat.S_ISDIR(entry.mode):
            entries.extend(entry.data.values())
            parents.update(dict.fromkeys(entry.data.values(), entry))
    # 폴더에 적을 nid는 자리를 잡아 봐야 안다. 크기는 nid와 상관없으므로 두 번째에는 자리와 적힌 nid가 맞는다
    _, nids = lay_out(entries, parents, dict.fromkeys(entries, 0), bits)
    return lay_out(entries, parents, nids, bits)[0]


def reader(image):
    """이미지(bytes)를 연다. at은 odin.Partition처럼 끝을 넘는 부분을 빼고 준다."""
    return erofs.Erofs(SimpleNamespace(at=lambda offset, n: bytes(image[offset:offset + n])))


def children(fs, node):
    """{이름: 아이노드}"""
    return {name: fs.inode(nid) for name, nid in fs.listdir(node)}


class ContentTest(unittest.TestCase):
    def test_sizes_around_the_block_in_every_layout(self):
        """블록 크기의 앞뒤를 배치마다 읽는다. 16KB 블록은 페이지가 16KB인 기기의 이미지다."""
        layouts = {"auto": {}, "extended": {"extended": True}, "plain": {"layout": PLAIN}, "chunks": {"layout": CHUNKS},
                   "chunks of 2": {"layout": CHUNKS, "chunk": 1}, "index": {"layout": CHUNKS, "index": True},
                   "index of 4, no attributes": {"layout": CHUNKS, "chunk": 2, "index": True, "xattrs": {}}}
        for bits in (12, 14):
            block, tree = 1 << bits, folder({})
            for size in (0, 1, block - 1, block, block + 1, 2 * block, 5 * block + 7):
                data = random.Random(size).randbytes(size)
                tree.data.update({f"{name}, {size}".encode(): file(data, **how) for name, how in layouts.items()})
            for size in (block - 32, 3 * block - 32):  # 아이노드 뒤부터 블록 끝까지 꽉 찬 꼬리
                tree.data[f"full tail, {size}".encode()] = file(b"t" * size, layout=INLINE, xattrs={})
            fs = reader(make_erofs(tree, bits))
            for name, entry in tree.data.items():
                with self.subTest(block=block, name=name):
                    self.assertEqual(fs.read(name.decode()), entry.data)

    def test_holes_read_as_zeros(self):
        """0뿐인 조각은 블록 없이 표에 -1로만 적힌다. 처음, 가운데, 다 차지 않은 마지막 조각이 비어 있다."""
        data = bytes(8192) + b"a" * 8192 + bytes(8192) + b"b" * 5000 + bytes(3192 + 100)
        for index in (False, True):
            image = make_erofs(folder({b"holes": file(data, layout=CHUNKS, chunk=1, index=index)}))
            self.assertEqual(reader(image).read("holes"), data)

    def test_contents_come_in_bounded_pieces(self):
        """큰 파일을 통째로 메모리에 올리지 않는다."""
        data = b"a" * 8192 + bytes(8192) + b"b" * 100
        layouts = {b"plain": PLAIN, b"inline": INLINE, b"chunks": CHUNKS}
        fs = reader(make_erofs(folder({name: file(data, layout=layout) for name, layout in layouts.items()})))
        with mock.patch.object(erofs, "CHUNK", 1000):
            for name, node in children(fs, fs.inode(fs.root)).items():
                pieces = list(fs.stream(node))
                self.assertEqual((b"".join(pieces), max(map(len, pieces))), (data, 1000), name)


class MetadataTest(unittest.TestCase):
    def test_owner_mode_and_attributes(self):
        """아이노드 두 가지에 속성을 따로, 함께 쓰는 영역에, 섞어서 둔다."""
        tree = folder({b"bare": file(b"x", xattrs={})}, 0o1771, uid=1000, gid=1036)
        for uid, gid in ((65535, 65534), (1000, 65536), (0xFFFFFFFE, 0)):
            for shared in ((), ("selinux",), ("capability",), ("selinux", "capability")):
                name = f"{uid}-{gid}-{'-'.join(shared)}".encode()
                tree.data[name] = file(name, 0o4750, uid=uid, gid=gid, xattrs={**LABEL, **CAPABILITY}, shared=shared)
        fs = reader(make_erofs(tree))
        root = fs.inode(fs.root)
        for name, node in {b"": root, **children(fs, root)}.items():
            entry = tree.data.get(name, tree)
            self.assertEqual((node.mode, node.uid, node.gid, fs.xattrs(node)),
                             (entry.mode, entry.uid, entry.gid, entry.xattrs), name)
        self.assertEqual(fs.read("1000-65536-selinux"), b"1000-65536-selinux")  # 속성 뒤에 붙은 내용

    def test_kinds(self):
        """링크의 내용은 대상 경로다. 긴 대상은 아이노드 뒤가 아니라 블록에 있다."""
        links = {b"short": b"/system/lib", b"long": b"/" + b"d" * 4090}
        fs = reader(make_erofs(folder({b"folder": folder({}), b"file": file(b""),
                                       **{name: link(target) for name, target in links.items()}})))
        nodes = children(fs, fs.inode(fs.root))
        self.assertEqual({name for name, node in nodes.items() if node.is_dir}, {b"folder"})
        self.assertEqual({name: fs.read_inode(node) for name, node in nodes.items() if node.is_link}, links)


class FolderTest(unittest.TestCase):
    def test_folder_over_several_blocks(self):
        """대소문자만 다른 이름, 가장 긴 이름, 한글 이름이 그대로 나오고 저마다 제 파일을 가리킨다."""
        names = [letter * 40 + b"%03d" % i for letter in (b"N", b"n") for i in range(150)]
        names += [b"z" * 255, "한글 이름".encode(), b"-"]
        fs = reader(make_erofs(folder({b"sub": folder({name: file(name) for name in names})})))
        sub = children(fs, fs.inode(fs.root))[b"sub"]
        self.assertGreater(sub.size, 3 * 4096)
        self.assertEqual([name for name, _ in fs.listdir(sub)], sorted(names))
        for name, node in children(fs, sub).items():
            self.assertEqual(fs.read_inode(node), name)

    def test_name_that_ends_a_full_block(self):
        """블록을 끝까지 채운 폴더에는 마지막 이름 뒤에 0이 없다. 실제 펌웨어에도 이런 폴더가 있다."""
        names = [b"%02d" % i + b"-" * 253 for i in range(15)] + [b"e" * 52]  # "."과 ".."까지 4096바이트
        for more in ([], [b"f"]):
            fs = reader(make_erofs(folder({name: file(b"") for name in names + more})))
            root = fs.inode(fs.root)
            self.assertEqual(fs.read_inode(root)[4096 - 52:4096], names[-1])
            self.assertEqual([name for name, _ in fs.listdir(root)], names + more)

    def test_read_by_path(self):
        etc = folder({b"selinux": folder({b"rules": file(b"allow")}), b"empty": folder({})})
        fs = reader(make_erofs(folder({b"etc": etc, b"build.prop": file(b"a=1\n"), b"link": link(b"/etc")})))
        self.assertEqual((fs.read("/etc/selinux/rules"), fs.read("/build.prop")), (b"allow", b"a=1\n"))
        for path in ("/missing", "/etc/missing", "/missing/rules", "/etc/empty/rules", "/etc/selinux/RULES",
                     "/build.prop/rules", "/link/selinux/rules", "/"):
            with self.subTest(path=path), self.assertRaises(FirmwareError):
                fs.read(path)


class RefusalTest(unittest.TestCase):
    def test_attribute_that_runs_past_its_block(self):
        """함께 쓰는 속성은 블록 하나만 읽는다. 값이 거기서 잘리면 짧은 값을 주지 않고 멈춘다."""
        for size, whole in ((4085, True), (4086, False)):
            fs = reader(make_erofs(folder({b"a": file(b"x", xattrs={"selinux": b"s" * size}, shared=("selinux",))})))
            inode = children(fs, fs.inode(fs.root))[b"a"]
            with self.subTest(size):
                if whole:
                    self.assertEqual(fs.xattrs(inode), {"selinux": b"s" * size})
                else:
                    self.assertRaises(FirmwareError, fs.xattrs, inode)

    def test_magic_and_unknown_features(self):
        """압축, 여러 장치, 묶은 꼬리처럼 모르는 incompat 기능이 하나라도 있으면 열지 않는다."""
        image = bytearray(make_erofs(folder({})))
        for flags in (0, CHUNKED_FILE):
            struct.pack_into("<I", image, SUPER + 80, flags)
            reader(image)
        for unknown in (1 << bit for bit in range(32) if 1 << bit != CHUNKED_FILE):
            struct.pack_into("<I", image, SUPER + 80, CHUNKED_FILE | unknown)
            with self.subTest(unknown=hex(unknown)), self.assertRaises(FirmwareError):
                reader(image)
        struct.pack_into("<I", image, SUPER + 80, CHUNKED_FILE)
        image[SUPER] ^= 1
        with self.assertRaises(FirmwareError):
            reader(image)

    def test_compressed_file(self):
        for layout in (1, 3):
            fs = reader(make_erofs(folder({b"packed": file(b"x" * 5000, layout=layout)})))
            with self.subTest(layout=layout), self.assertRaises(FirmwareError):
                fs.read("packed")

    def test_attribute_outside_the_security_namespace(self):
        security, user = (struct.pack("<BBH", 7, space, len(LABEL["selinux"])) + b"selinux" for space in (SECURITY, 1))
        image = make_erofs(folder({}))
        self.assertEqual(image.count(security), 1)
        fs = reader(image.replace(security, user))
        with self.assertRaises(FirmwareError):
            fs.xattrs(fs.inode(fs.root))


if __name__ == "__main__":
    unittest.main()
