"""F2FS 이미지에서 폴더와 파일을 읽는 최소 리더.

import_firmware.py가 삼성 userdata에서 삼성 인터넷을 꺼낼 때, brom_unlock.py가 단말의 metadata에서 부팅 기록을 꺼낼 때 쓴다.
마지막 체크포인트가 가리키는 노드만 보므로, 쓰던 중에 전원이 끊긴 파일 시스템도 마지막 sync까지의 내용을 읽는다. 그 뒤에
fsync로만 남은 내용은 되살리지 않는다.
"""
import io
import struct

from odin import require

BLOCK = 4096
MAGIC = b"\x10\x20\xf5\xf2"
SEGMENT = 512  # 블록 수. 체크포인트와 NAT는 두 벌이 한 세그먼트씩 번갈아 놓인다
DIR, FILE = 4, 8  # 파일 종류(mode의 위 4비트)
INLINE_XATTR, INLINE_DATA, INLINE_DENTRY, EXTRA_ATTR = 0x01, 0x02, 0x04, 0x20
COMPRESSED, ENCRYPTED = 0x4, 0x04  # i_flags, i_advise
FLEXIBLE_XATTR = 0x40  # 슈퍼블록의 feature
CP_UMOUNT, CP_COMPACT, CP_FASTBOOT, CP_LARGE_NAT = 0x01, 0x04, 0x20, 0x400  # 체크포인트의 flags
ADDRS, NODE_ADDRS, NATS, JOURNAL = 923, 1018, 455, 507  # 앞의 셋은 블록 하나에 드는 개수, JOURNAL은 바이트 수다


class F2fs:
    def __init__(self, store):
        self.at = store.at
        sb = self.at(1024, 3072)
        require(sb[:4] == MAGIC, "F2FS")
        checkpoint, _sit, self.nat, _ssa, _main, self.root = struct.unpack_from("<6I", sb, 76)
        payload, = struct.unpack_from("<I", sb, 1664)
        self.flexible = struct.unpack_from("<I", sb, 2180)[0] & FLEXIBLE_XATTR
        packs = []
        for start in (checkpoint, checkpoint + SEGMENT):
            head = self.at(start * BLOCK, BLOCK)
            flags, total, summary = struct.unpack_from("<3I", head, 132)
            # 마지막 블록을 맨 나중에 쓰므로, 처음과 끝의 버전이 같아야 끝까지 쓴 체크포인트다
            if 1 < total <= SEGMENT and self.at((start + total - 1) * BLOCK, 8) == head[:8]:
                packs.append((struct.unpack_from("<Q", head)[0], start, flags, total, summary, head))
        require(packs, "F2FS")
        _version, start, flags, total, summary, head = max(packs)
        sit_bytes, = struct.unpack_from("<I", head, 156)
        self.second = head[196 if flags & CP_LARGE_NAT else 192 if payload else 192 + sit_bytes:]  # NAT 블록마다 둘째 사본을 쓰는지
        if flags & CP_COMPACT:
            at = (start + summary) * BLOCK
        else:
            at = (start + total - (7 if flags & (CP_UMOUNT | CP_FASTBOOT) else 4)) * BLOCK + 3584
        journal = self.at(at, JOURNAL)  # 아직 NAT에 옮기지 않은 변경
        count, = struct.unpack_from("<H", journal)
        require(2 + 13 * count <= JOURNAL, "F2FS")
        rows = (struct.unpack_from("<IBII", journal, 2 + 13 * i) for i in range(count))
        self.moved = {nid: address for nid, _version, _ino, address in rows}

    def _node(self, nid):
        """노드 블록 하나의 지금 사본."""
        address = self.moved.get(nid)
        if address is None:
            block, i = divmod(nid, NATS)
            group, offset = divmod(block, SEGMENT)
            require(block // 8 < len(self.second), "F2FS")
            second = self.second[block // 8] >> (7 - block % 8) & 1
            at = self.nat + (2 * group + second) * SEGMENT + offset
            address, = struct.unpack("<I", self.at(at * BLOCK + i * 9 + 5, 4))
        node = self.at(address * BLOCK, BLOCK)
        require(struct.unpack_from("<I", node, BLOCK - 24)[0] == nid, "F2FS")
        return node

    def _room(self, node):
        """아이노드에서 블록 번호가 놓이는 (위치, 개수). 추가 속성은 시작을 뒤로 밀고, 아이노드 안의 xattr는 끝을 앞당긴다."""
        inline = node[3]
        extra, xattr = struct.unpack_from("<HH", node, 360) if inline & EXTRA_ATTR else (0, 0)
        if not self.flexible:
            xattr = 50 if inline & (INLINE_XATTR | INLINE_DENTRY) else 0
        return 360 + extra, ADDRS - extra // 4 - xattr

    def _blocks(self, node):
        """데이터 블록 번호들. 0은 빈 구간이고, 자리만 잡은 블록(0xFFFFFFFF)은 이미지 밖이라 역시 0으로 읽힌다."""
        size, flags = struct.unpack_from("<Q", node, 16)[0], struct.unpack_from("<I", node, 80)[0]
        require(not node[2] & ENCRYPTED and not flags & COMPRESSED, "F2FS")
        want, (at, direct) = -(-size // BLOCK), self._room(node)
        out = list(struct.unpack_from(f"<{direct}I", node, at))

        def walk(child, depth):
            """depth 0은 데이터 블록 번호가 든 노드, 그 위는 노드 번호가 든 노드다."""
            if len(out) >= want:
                return
            if not child:
                out.extend((0,) * NODE_ADDRS ** (depth + 1))
                return
            rows = struct.unpack_from(f"<{NODE_ADDRS}I", self._node(child))
            if depth == 0:
                out.extend(rows)
            else:
                for row in rows:
                    walk(row, depth - 1)

        for child, depth in zip(struct.unpack_from("<5I", node, 4052), (0, 0, 1, 1, 2)):
            walk(child, depth)
        return out[:want]

    def _entries(self, node):
        """폴더에 든 {이름: 노드 번호}."""
        require(node[1] >> 4 == DIR, "F2FS")
        if node[3] & INLINE_DENTRY:
            at, count = self._room(node)
            tables = [node[at + 4:at + 4 * count]]
        else:
            tables = [self.at(block * BLOCK, BLOCK) for block in self._blocks(node) if block]
        out = {}
        for table in tables:
            slots = len(table) * 8 // (19 * 8 + 1)
            rows = len(table) - 19 * slots  # 앞은 쓰는 칸을 나타내는 비트들, 여기부터 칸마다 11바이트, 그 뒤에 이름이 8바이트씩
            slot = 0
            while slot < slots:
                step = 1
                if table[slot // 8] >> slot % 8 & 1:
                    nid, length = struct.unpack_from("<4xIH", table, rows + 11 * slot)
                    step = max(1, -(-length // 8))
                    out[table[rows + 11 * slots + 8 * slot:][:length].decode("utf-8", "replace")] = nid
                slot += step
        return {name: nid for name, nid in out.items() if name not in (".", "..")}

    def _find(self, path):
        nid = self.root
        for part in filter(None, path.split("/")):
            entries = self._entries(self._node(nid))
            require(part in entries, path)
            nid = entries[part]
        return self._node(nid)

    def listdir(self, path):
        return sorted(self._entries(self._find(path)))

    def open(self, path):
        """파일을 읽기 전용 스트림으로 연다(seek 가능)."""
        node = self._find(path)
        require(node[1] >> 4 == FILE, path)
        size, = struct.unpack_from("<Q", node, 16)
        if node[3] & INLINE_DATA:
            at, count = self._room(node)
            require(size <= 4 * (count - 1), path)
            return io.BytesIO(node[at + 4:at + 4 + size])
        return io.BufferedReader(F2fsFile(self.at, self._blocks(node), size), 1 << 20)

    def read(self, path):
        return self.open(path).read()


class F2fsFile(io.RawIOBase):
    def __init__(self, at, blocks, size):
        self.at, self.blocks, self.size, self.pos = at, blocks, size, 0

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset + (0, self.pos, self.size)[whence]
        return self.pos

    def readinto(self, buffer):
        done, want = 0, max(0, min(len(buffer), self.size - self.pos))
        while done < want:
            i, skip = divmod(self.pos, BLOCK)
            run = 1  # 이어진 블록은 한 번에 읽는다
            while run * BLOCK - skip < want - done and self.blocks[i] and self.blocks[i + run] == self.blocks[i] + run:
                run += 1
            n = min(run * BLOCK - skip, want - done)
            buffer[done:done + n] = self.at(self.blocks[i] * BLOCK + skip, n) if self.blocks[i] else bytes(n)
            done += n
            self.pos += n
        return done
