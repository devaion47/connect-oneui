"""scripts/odin.py의 호스트 테스트. tar, Android sparse, LP 이미지를 손으로 작게 만들어 읽는다.

구조체의 자리와 상수는 odin.py의 것을 빌리지 않고 여기에 따로 적는다. 이미지를 만드는 함수는 다른 테스트에서도 가져다 쓴다.
LZ4 프레임은 lz4 모듈로 만들므로, 도구가 lz4를 설치하지 않은 Python에서는 그 테스트를 건너뛴다.
"""
import hashlib
import io
import itertools
import os
import random
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "scripts"))
sys.path.insert(0, str(ROOT))
from app.progress import Progress  # noqa: E402
import odin  # noqa: E402

try:
    import lz4.frame
except ImportError:
    lz4 = None

BLOCK, SECTOR = 4096, 512
RAW, FILL, DONT_CARE, CRC32 = 0xCAC1, 0xCAC2, 0xCAC3, 0xCAC4


def noise(size, seed=0):
    """늘 같은 임의 내용. 자리가 어긋나거나 조각이 뒤바뀌면 값이 달라진다."""
    return random.Random(seed).randbytes(size)


def tar_header(name, size):
    """ustar 헤더. size는 바이트 수이거나, 크기 칸에 그대로 넣을 12바이트다."""
    head = bytearray(SECTOR)
    struct.pack_into("<100s8s8s8s12s12s8sc", head, 0, name.encode(), b"0000644", b"0000000", b"0000000",
                     size if isinstance(size, bytes) else b"%011o" % size, b"%011o" % 0, b" " * 8, b"0")
    head[257:265] = b"ustar\x0000"
    head[148:156] = b"%06o\0 " % sum(head)
    return bytes(head)


def tar_archive(members):
    """[(이름, 내용)]이 든 tar. 삼성의 .tar.md5처럼 끝의 빈 섹터 두 개 뒤에 MD5 줄이 붙는다."""
    body = b"".join(tar_header(name, len(data)) + data + bytes(-len(data) % SECTOR) for name, data in members)
    body += bytes(2 * SECTOR)
    return body + hashlib.md5(body, usedforsecurity=False).hexdigest().encode() + b"  firmware.tar\n"


def zip_file(entries):
    """{이름: 내용}이 든 zip. 메모리에 있고 파일처럼 읽는다."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return out


def sparse(chunks, total=None, file_header=28, chunk_header=12):
    """[(종류, 블록 수, 내용)]으로 만든 Android sparse 이미지. total은 헤더에 적을 전체 블록 수다."""
    if total is None:
        total = sum(count for kind, count, _ in chunks if kind != CRC32)
    head = struct.pack("<IHHHHIIII", 0xED26FF3A, 1, 0, file_header, chunk_header, BLOCK, total, len(chunks), 0)
    return head.ljust(file_header, b"\xff") + b"".join(
        struct.pack("<HHII", kind, 0, count, chunk_header + len(data)).ljust(chunk_header, b"\xff") + data
        for kind, count, data in chunks)


def sparse_image(image):
    """raw 이미지(길이는 4096의 배수)를 담은 sparse 이미지. 0뿐인 블록은 DONT_CARE로 둔다."""
    chunks = []
    for empty, run in itertools.groupby(range(0, len(image), BLOCK), lambda at: not image[at:at + BLOCK].strip(b"\0")):
        starts = list(run)
        chunks.append((DONT_CARE, len(starts), b"") if empty else
                      (RAW, len(starts), image[starts[0]:starts[-1] + BLOCK]))
    return sparse(chunks)


def super_image(partitions, kind=0):
    """{이름: [내용, ...]}이 든 super.img. 내용(길이는 512의 배수)마다 extent 하나이고, 디스크에는 표와 반대 순서로 놓는다.
    kind는 extent의 종류로 0이면 linear, 1이면 zero다."""
    pieces = [piece for rows in partitions.values() for piece in rows]
    disk, sectors = bytearray(16384), []
    for piece in reversed(pieces):
        sectors.insert(0, len(disk) // SECTOR)
        disk += piece
    disk += bytes(-len(disk) % BLOCK)
    firsts = itertools.accumulate((len(rows) for rows in partitions.values()), initial=0)
    tables = [[struct.pack("<36sIIII", name.encode(), 1, first, len(rows), 0)
               for (name, rows), first in zip(partitions.items(), firsts)],
              [struct.pack("<QIQI", len(piece) // SECTOR, kind, sector, 0) for piece, sector in zip(pieces, sectors)],
              [struct.pack("<36sIQ", b"main", 0, len(disk))],
              [struct.pack("<QIIQ36sI", 32, 4096, 0, len(disk), b"super", 0)]]
    header, body = bytearray(256), b""
    struct.pack_into("<IHHI", header, 0, 0x414C5030, 10, 2, 256)
    for i, rows in enumerate(tables):
        struct.pack_into("<III", header, 80 + 12 * i, len(body), len(rows), len(rows[0]))
        body += b"".join(rows)
    struct.pack_into("<I32s", header, 44, len(body), hashlib.sha256(body).digest())
    header[12:44] = hashlib.sha256(header).digest()
    geometry = bytearray(4096)
    struct.pack_into("<II", geometry, 0, 0x616C4467, 52)
    struct.pack_into("<III", geometry, 40, 4096, 1, 4096)
    geometry[8:40] = hashlib.sha256(geometry[:52]).digest()
    disk[4096:12288] = geometry * 2  # 둘째는 사본이다
    disk[12288:12288 + len(header) + len(body)] = header + body
    return bytes(disk)


def flipped(data, at):
    """at번째 바이트의 비트 하나를 뒤집은 내용."""
    return data[:at] + bytes([data[at] ^ 1]) + data[at + 1:]


def read_all(stream, step):
    """step바이트씩 끝까지 읽은 내용."""
    return b"".join(iter(lambda: stream.read(step), b""))


class TarTest(unittest.TestCase):
    def test_members_inside_a_zip(self):
        """크기가 512의 배수이든 아니든 내용이 그대로 나오고, 끝의 MD5 줄은 파일로 보지 않는다."""
        files = [(f"{size}.img", noise(size)) for size in (0, 1, 511, 512, 513, 1024, 3000)]
        with zipfile.ZipFile(zip_file({"AP.tar.md5": tar_archive(files)})) as z, z.open("AP.tar.md5") as f:
            self.assertEqual([(name, read_all(member, 700)) for name, member in odin.tar_members(f)], files)

    @patch.object(odin, "CHUNK", 300)  # 건너뛸 때 여러 번에 나누어 읽게 한다
    @patch.dict(os.environ, {"NPAY_PROGRESS": ""})  # 설치 도우미의 테스트 단계에서 진행 줄을 내보내지 않는다
    def test_unread_bytes_are_skipped(self):
        """일부만 읽거나 읽지 않은 파일 뒤에서도 다음 파일의 자리를 찾고, 진행에는 건너뛴 바이트까지 알린다."""
        first, last = noise(1300), noise(900, 1)
        progress = Progress(2700)
        members = odin.tar_members(io.BytesIO(tar_archive([("a", first), ("b", noise(500)), ("c", last)])), progress)
        self.assertEqual(next(members)[1].read(10), first[:10])
        self.assertEqual(next(members)[0], "b")
        name, member = next(members)
        self.assertEqual((name, read_all(member, 5000)), ("c", last))
        self.assertEqual(list(members), [])
        self.assertEqual(progress.done, 2700)

    def test_base256_size(self):
        """8진수 11자리로 적지 못하는 8GB부터는 크기를 256진수로 적는다."""
        def field(size):
            return b"\x80" + size.to_bytes(11, "big")

        _, member = next(odin.tar_members(io.BytesIO(tar_header("huge", field(9 << 30)))))
        self.assertEqual(member.left, 9 << 30)
        data = noise(700)
        archive = tar_header("a", field(700)) + data + bytes(SECTOR - 700 % SECTOR) + tar_archive([("b", b"next")])
        self.assertEqual([(name, read_all(member, 99)) for name, member in odin.tar_members(io.BytesIO(archive))],
                         [("a", data), ("b", b"next")])

    def test_damaged_archive_is_refused(self):
        """내용이 도중에 끊겼으면 읽을 때도 건너뛸 때도 멈춘다. 크기 칸이 숫자가 아니어도 멈춘다."""
        cut = tar_archive([("a", noise(1300))])[:SECTOR + 1299]
        _, member = next(odin.tar_members(io.BytesIO(cut)))
        with self.assertRaises(odin.FirmwareError):
            read_all(member, 700)
        for archive in (cut, tar_header("a", b"not a number")):
            with self.assertRaises(odin.FirmwareError):
                list(odin.tar_members(io.BytesIO(archive)))


    def test_damaged_zip_is_noticed(self):
        """마지막 파일까지 읽고 나면 zip의 CRC가 맞는지도 안다. 끝의 MD5 줄까지 읽어야 확인된다."""
        packed = zip_file({"AP.tar.md5": tar_archive([("a", noise(1300))])})
        with zipfile.ZipFile(packed) as z:
            raw = z.read("AP.tar.md5")
        stored = io.BytesIO()
        with zipfile.ZipFile(stored, "w") as z:
            z.writestr("AP.tar.md5", raw)
        bad = flipped(stored.getvalue(), stored.getvalue().index(noise(1300)) + 700)
        with zipfile.ZipFile(io.BytesIO(bad)) as z, z.open("AP.tar.md5") as f, self.assertRaises(zipfile.BadZipFile):
            list(odin.tar_members(f))


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def store(self, name="data"):
        """새 Store. 폴더를 지우기 전에 닫힌다(Windows는 열어 둔 파일을 지우지 못한다)."""
        store = odin.Store(self.folder / name)
        self.addCleanup(store.close)
        return store


class SparseTest(StoreCase):
    FILLED = b"\x01\x02\x03\x04"
    CHUNKS = [(RAW, 2, noise(2 * BLOCK)), (FILL, 3, FILLED), (FILL, 2, bytes(4)), (CRC32, 1, b"\xaa" * 4),
              (DONT_CARE, 1, b""), (RAW, 1, noise(BLOCK, 1)), (DONT_CARE, 2, b"")]
    IMAGE = noise(2 * BLOCK) + FILLED * (3 * BLOCK // 4) + bytes(3 * BLOCK) + noise(BLOCK, 1) + bytes(2 * BLOCK)

    def test_every_kind_of_chunk(self):
        """LZ4가 어디서 잘라 주든, 헤더가 더 길든 원래 이미지와 같다. 0뿐인 구간은 파일에 쓰지 않는다."""
        for step, headers in ((7, {}), (1000, {"file_header": 32, "chunk_header": 16}), (1 << 20, {})):
            with self.subTest(step):
                data = sparse(self.CHUNKS, **headers)
                pieces = [b"", *(data[at:at + step] for at in range(0, len(data), step))]
                store = odin.unsparse(pieces, self.store(str(step)))
                self.assertEqual(store.size, len(self.IMAGE))
                self.assertEqual(store.at(0, store.size), self.IMAGE)
                self.assertEqual(store.end, 6 * BLOCK)

    @patch.object(odin, "CHUNK", 5000)  # 여러 번에 나누어 쓰게 한다
    def test_write_raw(self):
        """사이의 빈 구간과 끝의 빈 블록까지 채워 원래 크기로 쓴다."""
        odin.unsparse([sparse(self.CHUNKS)], self.store()).write_raw(self.folder / "raw.img")
        self.assertEqual((self.folder / "raw.img").read_bytes(), self.IMAGE)

    def test_damaged_image_is_refused(self):
        good = sparse([(RAW, 1, noise(BLOCK))])
        for name, data in {
            "total": sparse([(RAW, 1, noise(BLOCK))], total=2),
            "raw-length": sparse([(RAW, 1, noise(2 * BLOCK))]),
            "fill-length": sparse([(FILL, 1, bytes(8))]),
            "unknown-chunk": sparse([(0xCAC5, 1, b"")]),
            "hole-with-data": sparse([(DONT_CARE, 1, noise(BLOCK))]),
            "crc-length": sparse([(CRC32, 0, b"")]),
            "major-version": flipped(good, 4),
            "not-sparse": noise(BLOCK),
            "cut": good[:-1],
        }.items():
            with self.subTest(name), self.assertRaises(odin.FirmwareError):
                odin.unsparse([data], self.store(name))


class StoreTest(StoreCase):
    def test_every_range(self):
        """데이터, 이어 붙은 데이터, 빈 구간, 이미지의 끝을 넘는 곳의 어떤 구간을 읽어도 원래 내용과 같다."""
        store, image = self.store(), bytearray(70)
        for start, data in ((5, b"abcde"), (10, b"fgh"), (20, b"ijklm"), (26, b"n")):
            store.add(start, data)
            image[start:start + len(data)] = data
        self.assertEqual([run[:2] for run in store.runs], [[5, 13], [20, 25], [26, 27]])
        for offset, n in itertools.product(range(35), range(35)):
            self.assertEqual(store.at(offset, n), image[offset:offset + n], (offset, n))
        self.assertEqual(self.store("empty").at(3, 5), bytes(5))


class LogicalPartitionTest(StoreCase):
    def partitions(self, image, name="super"):
        store = self.store(name)
        store.add(0, image)
        return odin.logical_partitions(store)

    def test_partition_of_two_extents(self):
        """extent를 표의 순서로 잇는다. extent의 경계와 파티션의 끝을 넘겨 읽어도 이웃의 내용이 섞이지 않는다."""
        contents = {"system": [noise(3 * SECTOR), noise(2 * SECTOR, 1)], "vendor": [noise(SECTOR, 2)], "empty": []}
        found = self.partitions(super_image(contents))
        self.assertEqual(list(found), list(contents))
        for name, pieces in contents.items():
            want = b"".join(pieces)
            self.assertEqual(found[name].size, len(want))
            for offset, n in itertools.product(range(0, len(want), 256), (1, 256, 700, 5000)):
                self.assertEqual(found[name].at(offset, n), want[offset:offset + n], (name, offset, n))

    def test_damaged_or_unknown_metadata_is_refused(self):
        contents = {"system": [noise(SECTOR)]}
        good, header = super_image(contents), 12288
        for name, image in {
            "geometry-magic": flipped(good, 4096),
            "geometry": flipped(good, 4096 + 40),
            "header-magic": flipped(good, header),
            "header": flipped(good, header + 84),  # 파티션의 수
            "major-version": flipped(good, header + 4),
            "table-checksum": flipped(good, header + 48),
            "table": flipped(good, header + 256 + 40),
            "zero-extent": super_image(contents, kind=1),
        }.items():
            with self.subTest(name), self.assertRaises(odin.FirmwareError):
                self.partitions(image, name)


@unittest.skipIf(lz4 is None, "lz4 없음")
class Lz4Test(StoreCase):
    def test_firmware_zip_to_partition(self):
        """펌웨어를 읽는 순서 그대로 zip, tar, LZ4, sparse, LP를 이어 파티션의 내용을 꺼낸다."""
        system = [noise(3 * SECTOR), noise(5 * SECTOR, 1)]
        packed = lz4.frame.compress(sparse_image(super_image({"system": system})))
        archive = tar_archive([("boot.img.lz4", noise(1000)), ("super.img.lz4", packed), ("meta-data/a.zip", b"zip")])
        store = self.store()
        with zipfile.ZipFile(zip_file({"AP.tar.md5": archive})) as z, z.open("AP.tar.md5") as f:
            for name, member in odin.tar_members(f):
                if name == "super.img.lz4":
                    odin.unsparse(odin.lz4_blocks(member), store)
        partition = odin.logical_partitions(store)["system"]
        self.assertEqual(partition.at(0, partition.size), b"".join(system))

    @patch.object(odin, "CHUNK", 1000)  # 프레임 하나를 여러 번에 나누어 읽게 한다
    def test_damaged_frame_is_refused(self):
        """프레임이 어디서 끊겼든, 내용이 한 비트만 달라도 끝까지 읽으면 멈춘다."""
        data = noise(5000)
        frame = lz4.frame.compress(data, content_checksum=True)
        self.assertEqual(b"".join(odin.lz4_blocks(io.BytesIO(frame))), data)
        for name, bad in {
            "empty": b"",
            "half": frame[:len(frame) // 2],
            "last-byte": frame[:-1],
            "flipped-bit": flipped(frame, len(frame) // 2),
            "not-lz4": data,
        }.items():
            with self.subTest(name), self.assertRaises(odin.FirmwareError):
                list(odin.lz4_blocks(io.BytesIO(bad)))

    def test_frame_end_is_read_after_the_image(self):
        """sparse 이미지가 먼저 끝나도 프레임의 끝과 체크섬까지 본다."""
        frame = lz4.frame.compress(sparse([(RAW, 1, noise(BLOCK))]), content_checksum=True)
        odin.unsparse(odin.lz4_blocks(io.BytesIO(frame)), self.store("good"))
        for cut in (1, 8):
            with self.subTest(cut), self.assertRaises(odin.FirmwareError):
                odin.unsparse(odin.lz4_blocks(io.BytesIO(frame[:-cut])), self.store(str(cut)))


if __name__ == "__main__":
    unittest.main()
