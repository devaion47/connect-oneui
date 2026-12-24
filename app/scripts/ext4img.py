"""raw ext4 이미지를 외부 도구 없이 고치는 최소 편집기. build_rom.py가 쓴다.

debugfs·e2fsck가 없는 Windows에서도 같은 코드로 빌드하려고 만들었다. 빌드에 필요한 동작만 한다:
파일 읽기, 디렉터리 목록, 파일 내용 교체·새 파일, 디렉터리 만들기, 권한, SELinux 라벨(security.selinux).

지원하는 이미지 기능만 받고 나머지는 열 때 거절한다. 특히 metadata_csum, 저널 복구 대기, inline_data,
htree로 색인된 디렉터리에 쓰기, 초기화되지 않은(UNINIT) 그룹에서 할당은 하지 않는다. 지원 범위는
import_firmware.py가 만드는 이미지에 맞췄다. 새 블록·아이노드는 비트맵의 빈 자리에서 고르고, 그룹 디스크립터
(uninit_bg CRC16 포함)와 슈퍼블록의 빈 개수를 맞춘다. 백업 슈퍼블록·디스크립터는 커널처럼 고치지 않는다.
시각은 부모 디렉터리의 것을 물려받아 같은 입력이면 같은 이미지가 나온다.
"""
import struct
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.i18n import t  # noqa: E402

S_IFMT, S_IFDIR, S_IFREG, S_IFLNK = 0o170000, 0o040000, 0o100000, 0o120000
EXTENTS_FL, INDEX_FL, HUGE_FILE_FL, INLINE_DATA_FL = 0x80000, 0x1000, 0x40000, 0x10000000
EXT_MAGIC = 0xF30A
XATTR_MAGIC = 0xEA020000
XATTR_SECURITY = 6
MAX_EXTENT = 32768
BG_INODE_UNINIT, BG_BLOCK_UNINIT = 0x1, 0x2
FT = {S_IFREG: 1, S_IFDIR: 2, S_IFLNK: 7}

# 아는 기능만 허용한다. 모르는 기능이 있으면 고치지 않는다.
COMPAT_OK = 0x4 | 0x8 | 0x10 | 0x20 | 0x200  # has_journal ext_attr resize_inode dir_index sparse_super2
INCOMPAT_OK = 0x2 | 0x40 | 0x80 | 0x200  # filetype extent 64bit flex_bg
NEEDS_RECOVERY = 0x4  # 마운트된 채 전원이 끊겨 저널이 남았다
RO_COMPAT_OK = 0x1 | 0x2 | 0x8 | 0x10 | 0x20 | 0x40  # sparse_super large_file huge_file gdt_csum dir_nlink extra_isize


class Ext4Error(ValueError):
    pass


def require(ok, msg):
    if not ok:
        raise Ext4Error(msg)


def _crc16_table():
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
        table.append(crc)
    return table


CRC16 = _crc16_table()


def crc16(crc, data):
    for b in data:
        crc = (crc >> 8) ^ CRC16[(crc ^ b) & 0xFF]
    return crc


def pad4(n):
    """4바이트 경계로 올린 길이(디렉터리 항목, 확장 속성 항목·값)."""
    return (n + 3) & ~3


def rec_len_for(name_len):
    return pad4(8 + name_len)


def bit(bm, i):
    """비트맵 bm의 i번째 비트가 켜져 있는지."""
    return bm[i >> 3] & (1 << (i & 7))


def count_free(bm, n):
    """비트맵 앞 n비트 중 꺼진(빈) 비트 수."""
    return sum(1 for i in range(n) if not bit(bm, i))


def extent_header(entries, max_entries, depth):
    return struct.pack("<HHHHI", EXT_MAGIC, entries, max_entries, depth, 0)


def put_dir_entry(block, off, ino, rec_len, name, ftype):
    """디렉터리 블록의 off에 항목 하나(아이노드, 길이, 이름, 파일 종류)를 쓴다."""
    struct.pack_into("<IHBB", block, off, ino, rec_len, len(name), ftype)
    block[off + 8:off + 8 + len(name)] = name


class Inode:
    def __init__(self, fs, ino, raw):
        self.fs, self.ino, self.raw = fs, ino, bytearray(raw)

    def u16(self, off): return struct.unpack_from("<H", self.raw, off)[0]
    def u32(self, off): return struct.unpack_from("<I", self.raw, off)[0]
    def set16(self, off, v): struct.pack_into("<H", self.raw, off, v)
    def set32(self, off, v): struct.pack_into("<I", self.raw, off, v)

    @property
    def mode(self): return self.u16(0)
    @property
    def kind(self): return self.mode & S_IFMT
    @property
    def flags(self): return self.u32(32)
    @property
    def links(self): return self.u16(26)
    @property
    def uid(self): return self.u16(2) | self.u16(120) << 16
    @property
    def gid(self): return self.u16(24) | self.u16(122) << 16

    @property
    def size(self):
        return self.u32(4) | self.u32(108) << 32

    @size.setter
    def size(self, v):
        self.set32(4, v & 0xFFFFFFFF)
        self.set32(108, v >> 32)

    @property
    def blocks(self):
        """i_blocks, 512바이트 단위."""
        n = self.u32(28) | self.u16(116) << 32
        return n * (self.fs.block_size // 512) if self.flags & HUGE_FILE_FL else n

    @blocks.setter
    def blocks(self, n):
        require(not self.flags & HUGE_FILE_FL, t("ext4img.inode.huge_file"))
        self.set32(28, n & 0xFFFFFFFF)
        self.set16(116, n >> 32)

    @property
    def extra_isize(self):
        return self.u16(128) if self.fs.inode_size > 128 else 0

    # 확장 속성 (아이노드 안)
    def xattrs(self):
        require(self.u32(104) == 0 and self.u16(118) == 0, t("ext4img.xattr.external_block", ino=self.ino))
        start = 128 + self.extra_isize
        if self.fs.inode_size <= 128 or start + 4 > self.fs.inode_size or self.u32(start) != XATTR_MAGIC:
            return []
        base = start + 4
        out, off = [], base
        while off + 4 <= self.fs.inode_size and self.u32(off) != 0:
            name_len, index, value_offs, value_inum, value_size, _ = struct.unpack_from("<BBHIII", self.raw, off)
            require(value_inum == 0, t("ext4img.xattr.ea_inode"))
            name = bytes(self.raw[off + 16:off + 16 + name_len])
            value = bytes(self.raw[base + value_offs:base + value_offs + value_size])
            out.append((index, name, value))
            off += pad4(16 + name_len)
        return out

    def set_xattrs(self, attrs):
        start = 128 + self.extra_isize
        base = start + 4
        end = self.fs.inode_size
        need = 4 + sum(pad4(16 + len(n)) for _, n, _ in attrs) + 4 + sum(pad4(len(v)) for _, _, v in attrs)
        require(need <= end - start, t("ext4img.xattr.no_room", ino=self.ino))
        self.raw[start:end] = bytes(end - start)
        if not attrs:
            return
        self.set32(start, XATTR_MAGIC)
        off, value_end = base, end
        for index, name, value in attrs:
            value_end -= pad4(len(value))
            # 아이노드 안 항목의 해시는 베이스(e2fsdroid)와 debugfs처럼 0으로 둔다. e2fsck는 0을 받는다.
            struct.pack_into("<BBHIII", self.raw, off, len(name), index, value_end - base, 0, len(value), 0)
            self.raw[off + 16:off + 16 + len(name)] = name
            self.raw[value_end:value_end + len(value)] = value
            off += pad4(16 + len(name))

    def context(self):
        for index, name, value in self.xattrs():
            if (index, name) == (XATTR_SECURITY, b"selinux"):
                return value
        return None

    def set_context(self, value):
        attrs = [a for a in self.xattrs() if (a[0], a[1]) != (XATTR_SECURITY, b"selinux")]
        self.set_xattrs(attrs + [(XATTR_SECURITY, b"selinux", value)])


def image_path(path):
    """이미지 안의 절대 경로. Windows Path로 만든 \\system\\etc 같은 경로는 이름 하나로 들어가므로 거절한다."""
    require(isinstance(path, str) and path.startswith("/") and "\\" not in path, t("ext4img.file.bad_path", path=path))
    return PurePosixPath(path)


class Ext4Image:
    def __init__(self, path, read_only=False):
        """read_only는 단말에서 읽은 사본에 쓴다. 저널은 되돌려 적지 않으므로 마지막 sync까지의 내용이 보인다."""
        self.path, self.read_only = path, read_only
        self.f = open(path, "rb") if read_only else open(path, "r+b")
        try:
            self._open()
        except BaseException:
            self.f.close()
            raise

    def _open(self):
        self._read_superblock()
        self._read_gdt()
        self.bitmaps = {}  # (종류, 그룹) -> bytearray
        self.dirty_inodes = {}
        self.touched = set()

    def _read_superblock(self):
        """슈퍼블록을 읽고 지원하는 기능인지 본 뒤 크기·개수를 꺼낸다."""
        self.f.seek(1024)
        self.sb = bytearray(self.f.read(1024))
        sb = self.sb
        require(struct.unpack_from("<H", sb, 56)[0] == 0xEF53, t("ext4img.image.not_ext4"))
        self.compat, self.incompat, self.ro_compat = struct.unpack_from("<III", sb, 92)
        unknown = self.incompat & ~(INCOMPAT_OK | (NEEDS_RECOVERY if self.read_only else 0))
        require(not unknown, t("ext4img.image.incompat", flags=f"0x{unknown:x}"))
        if not self.read_only:  # 나머지 두 종류는 모르는 것이 있어도 읽을 수는 있다(ext4의 약속)
            require(not self.compat & ~COMPAT_OK, t("ext4img.image.compat", flags=f"0x{self.compat & ~COMPAT_OK:x}"))
            require(not self.ro_compat & ~RO_COMPAT_OK,
                    t("ext4img.image.ro_compat", flags=f"0x{self.ro_compat & ~RO_COMPAT_OK:x}"))
        self.block_size = 1024 << struct.unpack_from("<I", sb, 24)[0]
        self.is64 = bool(self.incompat & 0x80)
        self.blocks_count = struct.unpack_from("<I", sb, 4)[0] | (
            struct.unpack_from("<I", sb, 0x150)[0] << 32 if self.is64 else 0)
        self.first_data_block = struct.unpack_from("<I", sb, 20)[0]
        self.blocks_per_group = struct.unpack_from("<I", sb, 32)[0]
        self.inodes_per_group = struct.unpack_from("<I", sb, 40)[0]
        self.inodes_count = struct.unpack_from("<I", sb, 0)[0]
        self.inode_size = struct.unpack_from("<H", sb, 88)[0] if struct.unpack_from("<I", sb, 76)[0] else 128
        self.first_ino = struct.unpack_from("<I", sb, 84)[0] if struct.unpack_from("<I", sb, 76)[0] else 11
        self.want_extra_isize = struct.unpack_from("<H", sb, 0x15E)[0] if self.inode_size > 128 else 0
        self.desc_size = struct.unpack_from("<H", sb, 254)[0] if self.is64 else 32
        self.uuid = bytes(sb[104:120])
        self.gdt_csum = bool(self.ro_compat & 0x10)
        self.has_filetype = bool(self.incompat & 0x2)
        self.groups = -(-(self.blocks_count - self.first_data_block) // self.blocks_per_group)

    def _read_gdt(self):
        """그룹 디스크립터 표를 읽고 체크섬을 확인한다."""
        gdt_block = self.first_data_block + 1
        self.gdt_off = gdt_block * self.block_size
        self.f.seek(self.gdt_off)
        self.gdt = bytearray(self.f.read(self.groups * self.desc_size))
        for g in range(self.groups):
            require(not self.gdt_csum or self._gd_csum(g) == self._gd16(g, 0x1E),
                    t("ext4img.image.group_checksum", group=g))

    # ------------------------------------------------------------ 저수준

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def read_block(self, n, count=1):
        require(0 < n and n + count <= self.blocks_count, t("ext4img.block.out_of_range", block=n))
        self.f.seek(n * self.block_size)
        data = self.f.read(count * self.block_size)
        require(len(data) == count * self.block_size, t("ext4img.image.truncated"))
        return data

    def write_block(self, n, data):
        require(len(data) % self.block_size == 0 and 0 < n, t("ext4img.block.write"))
        require(n + len(data) // self.block_size <= self.blocks_count, t("ext4img.block.out_of_range", block=n))
        self.f.seek(n * self.block_size)
        self.f.write(data)

    def _gd16(self, g, off): return struct.unpack_from("<H", self.gdt, g * self.desc_size + off)[0]
    def _gd32(self, g, off): return struct.unpack_from("<I", self.gdt, g * self.desc_size + off)[0]

    def _gd_set16(self, g, off, v): struct.pack_into("<H", self.gdt, g * self.desc_size + off, v)

    def _gd_wide(self, g, lo_off, hi_off, width):
        v = (self._gd16 if width == 16 else self._gd32)(g, lo_off)
        if self.is64 and self.desc_size >= 64:
            v |= (self._gd16 if width == 16 else self._gd32)(g, hi_off) << width
        return v

    def _gd_set_count(self, g, lo_off, hi_off, v):
        self._gd_set16(g, lo_off, v & 0xFFFF)
        if self.is64 and self.desc_size >= 64:
            self._gd_set16(g, hi_off, v >> 16)

    def _gd_csum(self, g):
        desc = self.gdt[g * self.desc_size:(g + 1) * self.desc_size]
        crc = crc16(0xFFFF, self.uuid)
        crc = crc16(crc, struct.pack("<I", g))
        crc = crc16(crc, desc[:0x1E])
        if self.desc_size > 0x20:
            crc = crc16(crc, desc[0x20:])
        return crc

    def block_bitmap_loc(self, g): return self._gd_wide(g, 0x0, 0x20, 32)
    def inode_bitmap_loc(self, g): return self._gd_wide(g, 0x4, 0x24, 32)
    def inode_table_loc(self, g): return self._gd_wide(g, 0x8, 0x28, 32)
    def gd_free_blocks(self, g): return self._gd_wide(g, 0xC, 0x2C, 16)
    def gd_free_inodes(self, g): return self._gd_wide(g, 0xE, 0x2E, 16)
    def gd_flags(self, g): return self._gd16(g, 0x12)
    def gd_itable_unused(self, g): return self._gd_wide(g, 0x1C, 0x32, 16)

    def _bitmap_loc(self, kind, g):
        return self.block_bitmap_loc(g) if kind == "block" else self.inode_bitmap_loc(g)

    def bitmap(self, kind, g):
        key = (kind, g)
        if key not in self.bitmaps:
            self.bitmaps[key] = bytearray(self.read_block(self._bitmap_loc(kind, g)))
        return self.bitmaps[key]

    def _groups_from(self, goal_group):
        """goal_group부터 한 바퀴 도는 그룹 순서."""
        return [(goal_group + i) % self.groups for i in range(self.groups)]

    def group_blocks(self, g):
        start = self.first_data_block + g * self.blocks_per_group
        return start, min(self.blocks_per_group, self.blocks_count - start)

    def sb_free_blocks(self):
        v = struct.unpack_from("<I", self.sb, 12)[0]
        return v | (struct.unpack_from("<I", self.sb, 0x158)[0] << 32 if self.is64 else 0)

    def sb_free_inodes(self):
        return struct.unpack_from("<I", self.sb, 16)[0]

    def sb_set_free_blocks(self, v):
        struct.pack_into("<I", self.sb, 12, v & 0xFFFFFFFF)
        if self.is64:
            struct.pack_into("<I", self.sb, 0x158, v >> 32)

    # ------------------------------------------------------------ 아이노드

    def _inode_offset(self, ino):
        g, index = divmod(ino - 1, self.inodes_per_group)
        return self.inode_table_loc(g) * self.block_size + index * self.inode_size

    def inode(self, ino):
        if ino in self.dirty_inodes:
            return self.dirty_inodes[ino]
        require(1 <= ino <= self.inodes_count, t("ext4img.inode.out_of_range", ino=ino))
        self.f.seek(self._inode_offset(ino))
        return Inode(self, ino, self.f.read(self.inode_size))

    def save_inode(self, node):
        self.dirty_inodes[node.ino] = node

    def extents(self, node):
        """(논리 블록, 물리 블록, 길이, 초기화됨) 목록과 트리 블록 목록."""
        require(node.flags & EXTENTS_FL, t("ext4img.inode.block_map", ino=node.ino))
        require(not node.flags & INLINE_DATA_FL, t("ext4img.inode.inline_data", ino=node.ino))
        out, tree = [], []

        def walk(buf, depth_expected=None):
            magic, entries, _max, depth, _gen = struct.unpack_from("<HHHHI", buf, 0)
            require(magic == EXT_MAGIC, t("ext4img.inode.extent_header", ino=node.ino))
            for i in range(entries):
                off = 12 + 12 * i
                if depth == 0:
                    lblk, length, hi, lo = struct.unpack_from("<IHHI", buf, off)
                    init = length <= MAX_EXTENT
                    out.append((lblk, hi << 32 | lo, length if init else length - MAX_EXTENT, init))
                else:
                    _lblk, lo, hi, _ = struct.unpack_from("<IIHH", buf, off)
                    child = hi << 32 | lo
                    tree.append(child)
                    walk(self.read_block(child))

        walk(bytes(node.raw[40:100]))
        return out, tree

    def read_inode_data(self, node):
        require(node.kind in (S_IFREG, S_IFDIR), t("ext4img.inode.not_file", ino=node.ino))
        size = node.size
        data = bytearray(size)
        bs = self.block_size
        for lblk, pblk, length, init in self.extents(node)[0]:
            start = lblk * bs
            if start >= size or not init:
                continue
            chunk = self.read_block(pblk, length)
            data[start:start + len(chunk)] = chunk[:max(0, size - start)]
        return bytes(data)

    # ------------------------------------------------------------ 경로와 디렉터리

    def dir_blocks(self, node):
        """디렉터리의 (물리 블록, 내용) 목록."""
        bs = self.block_size
        out = []
        for lblk, pblk, length, init in sorted(self.extents(node)[0]):
            require(init, t("ext4img.dir.uninitialized"))
            for i in range(length):
                if (lblk + i) * bs < node.size:
                    out.append((pblk + i, bytearray(self.read_block(pblk + i))))
        return out

    def entries(self, block):
        off = 0
        while off < len(block):
            ino, rec_len, name_len, ftype = struct.unpack_from("<IHBB", block, off)
            require(rec_len >= 8 and off + rec_len <= len(block) and rec_len % 4 == 0, t("ext4img.dir.corrupt"))
            yield off, ino, rec_len, name_len, ftype, bytes(block[off + 8:off + 8 + name_len])
            off += rec_len

    def listdir(self, path):
        node = self.inode(self.lookup(path))
        require(node.kind == S_IFDIR, t("ext4img.path.not_dir", path=path))
        return [name.decode() for _, block in self.dir_blocks(node)
                for _, ino, _, _, _, name in self.entries(block) if ino and name not in (b".", b"..")]

    def find(self, dir_ino, name):
        for _, block in self.dir_blocks(self.inode(dir_ino)):
            for _, ino, _, _, _, entry in self.entries(block):
                if ino and entry == name:
                    return ino
        return None

    def lookup(self, path):
        ino = 2
        for part in PurePosixPath(path).parts[1:]:
            node = self.inode(ino)
            require(node.kind == S_IFDIR, t("ext4img.path.not_dir", path=path))
            ino = self.find(ino, part.encode())
            require(ino is not None, t("ext4img.path.missing", path=path))
        return ino

    def stat(self, path):
        node = self.inode(self.lookup(path))
        kind = {S_IFREG: "regular", S_IFDIR: "directory", S_IFLNK: "symlink"}.get(node.kind, "other")
        return {"ino": node.ino, "type": kind, "mode": node.mode & 0o7777, "uid": node.uid, "gid": node.gid,
                "size": node.size, "context": node.context()}

    def read(self, path):
        return self.read_inode_data(self.inode(self.lookup(path)))

    # ------------------------------------------------------------ 할당

    def _goal_group(self, ino):
        return (ino - 1) // self.inodes_per_group if ino else 0

    def alloc_blocks(self, count, goal_group=0):
        """빈 블록 count개를 연속 구간 목록 [(시작, 길이)]으로 잡는다. 가능하면 한 구간으로 잡는다."""
        if count == 0:
            return []
        runs = []
        for g in self._groups_from(goal_group):
            if self.gd_flags(g) & BG_BLOCK_UNINIT or self.gd_free_blocks(g) == 0:
                continue
            runs += self._free_runs(g)
        whole = next((r for r in runs if r[1] >= count), None)
        picked, left = [], count
        for s, n in ([whole] if whole else runs):
            take = min(n, left)
            picked.append((s, take))
            left -= take
            if not left:
                break
        require(left == 0, t("ext4img.alloc.no_blocks", count=count))
        for s, n in picked:
            self._mark_blocks(s, n, True)
        return picked

    def _free_runs(self, g):
        """그룹 g의 빈 블록 구간 [(시작, 길이)]."""
        bm = self.bitmap("block", g)
        start, n = self.group_blocks(g)
        runs, i = [], 0
        while i < n:
            if bit(bm, i):
                i += 1
                continue
            j = i
            while j < n and not bit(bm, j):
                j += 1
            runs.append((start + i, j - i))
            i = j
        return runs

    def _mark_blocks(self, start, count, used):
        for b in range(start, start + count):
            g, i = divmod(b - self.first_data_block, self.blocks_per_group)
            bm = self.bitmap("block", g)
            require(bool(bit(bm, i)) != used, t("ext4img.alloc.bitmap_state", block=b))
            bm[i >> 3] ^= 1 << (i & 7)
            delta = -1 if used else 1
            self._gd_set_count(g, 0xC, 0x2C, self.gd_free_blocks(g) + delta)
            self.sb_set_free_blocks(self.sb_free_blocks() + delta)
            self.touched.add(g)

    def free_blocks(self, runs):
        for s, n in runs:
            self._mark_blocks(s, n, False)

    def alloc_inode(self, goal_group, is_dir):
        for g in self._groups_from(goal_group):
            if self.gd_flags(g) & BG_INODE_UNINIT or self.gd_free_inodes(g) == 0:
                continue
            bm = self.bitmap("inode", g)
            for i in range(self.inodes_per_group):
                ino = g * self.inodes_per_group + i + 1
                if ino < self.first_ino or bit(bm, i):
                    continue
                bm[i >> 3] |= 1 << (i & 7)
                self._gd_set_count(g, 0xE, 0x2E, self.gd_free_inodes(g) - 1)
                if is_dir:
                    self._gd_set_count(g, 0x10, 0x30, self._gd_wide(g, 0x10, 0x30, 16) + 1)
                unused = self.gd_itable_unused(g)
                if self.gdt_csum and i >= self.inodes_per_group - unused:
                    self._gd_set_count(g, 0x1C, 0x32, self.inodes_per_group - i - 1)
                struct.pack_into("<I", self.sb, 16, self.sb_free_inodes() - 1)
                self.touched.add(g)
                return ino
        raise Ext4Error(t("ext4img.alloc.no_inodes"))

    # ------------------------------------------------------------ 내용 쓰기

    def _set_extents(self, node, runs, logical_start=0):
        """runs를 extent 트리로 i_block에 쓴다. 4개를 넘으면 인덱스 블록 하나(depth 1)를 쓴다."""
        extents, lblk = [], logical_start
        for s, n in runs:
            while n:
                take = min(n, MAX_EXTENT)
                extents.append((lblk, s, take))
                lblk, s, n = lblk + take, s + take, n - take
        bs = self.block_size
        leaf = b"".join(struct.pack("<IHHI", l, n, p >> 32, p & 0xFFFFFFFF) for l, p, n in extents)
        tree_blocks = []
        if len(extents) <= 4:
            node.raw[40:100] = (extent_header(len(extents), 4, 0) + leaf).ljust(60, b"\0")
        else:
            cap = (bs - 12) // 12
            require(len(extents) <= cap, t("ext4img.alloc.too_fragmented"))
            (blk, _), = self.alloc_blocks(1, self._goal_group(node.ino))
            tree_blocks.append(blk)
            self.write_block(blk, (extent_header(len(extents), cap, 0) + leaf).ljust(bs, b"\0"))
            index = struct.pack("<IIHH", extents[0][0], blk & 0xFFFFFFFF, blk >> 32, 0)
            node.raw[40:100] = (extent_header(1, 4, 1) + index).ljust(60, b"\0")
        return tree_blocks

    def _write_data(self, node, data):
        bs = self.block_size
        count = -(-len(data) // bs)
        runs = self.alloc_blocks(count, self._goal_group(node.ino))
        tree = self._set_extents(node, runs)  # 자리가 모자라면 데이터를 쓰기 전에 여기서 멈춘다
        off = 0
        for s, n in runs:
            chunk = data[off:off + n * bs]
            self.write_block(s, chunk.ljust(n * bs, b"\0"))
            off += n * bs
        node.size = len(data)
        xattr_block = bool(node.u32(104) or node.u16(118))  # i_file_acl: 아이노드에 다 못 넣은 확장 속성
        node.blocks = (count + len(tree) + xattr_block) * (bs // 512)

    def _release_data(self, node):
        extents, tree = self.extents(node)
        self.free_blocks([(p, n) for _, p, n, _ in extents] + [(b, 1) for b in tree])

    def _new_inode(self, parent, mode, links):
        ino = self.alloc_inode(self._goal_group(parent.ino), mode & S_IFMT == S_IFDIR)
        node = Inode(self, ino, bytes(self.inode_size))
        node.set16(0, mode)
        node.set16(26, links)
        for off in (8, 12, 16):  # atime ctime mtime: 부모 디렉터리와 같게 (재현 가능한 이미지)
            node.set32(off, parent.u32(off))
        node.set32(32, EXTENTS_FL)
        node.raw[40:100] = extent_header(0, 4, 0).ljust(60, b"\0")
        if self.inode_size > 128:
            extra = max(self.want_extra_isize, 32 if self.inode_size >= 160 else 4)
            node.set16(128, extra)
            if extra >= 24 and parent.extra_isize >= 24:
                node.raw[132:152] = parent.raw[132:152]  # *_extra 시각과 crtime
        return node

    def _link(self, parent, name, ino, ftype):
        """선형 디렉터리에 항목을 넣는다. 빈 자리가 없으면 블록을 하나 더 붙인다."""
        require(not parent.flags & INDEX_FL, t("ext4img.dir.htree"))
        require(len(name) <= 255, t("ext4img.dir.name_too_long"))
        ftype = ftype if self.has_filetype else 0
        if not self._link_in_free_space(parent, name, ino, ftype):
            self._link_in_new_block(parent, name, ino, ftype)

    def _link_in_free_space(self, parent, name, ino, ftype):
        """있는 디렉터리 블록의 빈 자리(지운 항목, 항목 뒤 여유)에 넣는다. 넣었으면 True."""
        need = rec_len_for(len(name))
        for pblk, block in self.dir_blocks(parent):
            for off, eino, rec_len, name_len, _ft, _ in self.entries(block):
                used = rec_len_for(name_len) if eino else 0
                if rec_len - used >= need:
                    if eino:
                        struct.pack_into("<H", block, off + 4, used)
                        off, rec_len = off + used, rec_len - used
                    put_dir_entry(block, off, ino, rec_len, name, ftype)
                    self.write_block(pblk, bytes(block))
                    return True
        return False

    def _link_in_new_block(self, parent, name, ino, ftype):
        """새 블록을 디렉터리 끝에 붙이고 그 블록에 넣는다."""
        bs = self.block_size
        extents, tree = self.extents(parent)
        require(not tree, t("ext4img.dir.deep_tree"))
        nblocks = parent.size // bs
        (blk, _), = self.alloc_blocks(1, self._goal_group(parent.ino))
        block = bytearray(bs)
        put_dir_entry(block, 0, ino, bs, name, ftype)
        self.write_block(blk, bytes(block))
        runs = [(p, n) for _, p, n, _ in sorted(extents)]
        if runs and runs[-1][0] + runs[-1][1] == blk and runs[-1][1] < MAX_EXTENT:
            runs[-1] = (runs[-1][0], runs[-1][1] + 1)
        else:
            runs.append((blk, 1))
        tree = self._set_extents(parent, runs)
        parent.size = (nblocks + 1) * bs
        parent.blocks = parent.blocks + (1 + len(tree)) * (bs // 512)
        self.save_inode(parent)

    def write(self, path, data, mode, context, replace=False):
        """일반 파일을 쓴다. replace면 있는 파일의 아이노드를 그대로 쓰고 내용만 바꾼다."""
        p = image_path(path)
        parent = self.inode(self.lookup(str(p.parent)))
        existing = self.find(parent.ino, p.name.encode())
        if replace:
            require(existing is not None, t("ext4img.file.replace_missing", path=path))
            node = self.inode(existing)
            require(node.kind == S_IFREG and node.links == 1, t("ext4img.file.replace_unsupported", path=path))
            self._release_data(node)
        else:
            require(existing is None, t("ext4img.file.exists", path=path))
            node = self._new_inode(parent, S_IFREG | mode, 1)
        node.set16(0, S_IFREG | mode)
        for off in (2, 24, 120, 122):  # uid, gid (상·하위) 0
            node.set16(off, 0)
        self._write_data(node, data)
        node.set_context(context)
        self.save_inode(node)
        if not replace:
            self._link(parent, p.name.encode(), node.ino, FT[S_IFREG])

    def rewrite(self, path, data):
        """있는 파일의 내용만 바꾼다. 소유자, 권한, 확장 속성(라벨, capability)은 그대로 둔다."""
        node = self.inode(self.lookup(str(image_path(path))))
        require(node.kind == S_IFREG and node.links == 1, t("ext4img.file.replace_unsupported", path=path))
        self._release_data(node)
        self._write_data(node, data)
        self.save_inode(node)

    def patch(self, path, edits):
        """파일 안의 바이트를 같은 자리에서 바꾼다. edits는 (위치, 옛 바이트, 새 바이트) 목록이다.
        옛 바이트를 모두 확인한 뒤에 쓰므로, 하나라도 다르면 아무것도 바꾸지 않는다."""
        node = self.inode(self.lookup(str(image_path(path))))
        require(node.kind == S_IFREG, t("ext4img.file.replace_unsupported", path=path))
        extents, writes = self.extents(node)[0], []
        for offset, old, new in edits:
            require(len(old) == len(new) and 0 <= offset <= node.size - len(old),
                    t("ext4img.file.patch_mismatch", path=path, offset=f"0x{offset:x}"))
            for at in range(len(old)):
                block, inside = divmod(offset + at, self.block_size)
                physical = next((p + block - l for l, p, n, init in extents if init and l <= block < l + n), None)
                require(physical, t("ext4img.file.patch_mismatch", path=path, offset=f"0x{offset:x}"))
                writes.append((physical * self.block_size + inside, old[at], new[at], offset))
        for place, old, _, offset in writes:
            self.f.seek(place)
            require(self.f.read(1) == bytes([old]), t("ext4img.file.patch_mismatch", path=path, offset=f"0x{offset:x}"))
        for place, _, new, _ in writes:
            self.f.seek(place)
            self.f.write(bytes([new]))

    def mkdir(self, path, mode, context):
        p = image_path(path)
        parent = self.inode(self.lookup(str(p.parent)))
        require(self.find(parent.ino, p.name.encode()) is None, t("ext4img.file.exists", path=path))
        node = self._new_inode(parent, S_IFDIR | mode, 2)
        bs = self.block_size
        block = bytearray(bs)
        ftype = FT[S_IFDIR] if self.has_filetype else 0
        put_dir_entry(block, 0, node.ino, 12, b".", ftype)
        put_dir_entry(block, 12, parent.ino, bs - 12, b"..", ftype)
        self._write_data(node, bytes(block))
        node.set_context(context)
        self.save_inode(node)
        self._link(parent, p.name.encode(), node.ino, FT[S_IFDIR])
        parent = self.inode(parent.ino)
        if parent.links < 65000:
            parent.set16(26, parent.links + 1)
        self.save_inode(parent)

    # ------------------------------------------------------------ 저장과 검사

    def flush(self):
        for node in self.dirty_inodes.values():
            self.f.seek(self._inode_offset(node.ino))
            self.f.write(bytes(node.raw))
        for (kind, g), bm in self.bitmaps.items():
            self.write_block(self._bitmap_loc(kind, g), bytes(bm))
        for g in self.touched:
            if self.gdt_csum:
                self._gd_set16(g, 0x1E, self._gd_csum(g))
        self.f.seek(self.gdt_off)
        self.f.write(bytes(self.gdt))
        self.f.seek(1024)
        self.f.write(bytes(self.sb))
        self.f.flush()
        self.dirty_inodes.clear()
        self.touched.clear()

    def check(self):
        """e2fsck가 없을 때의 자체 검사. 비트맵과 디스크립터·슈퍼블록의 빈 개수가 맞는지 본다."""
        total_blocks = total_inodes = 0
        for g in range(self.groups):
            if self.gdt_csum:
                require(self._gd_csum(g) == self._gd16(g, 0x1E), t("ext4img.image.group_checksum", group=g))
            if not self.gd_flags(g) & BG_BLOCK_UNINIT:
                _, n = self.group_blocks(g)
                require(count_free(self.bitmap("block", g), n) == self.gd_free_blocks(g),
                        t("ext4img.check.group_blocks", group=g))
            total_blocks += self.gd_free_blocks(g)
            if not self.gd_flags(g) & BG_INODE_UNINIT:
                require(count_free(self.bitmap("inode", g), self.inodes_per_group) == self.gd_free_inodes(g),
                        t("ext4img.check.group_inodes", group=g))
            total_inodes += self.gd_free_inodes(g)
        require(total_blocks == self.sb_free_blocks(), t("ext4img.check.super_blocks"))
        require(total_inodes == self.sb_free_inodes(), t("ext4img.check.super_inodes"))
