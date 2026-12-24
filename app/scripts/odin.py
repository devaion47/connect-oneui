"""삼성 Odin 펌웨어 묶음을 앞으로만 읽어 필요한 이미지를 꺼낸다. import_firmware.py가 쓴다.

묶음은 zip 안의 AP_*.tar.md5와 CSC_*.tar.md5이고, 그 안의 <이름>.img.lz4는 LZ4 프레임으로 누른 Android sparse
이미지다. 모두 풀면 수십 GB라 중간 파일을 만들지 않고 흘려 읽으며, 데이터가 든 조각만 Store에 이어 쓴다.
super.img의 논리 파티션(LP)은 Store 위의 Partition으로 읽는다.
"""
import bisect
import hashlib
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.i18n import t  # noqa: E402

CHUNK = 4 << 20
SECTOR = 512
SPARSE_MAGIC, LP_GEOMETRY_MAGIC, LP_HEADER_MAGIC = 0xED26FF3A, 0x616C4467, 0x414C5030
RAW, FILL, DONT_CARE, CRC32 = 0xCAC1, 0xCAC2, 0xCAC3, 0xCAC4


class FirmwareError(ValueError):
    pass


def require(ok, part):
    """part(파일이나 형식의 이름)가 예상과 다르면 멈춘다."""
    if not ok:
        raise FirmwareError(t("import_firmware.damaged", part=part))


class Member:
    """tar 안의 파일 하나. 그 파일의 끝에서 멈추고, 읽은 만큼 progress에 알린다."""

    def __init__(self, f, size, progress=None):
        self.f, self.left, self.progress = f, size, progress

    def read(self, n):
        data = self.f.read(min(n, self.left))
        require(data or not self.left, "tar")
        self.left -= len(data)
        if self.progress:
            self.progress.add(len(data))
        return data

    def skip(self):
        while self.left:
            self.read(CHUNK)


def tar_members(f, progress=None):
    """ustar 묶음의 (이름, Member). 다 읽지 않은 파일은 다음으로 넘어갈 때 건너뛴다."""
    while True:
        head = f.read(SECTOR)
        if len(head) < SECTOR or not any(head):
            while f.read(CHUNK):  # zipfile은 끝까지 읽어야 CRC를 확인한다
                pass
            return
        name = head[:100].split(b"\0", 1)[0].decode("ascii", "replace")
        raw = head[124:136]  # 8GB를 넘는 크기는 8진수 대신 256진수로 적는다
        try:
            size = int.from_bytes(raw[1:], "big") if raw[0] & 0x80 else int(raw.split(b"\0", 1)[0].strip() or b"0", 8)
        except ValueError:
            raise FirmwareError(t("import_firmware.damaged", part="tar")) from None
        member = Member(f, size, progress)
        yield name, member
        member.skip()
        f.read(-size % SECTOR)


def lz4_blocks(f):
    """LZ4 프레임을 푼 조각. 프레임에 든 체크섬은 라이브러리가 확인한다."""
    import lz4.frame
    decoder = lz4.frame.LZ4FrameDecompressor()
    try:
        while not decoder.eof and (data := f.read(CHUNK)):
            yield decoder.decompress(data)
    except RuntimeError:
        raise FirmwareError(t("import_firmware.damaged", part="LZ4")) from None
    require(decoder.eof, "LZ4")


class Buffered:
    """조각들을 이어 붙여 필요한 길이만큼 읽는다."""

    def __init__(self, blocks):
        self.blocks, self.buffer, self.pos = iter(blocks), b"", 0

    def some(self, limit):
        """1바이트 이상 limit 이하. 끝이면 멈춘다."""
        while self.pos == len(self.buffer):
            self.buffer, self.pos = next(self.blocks, None), 0
            require(self.buffer is not None, "sparse")
        data = self.buffer[self.pos:self.pos + limit]
        self.pos += len(data)
        return data

    def read(self, n):
        out = b""
        while len(out) < n:
            out += self.some(n - len(out))
        return out


class Store:
    """sparse 이미지의 데이터 조각을 파일 하나에 이어 쓰고 원래 위치로 읽는다. 빈 구간은 0으로 읽는다.
    빈 구간을 파일에 두지 않아, 구멍 난 파일을 만들지 못하는 Windows에서도 실제 데이터 크기만 차지한다."""

    def __init__(self, path):
        self.f = open(path, "w+b")
        self.starts, self.runs = [], []  # runs: [원래 시작, 원래 끝, 파일 위치]
        self.end = self.size = 0

    def add(self, start, data):
        if self.runs and self.runs[-1][1] == start:
            self.runs[-1][1] += len(data)
        else:
            require(not self.runs or self.runs[-1][1] < start, "sparse")
            self.starts.append(start)
            self.runs.append([start, start + len(data), self.end])
        self.f.seek(self.end)
        self.f.write(data)
        self.end += len(data)

    def at(self, offset, n):
        out = bytearray(n)
        i = max(0, bisect.bisect_right(self.starts, offset) - 1)
        while i < len(self.runs) and self.runs[i][0] < offset + n:
            start, end, pos = self.runs[i]
            lo, hi = max(start, offset), min(end, offset + n)
            if lo < hi:
                self.f.seek(pos + lo - start)
                out[lo - offset:hi - offset] = self.f.read(hi - lo)
            i += 1
        return bytes(out)

    def write_raw(self, path):
        """빈 구간까지 채운 raw 이미지로 쓴다. 작은 이미지(prism, optics)에만 쓴다."""
        with open(path, "wb") as out:
            for start, end, _ in self.runs:
                out.seek(start)
                for at in range(start, end, CHUNK):
                    out.write(self.at(at, min(CHUNK, end - at)))
            out.truncate(self.size)

    def close(self):
        self.f.close()


def unsparse(blocks, store):
    """Android sparse 이미지를 store에 담는다. 0으로 채운 구간과 빈 구간은 담지 않는다."""
    s = Buffered(blocks)
    magic, major, _minor, file_header, chunk_header, block, total, chunks, _crc = struct.unpack("<IHHHHIIII", s.read(28))
    require((magic, major) == (SPARSE_MAGIC, 1) and file_header >= 28 and chunk_header >= 12, "sparse")
    s.read(file_header - 28)
    pos = 0
    for _ in range(chunks):
        kind, _reserved, count, length = struct.unpack("<HHII", s.read(chunk_header)[:12])
        body, size = length - chunk_header, count * block
        if kind == RAW:
            require(body == size, "sparse")
            left = size
            while left:
                data = s.some(min(left, CHUNK))
                store.add(pos + size - left, data)
                left -= len(data)
        elif kind == FILL:
            require(body == 4, "sparse")
            fill = s.read(4)
            if any(fill):
                store.add(pos, fill * (size // 4))
        else:
            require((kind, body) in ((DONT_CARE, 0), (CRC32, 4)), "sparse")
            s.read(body)
        pos += size if kind != CRC32 else 0
    require(pos == total * block, "sparse")
    for _ in s.blocks:  # LZ4 프레임의 끝과 체크섬까지 읽게 한다
        pass
    store.size = pos
    return store


class Partition:
    """super.img의 논리 파티션 하나. extents는 (섹터 수, 시작 섹터) 목록이다."""

    def __init__(self, store, extents):
        self.store, self.extents = store, extents
        self.size = sum(count for count, _ in extents) * SECTOR

    def at(self, offset, n):
        out, base = b"", 0
        for count, start in self.extents:
            lo, hi = max(offset, base), min(offset + n, base + count * SECTOR)
            if lo < hi:
                out += self.store.at(start * SECTOR + lo - base, hi - lo)
            base += count * SECTOR
        return out


def checksum_ok(data, at):
    """LP 구조체의 SHA-256. 그 값이 적힌 32바이트(at부터)는 0으로 두고 계산한다."""
    return hashlib.sha256(data[:at] + bytes(32) + data[at + 32:]).digest() == data[at:at + 32]


def logical_partitions(store):
    """super.img의 LP 메타데이터(슬롯 0). {이름: Partition}"""
    geometry = store.at(4096, 52)
    magic, = struct.unpack_from("<I", geometry)
    require(magic == LP_GEOMETRY_MAGIC and checksum_ok(geometry, 8), "super")
    max_size, = struct.unpack_from("<I", geometry, 40)
    meta = store.at(12288, max_size)
    magic, major, _minor, header_size = struct.unpack_from("<IHHI", meta)
    require((magic, major) == (LP_HEADER_MAGIC, 10) and checksum_ok(meta[:header_size], 12), "super")
    table_size, = struct.unpack_from("<I", meta, 44)
    tables = meta[header_size:header_size + table_size]
    require(hashlib.sha256(tables).digest() == meta[48:80], "super")

    def table(i, layout):
        offset, count, entry = struct.unpack_from("<III", meta, 80 + 12 * i)
        return [struct.unpack_from(layout, tables, offset + k * entry) for k in range(count)]

    extents = table(1, "<QIQI")
    out = {}
    for name, _attributes, first, count, _group in table(0, "<36sIIII"):
        rows = extents[first:first + count]
        require(all(kind == 0 for _, kind, _, _ in rows), "super")
        out[name.split(b"\0", 1)[0].decode("ascii")] = Partition(store, [(n, start) for n, _, start, _ in rows])
    return out
