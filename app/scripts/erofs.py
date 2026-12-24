"""압축하지 않은 EROFS 이미지를 읽는 최소 리더. import_firmware.py가 삼성 system·product·system_ext·vendor를 읽을 때 쓴다.

폴더에 풀지 않고 이미지에서 바로 읽는다. 이름의 대소문자, 소유자, 권한, SELinux 라벨, capability가 macOS와
Windows에서도 그대로 남아야 하기 때문이다. 압축 이미지처럼 모르는 형식이면 열 때 거절한다.
"""
import stat
import struct

from odin import CHUNK, require

MAGIC = 0xE0F5E1E2
CHUNKED_FILE = 0x4  # 유일하게 받는 incompat 기능
XATTR_SECURITY = 6
FLAT_PLAIN, FLAT_INLINE, CHUNK_BASED = 0, 2, 4


class Inode:
    def __init__(self, raw, offset):
        fmt, xattr_count, self.mode = struct.unpack_from("<HHH", raw)
        if fmt & 1:
            self.size, self.u, _ino, self.uid, self.gid = struct.unpack_from("<QIIII", raw, 8)
            head = 64
        else:
            self.size, _r, self.u, _ino, self.uid, self.gid = struct.unpack_from("<IIIIHH", raw, 8)
            head = 32
        self.layout = (fmt >> 1) & 7
        self.xattr_at = offset + head
        self.xattr_size = 12 + 4 * (xattr_count - 1) if xattr_count else 0

    @property
    def is_dir(self): return stat.S_ISDIR(self.mode)
    @property
    def is_link(self): return stat.S_ISLNK(self.mode)


class Erofs:
    def __init__(self, source):
        """source는 at(위치, 길이)로 읽는 이미지(odin.Partition)다."""
        self.at = source.at
        sb = self.at(1024, 128)
        magic, _crc, _compat, bits, _ext, self.root, _inodes, _time, _ns, _blocks, meta, xattr = \
            struct.unpack_from("<IIIBBHQQIIII", sb)
        incompat, = struct.unpack_from("<I", sb, 80)
        require(magic == MAGIC and not incompat & ~CHUNKED_FILE, "EROFS")
        self.block = 1 << bits
        self.block_bits = bits
        self.meta_at, self.xattr_at = meta * self.block, xattr * self.block

    def inode(self, nid):
        offset = self.meta_at + nid * 32
        return Inode(self.at(offset, 64), offset)

    def xattrs(self, inode):
        """{이름: 값}. security.*만 있어야 하고 이름에서 security.을 뗀다(selinux, capability)."""
        if not inode.xattr_size:
            return {}
        raw = self.at(inode.xattr_at, inode.xattr_size)
        out = {}

        def entry(buf, pos):
            name_len, index, value_len = struct.unpack_from("<BBH", buf, pos)
            require(index == XATTR_SECURITY, "EROFS")
            name = buf[pos + 4:pos + 4 + name_len].decode("ascii")
            out[name] = buf[pos + 4 + name_len:pos + 4 + name_len + value_len]
            require(len(out[name]) == value_len, "EROFS")
            return pos + ((4 + name_len + value_len + 3) & ~3)

        for i in range(raw[4]):  # 여러 파일이 함께 쓰는 속성
            shared, = struct.unpack_from("<I", raw, 12 + 4 * i)
            entry(self.at(self.xattr_at + 4 * shared, self.block), 0)
        pos = 12 + 4 * raw[4]
        while pos + 4 <= len(raw):
            pos = entry(raw, pos)
        return out

    def _runs(self, inode):
        """(이미지 안 위치 또는 None(빈 구간), 길이)"""
        size, tail_at = inode.size, inode.xattr_at + inode.xattr_size
        if not size:
            return
        if inode.layout == FLAT_PLAIN:
            yield inode.u * self.block, size
        elif inode.layout == FLAT_INLINE:  # 마지막 조각은 아이노드 뒤에 붙어 있다
            head = (size - 1) & ~(self.block - 1)
            if head:
                yield inode.u * self.block, head
            yield tail_at, size - head
        else:
            require(inode.layout == CHUNK_BASED, "EROFS")
            bits, unit = self.block_bits + (inode.u & 0x1F), 8 if inode.u & 0x20 else 4
            count = (size + (1 << bits) - 1) >> bits
            table = self.at((tail_at + unit - 1) & ~(unit - 1), count * unit)
            for i in range(count):
                block, = struct.unpack_from("<I", table, i * unit + unit - 4)
                yield None if block == 0xFFFFFFFF else block * self.block, min(1 << bits, size - (i << bits))

    def stream(self, inode):
        """파일 내용을 조각으로."""
        for at, length in self._runs(inode):
            for pos in range(0, length, CHUNK):
                n = min(CHUNK, length - pos)
                yield bytes(n) if at is None else self.at(at + pos, n)

    def read_inode(self, inode):
        return b"".join(self.stream(inode))

    def listdir(self, inode):
        """[(이름, nid)]. 이름은 bytes다."""
        raw, out = self.read_inode(inode), []
        for start in range(0, len(raw), self.block):
            block = raw[start:start + self.block]
            count = struct.unpack_from("<H", block, 8)[0] // 12
            rows = [struct.unpack_from("<QH", block, 12 * i) for i in range(count)]
            ends = [offset for _, offset in rows[1:]] + [len(block)]
            for (nid, offset), end in zip(rows, ends):
                name = block[offset:end].split(b"\0", 1)[0]
                if name not in (b".", b".."):
                    out.append((name, nid))
        return out

    def read(self, path):
        inode = self.inode(self.root)
        for part in path.strip("/").encode().split(b"/"):
            nid = dict(self.listdir(inode)).get(part) if inode.is_dir else None
            require(nid is not None, path)
            inode = self.inode(nid)
        return self.read_inode(inode)
