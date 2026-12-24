"""파일 트리를 읽기 전용 ext4 이미지 하나로 쓴다. import_firmware.py가 합친 One UI 트리를 쓸 때 쓴다.

mke2fs·e2fsdroid가 없는 Windows에서도 같은 이미지가 나오게 순수 Python으로 쓴다. 시각과 UUID를 고정하고 이름순으로
배치해, 같은 입력이면 바이트까지 같다. 저널은 없고, 뒤에 빌드가 파일을 더할 수 있게 빈 블록과 아이노드를 남긴다.
쓰는 기능은 ext_attr, filetype, extent, sparse_super, large_file, extra_isize다(모두 ext4img.py가 고칠 수 있는 것).
SELinux 라벨과 capability가 아이노드 안에 들어가도록 아이노드를 512바이트로 둔다.
"""
import stat
import struct

from odin import require

BLOCK, INODE, BLOCKS_PER_GROUP = 4096, 512, 32768
FIRST_INODE = 11
STAMP = 1230768000  # 2009-01-01. AOSP 빌드가 시스템 파일에 쓰는 고정 시각
UUID = bytes.fromhex("6e706179000040008000000000000001")
XATTR_SECURITY = 6
FILE_TYPES = {stat.S_IFREG: 1, stat.S_IFDIR: 2, stat.S_IFLNK: 7}


class Node:
    """파일·폴더·링크 하나. data는 내용(bytes)이거나, 부르면 내용 조각을 차례로 주는 함수다."""

    def __init__(self, mode, uid, gid, xattrs, data=b"", size=None):
        self.mode, self.uid, self.gid, self.xattrs, self.data = mode, uid, gid, xattrs, data
        self.size = len(data) if size is None else size
        self.children = {}  # 이름(bytes) -> Node
        self.ino = self.runs = None

    @property
    def kind(self): return stat.S_IFMT(self.mode)
    @property
    def is_dir(self): return stat.S_ISDIR(self.mode)

    @property
    def in_inode(self):
        """대상 경로가 60바이트보다 짧은 링크는 블록 없이 아이노드에 들어간다."""
        return self.kind == stat.S_IFLNK and self.size < 60


def walk(node):
    yield node
    for name in sorted(node.children):
        yield from walk(node.children[name])


def entry_size(name):
    return (8 + len(name) + 3) & ~3


def directory_rows(node, parent_ino):
    return [(b".", node.ino, 2), (b"..", parent_ino, 2)] + [
        (name, node.children[name].ino, FILE_TYPES[node.children[name].kind]) for name in sorted(node.children)]


def directory_blocks(rows):
    """항목을 순서대로 채운 디렉터리 블록들(bytes)."""
    blocks, block, last = [], bytearray(), 0

    def finish():
        struct.pack_into("<H", block, last + 4, BLOCK - last)  # 마지막 항목이 블록 끝까지 차지한다
        blocks.append(bytes(block).ljust(BLOCK, b"\0"))

    for name, ino, kind in rows:
        size = entry_size(name)
        if len(block) + size > BLOCK:
            finish()
            block = bytearray()
        last = len(block)
        block += (struct.pack("<IHBB", ino or 0, size, len(name), kind) + name).ljust(size, b"\0")
    finish()
    return b"".join(blocks)


def has_superblock(group):
    """sparse_super: 0, 1, 그리고 3·5·7의 거듭제곱 그룹에만 백업이 있다."""
    if group <= 1:
        return True
    for base in (3, 5, 7):
        power = base
        while power < group:
            power *= base
        if power == group:
            return True
    return False


class Layout:
    """그룹 배치와 순서대로 채우는 블록 할당."""

    def __init__(self, data_blocks, inodes):
        self.groups = 1
        while True:
            self.inodes_per_group = -(-inodes // self.groups // 8) * 8  # 아이노드 8개가 블록 하나다
            self.table_blocks = self.inodes_per_group * INODE // BLOCK
            self.descriptor_blocks = -(-self.groups * 32 // BLOCK)
            self.total = data_blocks + sum(self.overhead(g) for g in range(self.groups))
            if self.total <= self.groups * BLOCKS_PER_GROUP and self.inodes_per_group <= BLOCK * 8:  # 비트맵은 블록 하나다
                break
            self.groups += 1
        # 마지막 그룹이 자기 메타데이터도 담지 못할 만큼 작아지지 않게 한다
        self.total = max(self.total, (self.groups - 1) * BLOCKS_PER_GROUP + self.overhead(self.groups - 1) + 1)
        self.group, self.next = 0, self.first_data(0)
        self.used_to = {}  # 그룹 -> 쓴 블록의 끝

    def bitmap_block(self, g):
        return g * BLOCKS_PER_GROUP + (1 + self.descriptor_blocks if has_superblock(g) else 0)

    def overhead(self, g):
        return (1 + self.descriptor_blocks if has_superblock(g) else 0) + 2 + self.table_blocks

    def first_data(self, g):
        return g * BLOCKS_PER_GROUP + self.overhead(g)

    def group_end(self, g):
        return min((g + 1) * BLOCKS_PER_GROUP, self.total)

    def alloc(self, count):
        runs = []
        while count:
            room = self.group_end(self.group) - self.next
            if not room:
                self.group += 1
                self.next = self.first_data(self.group)
                continue
            take = min(room, count)
            runs.append((self.next, take))
            self.next += take
            self.used_to[self.group] = self.next
            count -= take
        return runs


def extent_tree(runs):
    require(len(runs) <= 4, "ext4")  # 시작하는 자리에 따라 약 380MB부터 넘칠 수 있다. 이보다 큰 파일은 없다
    body, logical = b"", 0
    for start, count in runs:
        body += struct.pack("<IHHI", logical, count, start >> 32, start & 0xFFFFFFFF)
        logical += count
    return (struct.pack("<HHHHI", 0xF30A, len(runs), 4, 0, 0) + body).ljust(60, b"\0")


def inode_bytes(node, links):
    raw = bytearray(INODE)
    struct.pack_into("<HHIIIIIHHI", raw, 0, node.mode, node.uid & 0xFFFF, node.size & 0xFFFFFFFF, STAMP, STAMP, STAMP, 0,
                     node.gid & 0xFFFF, links, sum(n for _, n in node.runs) * (BLOCK // 512))
    if node.in_inode:
        require(len(node.data) == node.size, "ext4")
        raw[40:40 + node.size] = node.data
    else:
        struct.pack_into("<I", raw, 32, 0x80000)  # EXTENTS_FL
        raw[40:100] = extent_tree(node.runs)
    struct.pack_into("<I", raw, 108, node.size >> 32)
    struct.pack_into("<HH", raw, 120, node.uid >> 16, node.gid >> 16)
    struct.pack_into("<H", raw, 128, 32)  # extra_isize
    struct.pack_into("<I", raw, 144, STAMP)  # crtime
    if node.xattrs:
        struct.pack_into("<I", raw, 160, 0xEA020000)
        base = at = 164
        end = INODE
        for name, value in sorted((k.encode(), v) for k, v in node.xattrs.items()):
            end -= (len(value) + 3) & ~3
            require(at + 16 + len(name) + 4 <= end, "xattr")
            struct.pack_into("<BBHIII", raw, at, len(name), XATTR_SECURITY, end - base, 0, len(value), 0)
            raw[at + 16:at + 16 + len(name)] = name
            raw[end:end + len(value)] = value
            at += (16 + len(name) + 3) & ~3
    return bytes(raw)


def superblock(layout, free_blocks, free_inodes, group):
    sb = bytearray(1024)
    struct.pack_into("<IIIIIII", sb, 0, layout.groups * layout.inodes_per_group, layout.total, 0, free_blocks,
                     free_inodes, 0, 2)
    struct.pack_into("<IIII", sb, 28, 2, BLOCKS_PER_GROUP, BLOCKS_PER_GROUP, layout.inodes_per_group)
    struct.pack_into("<IIHHHHHH", sb, 44, 0, STAMP, 0, 0xFFFF, 0xEF53, 1, 1, 0)
    struct.pack_into("<IIIIHH", sb, 64, STAMP, 0, 0, 1, 0, 0)
    # compat: ext_attr / incompat: filetype extent / ro_compat: sparse_super large_file extra_isize
    struct.pack_into("<IHHIII", sb, 84, FIRST_INODE, INODE, group, 0x8, 0x2 | 0x40, 0x1 | 0x2 | 0x40)
    sb[104:120] = UUID
    sb[136:138] = b"/\0"
    struct.pack_into("<HH", sb, 0x15C, 32, 32)
    return bytes(sb)


def pieces(node):
    return [node.data] if isinstance(node.data, bytes) else node.data()


def write_data(f, node, data, progress):
    """내용 조각(data)을 node.runs에 차례로 쓴다. 길이가 node.size와 다르면 멈춘다."""
    runs = iter(node.runs)
    room = written = 0
    for piece in data:
        view = memoryview(piece)
        while view:
            if not room:
                start, count = next(runs, (0, 0))
                require(count, "ext4")
                f.seek(start * BLOCK)
                room = count * BLOCK
            step = view[:room]
            f.write(step)
            room -= len(step)
            written += len(step)
            view = view[len(step):]
        if progress:
            progress.add(len(piece))
    require(written == node.size, "ext4")
    f.write(bytes(-written % BLOCK))


def write_image(root, path, free_bytes, spare_inodes=256, progress=None):
    """root(Node)를 path에 ext4로 쓰고 이미지 크기를 돌려준다. progress에는 쓴 파일 내용의 바이트를 알린다."""
    nodes = list(walk(root))
    for i, node in enumerate(nodes):
        node.ino = 2 if node is root else FIRST_INODE + i - 1
    parents = {id(child): node.ino for node in nodes for child in node.children.values()}
    require(len(parents) == len(nodes) - 1, "ext4")  # 노드 하나가 두 이름 아래에 있다
    for node in nodes:
        if node.is_dir:
            node.data = directory_blocks(directory_rows(node, parents.get(id(node), 2)))
            node.size = len(node.data)
    need = [0 if node.in_inode else -(-node.size // BLOCK) for node in nodes]
    layout = Layout(sum(need) + -(-free_bytes // BLOCK), FIRST_INODE - 1 + len(nodes) + spare_inodes)
    for node, count in zip(nodes, need):
        node.runs = layout.alloc(count)
    with open(path, "wb") as f:
        for node in nodes:
            if not node.in_inode:
                write_data(f, node, pieces(node), progress if node.kind == stat.S_IFREG else None)
        write_metadata(f, layout, nodes)
        f.truncate(layout.total * BLOCK)  # Windows는 늘린 자리에 0을 실제로 쓰므로 내용을 쓴 뒤에 끝만 늘린다
    return layout.total * BLOCK


def write_metadata(f, layout, nodes):
    """아이노드 표, 비트맵, 그룹 디스크립터, 슈퍼블록과 그 백업."""
    per_group = layout.inodes_per_group
    tables = [bytearray(per_group * INODE) for _ in range(layout.groups)]
    maps = [bytearray(BLOCK) for _ in range(layout.groups)]
    directories = [0] * layout.groups

    def mark(ino):
        g, i = divmod(ino - 1, per_group)
        maps[g][i >> 3] |= 1 << (i & 7)
        return g, i

    for ino in range(1, FIRST_INODE):
        mark(ino)
    for node in nodes:
        g, i = mark(node.ino)
        links = 2 + sum(child.is_dir for child in node.children.values()) if node.is_dir else 1
        tables[g][i * INODE:(i + 1) * INODE] = inode_bytes(node, links)
        directories[g] += node.is_dir
    descriptors = bytearray(layout.descriptor_blocks * BLOCK)
    free_blocks = free_inodes = 0
    for g in range(layout.groups):
        start, bitmap = g * BLOCKS_PER_GROUP, layout.bitmap_block(g)
        size = layout.group_end(g) - start
        used = layout.used_to.get(g, layout.first_data(g)) - start
        blocks = bytearray(BLOCK)
        for i in [*range(used), *range(size, BLOCK * 8)]:  # 그룹 끝을 넘는 비트는 쓴 것으로 둔다
            blocks[i >> 3] |= 1 << (i & 7)
        group_free = sum(not maps[g][i >> 3] >> (i & 7) & 1 for i in range(per_group))
        for i in range(per_group, BLOCK * 8):
            maps[g][i >> 3] |= 1 << (i & 7)
        struct.pack_into("<IIIHHH", descriptors, g * 32, bitmap, bitmap + 1, bitmap + 2, size - used, group_free,
                         directories[g])
        free_blocks += size - used
        free_inodes += group_free
        f.seek(bitmap * BLOCK)
        f.write(bytes(blocks) + bytes(maps[g]) + bytes(tables[g]))
    for g in filter(has_superblock, range(layout.groups)):
        sb = superblock(layout, free_blocks, free_inodes, g)
        f.seek(g * BLOCKS_PER_GROUP * BLOCK)
        f.write((bytes(1024) + sb if g == 0 else sb).ljust(BLOCK, b"\0") + descriptors)
