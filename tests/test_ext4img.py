"""scripts/ext4img.py의 호스트 테스트. 작은 ext4 이미지를 mke2fs로 만들어 고친 뒤 e2fsck와 debugfs로 확인한다.

베이스 GSI와 같은 기능 조합(64bit·flex_bg·metadata_csum·저널 없음, uninit_bg)으로 만든다.
e2fsprogs가 없으면(Windows 등) 건너뛴다.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
import ext4img  # noqa: E402

SEARCH = os.pathsep.join([os.environ.get("PATH", ""), "/opt/homebrew/opt/e2fsprogs/sbin",
                          "/usr/local/opt/e2fsprogs/sbin", "/sbin", "/usr/sbin"])


def working(name):
    """PATH에 있어도 실행되지 않는 것(버전이 정해지지 않은 shim 등)은 건너뛰고 실제로 도는 것을 고른다."""
    for folder in SEARCH.split(os.pathsep):
        exe = shutil.which(name, path=folder) if folder else None
        if exe and subprocess.run([exe, "-V"], capture_output=True).returncode == 0:
            return exe
    return None


TOOLS = {name: working(name) for name in ("mke2fs", "debugfs", "e2fsck")}
FEATURES = "ext_attr,dir_index,filetype,extent,sparse_super,large_file,huge_file,uninit_bg,dir_nlink,extra_isize"
CTX = b"u:object_r:system_file:s0\0"
CAPABILITY = bytes.fromhex("0100000200100000") + bytes(12)  # cap_net_admin+ep


def metadata(fs, path):
    """아이노드에서 내용의 크기와 자리(i_size, i_blocks, i_block)를 뺀 나머지 바이트."""
    raw = bytearray(fs.inode(fs.lookup(path)).raw)
    for start, end in ((4, 8), (28, 32), (40, 100), (108, 112), (116, 118)):
        raw[start:end] = bytes(end - start)
    return bytes(raw)


def write_scattered(fs, path, data):
    """data를 이어지지 않은 블록에 쓴다. 이미지를 가득 채운 뒤 블록 하나짜리 파일을 하나 건너 비워 자리를 만든다.
    자리는 트리 블록까지 꼭 맞게 남긴다. data는 다섯 블록 이상이어야 한다(조각이 넷을 넘어야 트리 블록을 쓴다)."""
    holes = -(-len(data) // fs.block_size) + 1
    for i in range(2 * holes):
        fs.write(f"/system/f{i}", b"x", 0o644, CTX)
    fs.write("/system/rest", bytes(fs.sb_free_blocks() * fs.block_size), 0o644, CTX)
    for i in range(0, 2 * holes, 2):
        fs.rewrite(f"/system/f{i}", b"")
    fs.write(path, data, 0o600, CTX)
    fs.flush()


class ImagePathTest(unittest.TestCase):
    def test_windows_paths_are_refused(self):
        """Windows에서 Path(...)로 만든 \\system\\etc\\npay-hwtest는 이름 하나로 들어가 라벨 검사에서야 걸렸다."""
        self.assertEqual(str(ext4img.image_path("/system/etc/npay-hwtest")), "/system/etc/npay-hwtest")
        for bad in ("\\system\\etc\\npay-hwtest", "system/etc", Path("/system/etc")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ext4img.image_path(bad)


@unittest.skipIf(not all(TOOLS.values()), "e2fsprogs 없음")
class Ext4ImageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.img = Path(self.tmp.name) / "fs.img"
        self.make_image(256)

    def tearDown(self):
        self.tmp.cleanup()

    def make_image(self, inode_size):
        subprocess.run([TOOLS["mke2fs"], "-q", "-F", "-t", "ext2", "-O", "none", "-O", FEATURES, "-b", "4096",
                        "-I", str(inode_size), "-N", "2048", self.img, "16M"], check=True)
        self.debug("mkdir /system")

    def debug(self, *commands):
        script = Path(self.tmp.name) / "cmds"
        script.write_text("\n".join(commands) + "\n")
        subprocess.run([TOOLS["debugfs"], "-w", "-f", script, self.img], check=True, capture_output=True)

    def cat(self, path):
        return subprocess.run([TOOLS["debugfs"], "-R", f"cat {path}", self.img], check=True,
                              capture_output=True).stdout

    def fsck(self):
        r = subprocess.run([TOOLS["e2fsck"], "-fn", self.img], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_new_files_grow_directory(self):
        names = [f"file-with-a-fairly-long-name-{i:04d}.bin" for i in range(250)]  # 블록 하나를 넘긴다
        with ext4img.Ext4Image(self.img) as fs:
            fs.mkdir("/system/app", 0o755, CTX)
            for i, name in enumerate(names):
                fs.write(f"/system/app/{name}", bytes([i % 256]) * (i * 37), 0o644, CTX)
            fs.flush()
            fs.check()
            self.assertEqual(sorted(fs.listdir("/system/app")), sorted(names))
            st = fs.stat("/system/app")
            self.assertGreater(st["size"], 4096)
        self.fsck()
        self.assertEqual(self.cat(f"/system/app/{names[100]}"), bytes([100]) * 3700)

    def test_directory_that_needs_an_index_block(self):
        """디렉터리의 블록이 다섯 조각을 넘으면 트리 블록이 생기고, 그 블록도 i_blocks에 든다."""
        names = [f"{i:03d}".ljust(253, "n") for i in range(73)]  # 항목이 커서 블록 하나에 15개만 들어간다
        with ext4img.Ext4Image(self.img) as fs:
            fs.mkdir("/system/app", 0o755, CTX)
            for name in names:  # 파일의 블록이 디렉터리의 블록 사이에 끼어 조각이 난다
                fs.write(f"/system/app/{name}", b"x", 0o644, CTX)
            fs.flush()
            fs.check()
            extents, tree = fs.extents(fs.inode(fs.lookup("/system/app")))
            self.assertEqual((len(extents), len(tree)), (5, 1))
            self.assertEqual(sorted(fs.listdir("/system/app")), names)
        self.fsck()

    def test_fragmented_file_uses_index_block(self):
        # 빈 공간을 잘게 나눈다: 작은 파일을 채운 뒤 하나 건너 하나씩 지운다.
        blob = Path(self.tmp.name) / "blob"
        blob.write_bytes(b"x" * 4096 * 3)
        self.debug(*[f"write {blob} /system/f{i}" for i in range(1250)])
        self.debug(*[f"rm /system/f{i}" for i in range(0, 1250, 2)])
        data = os.urandom(4096 * 600)  # 남은 가장 큰 빈 구간보다 커서 여러 조각이 된다
        with ext4img.Ext4Image(self.img) as fs:
            fs.write("/system/big", data, 0o600, CTX)
            fs.flush()
            node = fs.inode(fs.lookup("/system/big"))
            extents, tree = fs.extents(node)
            self.assertGreater(len(extents), 4)
            self.assertEqual(len(tree), 1)
            self.assertEqual(fs.read("/system/big"), data)
            fs.check()
        self.fsck()
        self.assertEqual(self.cat("/system/big"), data)

    def test_replace_keeps_inode_and_sets_label(self):
        self.debug(f"write {__file__} /system/policy")
        with ext4img.Ext4Image(self.img) as fs:
            ino = fs.stat("/system/policy")["ino"]
            for data in (os.urandom(200_000), b"short", b""):
                fs.write("/system/policy", data, 0o644, b"u:object_r:sepolicy_file:s0\0", replace=True)
                fs.flush()
                st = fs.stat("/system/policy")
                self.assertEqual((st["ino"], st["size"], st["mode"]), (ino, len(data), 0o644))
                self.assertEqual(st["context"], b"u:object_r:sepolicy_file:s0\0")
                self.assertEqual(fs.read("/system/policy"), data)
                fs.check()
        self.fsck()
        out = subprocess.run([TOOLS["debugfs"], "-R", "stat /system/policy", self.img], capture_output=True,
                             text=True).stdout
        self.assertIn('security.selinux (28) = "u:object_r:sepolicy_file:s0\\000"', out)

    def test_rewrite_changes_only_the_content(self):
        """라벨과 capability가 함께 든 파일이다. 아이노드가 256바이트(LineageOS)면 확장 속성이 따로 블록 하나를 쓰고,
        512바이트(One UI 베이스, ext4_writer.py)면 안에 다 들어간다."""
        for inode_size in (256, 512):
            with self.subTest(inode_size=inode_size):
                self.make_image(inode_size)
                self.check_rewrite()

    def check_rewrite(self):
        for name, value in (("label", CTX), ("capability", CAPABILITY)):
            (Path(self.tmp.name) / name).write_bytes(value)
        self.debug(f"write {__file__} /system/tool", "sif /system/tool mode 0100750", "sif /system/tool uid 1000",
                   "sif /system/tool gid 2000", f"ea_set -f {self.tmp.name}/label /system/tool security.selinux",
                   f"ea_set -f {self.tmp.name}/capability /system/tool security.capability")
        with ext4img.Ext4Image(self.img) as fs:
            node, before = fs.inode(fs.lookup("/system/tool")), metadata(fs, "/system/tool")
            self.assertEqual((node.mode, node.uid, node.gid), (0o100750, 1000, 2000))
            self.assertEqual(CAPABILITY in before, not node.u32(104))  # 아이노드 안에 없으면 따로 쓴 블록에 있다
        for size in (50_000, 8192, 5, 0, 4097):  # 늘리기, 블록에 꼭 맞게, 줄이기, 비우기, 빈 파일에 다시 쓰기
            data = os.urandom(size)
            with self.subTest(size), ext4img.Ext4Image(self.img) as fs:
                fs.rewrite("/system/tool", data)
                fs.flush()
                fs.check()
                self.assertEqual(fs.inode(fs.lookup("/system/tool")).size, size)
                self.assertEqual(metadata(fs, "/system/tool"), before)
            self.fsck()
            self.assertEqual(self.cat("/system/tool"), data)
        out = subprocess.run([TOOLS["debugfs"], "-R", "ea_list /system/tool", self.img], capture_output=True,
                             text=True).stdout
        for name in ("security.selinux (26)", "security.capability (20)"):
            self.assertIn(name, out)

    def test_rewrite_of_a_scattered_file(self):
        """조각과 트리 블록을 모두 돌려주고, 그 자리에 다시 쓸 수 있다."""
        data = os.urandom(4096 * 5)
        with ext4img.Ext4Image(self.img) as fs:
            write_scattered(fs, "/system/big", b"old" * 6000)  # 다섯 블록
            self.assertEqual(fs.sb_free_blocks(), 0)
            fs.rewrite("/system/big", b"")
            self.assertEqual(fs.sb_free_blocks(), 6)
            fs.rewrite("/system/big", data)
            fs.flush()
            fs.check()
        self.fsck()
        self.assertEqual(self.cat("/system/big"), data)

    def test_rewrite_without_room_for_the_tree_block(self):
        """데이터가 들어갈 자리는 있지만 트리 블록의 자리가 없으면, 옛 내용을 덮어쓰기 전에 멈춘다."""
        data = os.urandom(4096 * 5)
        with ext4img.Ext4Image(self.img) as fs:
            write_scattered(fs, "/system/big", data)
        before = self.img.read_bytes()
        with ext4img.Ext4Image(self.img) as fs, self.assertRaises(ext4img.Ext4Error):
            fs.rewrite("/system/big", bytes(4096 * 6))
        self.assertTrue(self.img.read_bytes() == before)
        self.assertEqual(self.cat("/system/big"), data)

    def test_refused_rewrite_leaves_the_image_unchanged(self):
        self.debug(f"write {__file__} /system/file", "symlink /system/soft /system/file",
                   f"write {__file__} /system/hard", "link /system/hard /system/hard2",
                   "sif /system/hard links_count 2")
        before = self.img.read_bytes()
        with ext4img.Ext4Image(self.img) as fs:
            for path, data in (("/system/hard", b"new"), ("/system/soft", b"new"), ("/system", b"new"),
                               ("/system/none", b"new"), ("/system/file", bytes(32 << 20))):
                with self.subTest(path), self.assertRaises(ext4img.Ext4Error):
                    fs.rewrite(path, data)
        self.assertTrue(self.img.read_bytes() == before)
        self.fsck()

    def test_patch_changes_bytes_in_place(self):
        """첫 바이트, 경계에 걸친 곳, 마지막 바이트를 바꾼다. 블록마다 떨어져 있어 경계의 양쪽이 이미지에서는 이웃이 아니다."""
        data = os.urandom(4096 * 4 + 100)
        with ext4img.Ext4Image(self.img) as fs:
            write_scattered(fs, "/system/lib.so", data)
            extents, tree = fs.extents(fs.inode(fs.lookup("/system/lib.so")))
            self.assertEqual((len(extents), len(tree)), (5, 1))
        new, edits = bytearray(data), []
        for start, end in ((0, 1), (4096 - 6, 4096 + 4), (4096 * 3 - 1, 4096 * 3 + 1), (len(data) - 1, len(data))):
            new[start:end] = bytes(b ^ 0xFF for b in data[start:end])
            edits.append((start, data[start:end], bytes(new[start:end])))
        expected = bytearray(self.img.read_bytes())
        for logical, physical, _, _ in extents:
            piece = new[logical * 4096:(logical + 1) * 4096]
            expected[physical * 4096:physical * 4096 + len(piece)] = piece
        with ext4img.Ext4Image(self.img) as fs:
            fs.patch("/system/lib.so", edits)
        self.assertTrue(self.img.read_bytes() == expected)
        self.assertEqual(self.cat("/system/lib.so"), new)
        self.fsck()

    def test_patch_writes_nothing_unless_every_edit_fits(self):
        """oneui.py는 이 확인으로 다른 판의 펌웨어를 걸러낸다."""
        good = (0, b"abcd", b"ABCD")
        with ext4img.Ext4Image(self.img) as fs:
            fs.write("/system/lib.so", b"abcd" * 2000, 0o644, CTX)
            fs.flush()
            before = self.img.read_bytes()
            for why, bad in {"마지막 바이트가 다르다": (4096, b"abcx", b"ABCD"), "새 값이 짧다": (4, b"abcd", b"ABC"),
                             "새 값이 길다": (4, b"abcd", b"ABCDE"), "파일의 끝을 넘는다": (7999, b"d\0", b"DE"),
                             "파일의 블록을 벗어난다": (8192, b"\0", b"A"), "파일보다 앞이다": (-1, b"d", b"D")}.items():
                with self.subTest(why), self.assertRaises(ext4img.Ext4Error):
                    fs.patch("/system/lib.so", [good, bad])
            with self.subTest("폴더다"), self.assertRaises(ext4img.Ext4Error):  # 첫 바이트는 자기 아이노드 번호다
                fs.patch("/system", [(0, bytes([fs.stat("/system")["ino"]]), b"\0")])
        self.assertTrue(self.img.read_bytes() == before)
        self.fsck()

    def test_refuses_unknown_features(self):
        other = Path(self.tmp.name) / "csum.img"
        subprocess.run([TOOLS["mke2fs"], "-q", "-F", "-t", "ext4", "-O", "metadata_csum", "-b", "4096",
                        other, "16M"], check=True)
        with self.assertRaises(ext4img.Ext4Error):
            ext4img.Ext4Image(other)

    def test_no_space(self):
        with ext4img.Ext4Image(self.img) as fs:
            with self.assertRaises(ext4img.Ext4Error):
                fs.write("/system/huge", b"\0" * (32 << 20), 0o644, CTX)


if __name__ == "__main__":
    unittest.main()
