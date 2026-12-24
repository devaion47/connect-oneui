"""scripts/ext4_writer.py의 호스트 테스트. 작은 트리를 이미지로 쓰고 ext4img.Ext4Image로 다시 읽어 견준다.

쓴 이미지는 모두 Ext4Image의 자체 검사를 거치고, e2fsck가 있으면 그것도 거친다. e2fsprogs가 없는 Windows에서도
debugfs로 읽는 테스트만 빼고 모두 돈다.
"""
import hashlib
import random
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / "app" / "scripts")]
import ext4_writer  # noqa: E402
from ext4_writer import Node, pieces, write_image  # noqa: E402
from ext4img import Ext4Image  # noqa: E402
from odin import FirmwareError  # noqa: E402
from test_ext4img import TOOLS  # noqa: E402

SECURITY = 6
LABEL = {"selinux": b"u:object_r:system_file:s0\0"}
CAPABILITY = {"capability": struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0)}


def folder(children, mode=0o755, uid=0, gid=0, xattrs=LABEL):
    node = Node(stat.S_IFDIR | mode, uid, gid, xattrs)
    node.children.update(children)
    return node


def file(data, mode=0o644, uid=0, gid=0, xattrs=LABEL, size=None):
    return Node(stat.S_IFREG | mode, uid, gid, xattrs, data, size)


def link(target):
    return Node(stat.S_IFLNK | 0o777, 0, 0, LABEL, target)


def in_pieces(data, step=1000):
    """data를 step바이트씩 주는 함수. 마지막에 빈 조각이 올 수 있다."""
    return lambda: (data[at:at + step] for at in range(0, len(data) + step, step))


def contents(fs, inode):
    """파일의 내용이나 링크의 대상. 60바이트보다 짧은 대상은 아이노드 안에 있다."""
    if inode.kind == stat.S_IFLNK and inode.size < 60:
        return bytes(inode.raw[40:40 + inode.size])
    return b"".join(fs.read_block(start, count) for _, start, count, _ in fs.extents(inode)[0])[:inode.size]


class WriterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.image = Path(self.tmp.name) / "fs.img"

    def write(self, root, free=1 << 20, **more):
        """root를 쓰고, 흠이 없는지와 다시 읽은 트리가 root와 같은지 본다."""
        self.assertEqual(write_image(root, self.image, free, **more), self.image.stat().st_size)
        self.check()
        with Ext4Image(self.image) as fs:
            self.assert_same(fs, root)

    def check(self, *options):
        if TOOLS["e2fsck"]:
            r = subprocess.run([TOOLS["e2fsck"], "-fn", *options, self.image], capture_output=True, text=True,
                               errors="replace")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with Ext4Image(self.image) as fs:
            fs.check()

    def assert_same(self, fs, node, path="/"):
        inode = fs.inode(fs.lookup(path))
        self.assertEqual((inode.mode, inode.uid, inode.gid, inode.size),
                         (node.mode, node.uid, node.gid, node.size), path)
        self.assertEqual(inode.xattrs(), [(SECURITY, k.encode(), v) for k, v in sorted(node.xattrs.items())], path)
        if node.is_dir:
            self.assertEqual(fs.listdir(path), [name.decode() for name in sorted(node.children)], path)
            for name, child in node.children.items():
                self.assert_same(fs, child, f"{path.rstrip('/')}/{name.decode()}")
        else:
            self.assertEqual(contents(fs, inode), b"".join(pieces(node)), path)

    def test_files_around_the_block_size(self):
        """내용을 통째로도, 조각으로 나누어서도 넣는다. 진행 알림은 파일 내용의 크기와 맞는다."""
        files = {}
        for size in (0, 1, 4095, 4096, 4097, 8192, 20000):
            data = random.Random(size).randbytes(size)
            files.update({b"whole-%d" % size: file(data), b"pieces-%d" % size: file(in_pieces(data), size=size)})
        seen = []
        self.write(folder({**files, b"link": link(b"/" + b"l" * 99)}), progress=SimpleNamespace(add=seen.append))
        self.assertEqual(sum(seen), sum(node.size for node in files.values()))

    def test_links_around_sixty_bytes(self):
        """60바이트보다 짧은 대상은 아이노드에, 나머지는 블록 하나에 들어간다."""
        blocks = {1: 0, 59: 0, 60: 8, 61: 8, 4095: 8}  # i_blocks는 512바이트 단위다
        self.write(folder({b"%d" % size: link(b"/" + b"t" * (size - 1)) for size in blocks}))
        with Ext4Image(self.image) as fs:
            self.assertEqual({size: fs.inode(fs.lookup(f"/{size}")).blocks for size in blocks}, blocks)

    def test_nested_folders_owners_and_attributes(self):
        """uid와 gid는 16비트를 넘어도 남고, 라벨과 capability는 함께 들어간다."""
        deep = folder({b"deeper": folder({b"leaf": file(b"leaf")}, 0o1771, 1000, 1036)}, 0o2750, 2000, 65536)
        tool = file(b"tool", 0o4755, 70000, 0xFFFFFFFE, {**LABEL, **CAPABILITY})
        bare = file(b"bare", xattrs={})
        self.write(folder({b"deep": deep, b"tool": tool, b"bare": bare, b"empty": folder({})}, 0o751, 1, 2))

    def test_folder_over_several_blocks(self):
        """대소문자만 다른 이름, 가장 긴 이름, 한글 이름도 섞는다."""
        names = [letter * (i % 60 + 1) + b"%03d" % i for letter in (b"N", b"n") for i in range(200)]
        root = folder({name: file(name) for name in [*names, b"z" * 255, "한글 이름".encode(), b"-"]})
        self.write(folder({b"sub": root}))
        self.assertGreater(root.size, 3 * 4096)

    def test_folder_that_fills_its_block(self):
        """항목이 4096바이트를 꼭 채우면 한 블록이고, 이름이 하나 더 있으면 두 블록이다."""
        names = [b"%08d" % i for i in range(253)] + [b"x001", b"x002"]  # 16 * 253 + 12 * 2, 그리고 "."과 ".."이 24바이트
        for more, size in (([], 4096), ([b"y"], 8192)):
            root = folder({name: file(b"") for name in names + more})
            self.write(root)
            self.assertEqual(root.size, size)

    def test_attributes_up_to_the_end_of_the_inode(self):
        """아이노드를 꽉 채우는 320바이트 값은 들어가고, 1바이트만 길어도 거절한다."""
        self.write(folder({b"f": file(b"", xattrs={"selinux": b"s" * 320})}))
        with self.assertRaises(FirmwareError):
            write_image(folder({b"f": file(b"", xattrs={"selinux": b"s" * 321})}), self.image, 0)
        for xattrs in ({"selinux": b"s" * 5000}, {f"name{i}": b"" for i in range(30)}):
            with self.subTest(len(xattrs)), self.assertRaises(FirmwareError):
                write_image(folder({b"f": file(b"", xattrs=xattrs)}), self.image, 0)

    def test_wrong_size_is_refused(self):
        """적은 크기와 내용의 길이가 다르면 같은 블록 안에서라도 멈춘다."""
        for length, size in ((3, 0), (100, 99), (100, 101), (100, 5000), (5000, 100), (4097, 4096), (4096, 4097)):
            for data in (b"x" * length, in_pieces(b"x" * length)):
                with self.subTest(length=length, size=size), self.assertRaises(FirmwareError):
                    write_image(folder({b"f": file(data, size=size)}), self.image, 0)
        for size in (5, 20):  # 짧은 링크의 내용은 아이노드 안에 있다
            target = link(b"/system/lib")
            target.size = size
            with self.subTest(link=size), self.assertRaises(FirmwareError):
                write_image(folder({b"l": target}), self.image, 0)

    def test_node_under_two_names_is_refused(self):
        """하드 링크는 쓰지 않는다. 노드 하나를 두 곳에 넣으면 아이노드가 둘이 되어 이미지가 깨진다."""
        same = file(b"shared")
        with self.assertRaises(FirmwareError):
            write_image(folder({b"a": same, b"b": same}), self.image, 0)

    def test_many_small_files(self):
        """아이노드 비트맵은 그룹마다 블록 하나라, 파일이 32768개를 넘으면 자리가 남아도 그룹을 늘린다."""
        write_image(folder({b"%d" % i: file(b"") for i in range(33000)}), self.image, 0)
        self.check()

    def test_file_over_two_groups(self):
        """128MB인 그룹의 끝을 넘는 파일은 다음 그룹의 비트맵과 아이노드 표 뒤에서 이어진다."""
        step, count = 4 << 20, 33
        root = folder({b"big": file(lambda: (bytes([i + 1]) * step for i in range(count)), size=count * step)})
        write_image(root, self.image, 0)
        self.check()
        with Ext4Image(self.image) as fs:
            runs = fs.extents(fs.inode(fs.lookup("/big")))[0]
            self.assertEqual((len(runs), sum(length for _, _, length, _ in runs)), (2, count * step // 4096))
            for logical, start, length, _ in runs:
                for at in (0, length - 1):
                    self.assertEqual(fs.read_block(start + at), bytes([(logical + at) * 4096 // step + 1]) * 4096)

    def test_many_groups(self):
        """그룹을 256블록으로 줄여, 백업 슈퍼블록이 있는 그룹과 없는 그룹을 모두 지나는 이미지를 작게 만든다."""
        with mock.patch.object(ext4_writer, "BLOCKS_PER_GROUP", 256):
            self.write(folder({b"%d" % i: file(random.Random(i).randbytes(4096 * 200 + i)) for i in range(6)}), 5 << 20)
            with Ext4Image(self.image) as fs:
                self.assertGreater(fs.groups, 9)
            for group in (1, 3, 5, 7, 9):
                self.check("-b", str(256 * group), "-B", "4096")  # 백업 슈퍼블록으로도 열린다
            with self.assertRaises(FirmwareError):  # 조각이 다섯이면 아이노드에 적을 수 없다
                write_image(folder({b"f": file(bytes(4096 * 1100))}), self.image, 0)

    def test_last_group_holds_its_own_tables(self):
        """데이터가 그룹을 막 넘치는 크기에서도 마지막 그룹에 비트맵과 아이노드 표가 들어간다."""
        groups = set()
        with mock.patch.object(ext4_writer, "BLOCKS_PER_GROUP", 256):
            for blocks in range(236, 256):
                self.write(folder({}), blocks * 4096, spare_inodes=64)
                with Ext4Image(self.image) as fs:
                    groups.add(fs.groups)
                    self.assertGreaterEqual(fs.sb_free_blocks(), blocks)
        self.assertEqual(groups, {1, 2})

    def test_free_space_takes_more_files(self):
        """빌드가 하듯 Ext4Image로 폴더와 파일을 더해 남긴 자리를 다 쓴다."""
        data, label = random.Random(1).randbytes(1 << 20), LABEL["selinux"]
        self.write(folder({b"system": folder({b"old": file(b"old")})}), 4096 + len(data), spare_inodes=2)
        with Ext4Image(self.image) as fs:
            fs.mkdir("/system/new", 0o755, label)
            fs.write("/system/new/big", data, 0o644, label)
            fs.flush()
        self.check()
        with Ext4Image(self.image) as fs:
            self.assertEqual((fs.read("/system/new/big"), fs.read("/system/old")), (data, b"old"))

    def test_same_tree_gives_the_same_bytes(self):
        """넣은 순서와 상관없이 바이트까지 같다. 이 해시가 바뀌면 build_rom.REFERENCES의 One UI 이미지도 바뀐 것이다."""
        def tree(order):
            xattrs = dict([*LABEL.items(), *CAPABILITY.items()][::order])
            rows = [(b"tool", file(in_pieces(b"tool" * 2000), 0o755, 0, 2000, xattrs, 8000)), (b"Tool", file(b"")),
                    (b"lib", folder({b"x": file(b"x" * 4096)})), (b"near", link(b"/lib")),
                    (b"far", link(b"/" + b"f" * 80))]
            return folder(dict(rows[::order]))

        first = tree(1)
        for root in (first, tree(-1), first):  # 한 번 쓴 트리를 다시 써도 같다
            self.write(root)
            self.assertEqual(hashlib.sha256(self.image.read_bytes()).hexdigest(),
                             "a4e08e60e1b1404bd5e38b9c6dfdf1e0119123d36780aaf2f7785e1f72f02837")

    @unittest.skipIf(not TOOLS["debugfs"], "e2fsprogs 없음")
    def test_debugfs_reads_the_same(self):
        """ext4img.py와 상관없는 도구로도 같은 값이 읽힌다."""
        def debug(command):
            return subprocess.run([TOOLS["debugfs"], "-R", command, self.image], cwd=self.tmp.name, check=True,
                                  capture_output=True).stdout

        data, xattrs = random.Random(2).randbytes(5000), {**LABEL, **CAPABILITY}
        tool = file(in_pieces(data), 0o4750, 70000, 1 << 20, xattrs, len(data))
        self.write(folder({b"bin": folder({b"tool": tool}), b"near": link(b"/bin"), b"far": link(b"/" + b"f" * 80)}))
        found = " ".join(debug("stat /bin/tool").decode().split())
        for part in ("Type: regular Mode: 04750", "User: 70000 Group: 1048576", "Size: 5000", "Blockcount: 16"):
            self.assertIn(part, found)
        self.assertEqual((debug("cat /bin/tool"), debug("cat /far")), (data, b"/" + b"f" * 80))
        self.assertIn(b'Fast link dest: "/bin"', debug("stat /near"))
        for name, value in xattrs.items():
            debug(f"ea_get -f value /bin/tool security.{name}")
            self.assertEqual((Path(self.tmp.name) / "value").read_bytes(), value)


if __name__ == "__main__":
    unittest.main()
