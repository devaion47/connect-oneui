import contextlib
import io
import json
import os
import stat
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.i18n import set_language  # noqa: E402
import brom_unlock as brom
import ext4img
from ext4_writer import Node, write_image  # noqa: E402
from test_f2fs import f2fs_image  # noqa: E402

USER_SIZE = 64 << 20
PART_SIZE = 1 << 20
SECCFG_LBA, VBMETA_LBA, USERDATA_LBA = 4096, 8192, 16384


def seccfg(lock, verity=0, digest=b"\x11" * 32):
    head = struct.pack("<7I", 0x4D4D4D4D, 4, 0x3C, lock, verity, 0, 0x45454545)
    return (head + digest).ljust(PART_SIZE, b"\0")


def gpt_header(entries, backup_lba):
    head = bytearray(92)
    struct.pack_into("<8sII", head, 0, b"EFI PART", 0x10000, 92)
    struct.pack_into("<QQ", head, 24, 1, backup_lba)
    struct.pack_into("<QIII", head, 72, 2, len(entries) // 128, 128, zlib.crc32(entries))
    struct.pack_into("<I", head, 16, zlib.crc32(bytes(head)))
    return bytes(head)


def entry(name, first_lba):
    last_lba = first_lba + PART_SIZE // 512 - 1
    return b"\x01" * 32 + struct.pack("<QQQ", first_lba, last_lba, 0) + name.encode("utf-16le").ljust(72, b"\0")


class BackupCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        set_language("ko")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = Path(tmp.name)
        size = patch.object(brom, "USER_SIZE", USER_SIZE)
        size.start()
        self.addCleanup(size.stop)
        self.vbmeta = b"AVB0".ljust(PART_SIZE, b"\x22")
        self.write(seccfg(1))

    def write(self, device_seccfg, saved_seccfg=None):
        entries = (entry("seccfg", SECCFG_LBA) + entry("vbmeta_a", VBMETA_LBA)
                   + entry("userdata", USERDATA_LBA)).ljust(128 * 8, b"\0")
        backup_lba = USER_SIZE // 512 - 1
        with open(self.session / "emmc_user_full.bin", "wb") as user:
            user.truncate(USER_SIZE)
            for offset, data in ((0x200, gpt_header(entries, backup_lba)), (0x400, entries),
                                 (SECCFG_LBA * 512, device_seccfg), (VBMETA_LBA * 512, self.vbmeta),
                                 (backup_lba * 512, b"EFI PART")):
                user.seek(offset)
                user.write(data)
        (self.session / "seccfg-before.bin").write_bytes(saved_seccfg or device_seccfg)
        (self.session / "stock-vbmeta_a.bin").write_bytes(self.vbmeta)
        (self.session / "preloader_fixture.bin").write_bytes(b"fixture")
        for name in ("emmc_boot1.bin", "emmc_boot2.bin"):
            (self.session / name).write_bytes(b"EMMC_BOOT".ljust(brom.BOOT_SIZE, b"\0"))

    def check(self, call, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                call(*args, **kwargs)
            except SystemExit as stop:
                return stop.code, out.getvalue()
            except ValueError as error:
                return str(error), out.getvalue()
        return 0, out.getvalue()

    def test_locked_backup_passes(self):
        code, out = self.check(brom.check_backup, self.session, expect_lock=(1, 0))
        self.assertEqual(code, 0, out)
        self.assertIn("파티션 3개", out)
        self.assertNotIn("실패", out)
        self.assertNotIn("userdata", out)  # 전체 백업에는 제외 표시가 없다

    def test_skipped_userdata_marker_must_match_gpt(self):
        marker = self.session / brom.SKIP_MARKER
        marker.write_text(json.dumps({"partition": "userdata", "offset": USERDATA_LBA * 512, "length": PART_SIZE}))
        code, out = self.check(brom.check_backup, self.session)
        self.assertEqual(code, 0, out)
        self.assertIn("userdata 제외 표시가 GPT와 맞아요", out)
        marker.write_text(json.dumps({"partition": "userdata", "offset": 0, "length": PART_SIZE}))
        code, out = self.check(brom.check_backup, self.session)
        self.assertEqual(code, 1)
        self.assertIn("실패  userdata 제외 표시", out)


    def test_already_unlocked_backup_is_not_an_unlock_precondition(self):
        self.write(seccfg(3))
        self.assertEqual(self.check(brom.check_backup, self.session)[0], 0)
        code, out = self.check(brom.check_backup, self.session, expect_lock=(1, 0))
        self.assertEqual(code, 1)
        self.assertIn("실패  언락 전 상태", out)

    def test_saved_seccfg_must_match_user_image(self):
        self.write(seccfg(1), saved_seccfg=seccfg(1, digest=b"\x33" * 32))
        code, out = self.check(brom.check_backup, self.session)
        self.assertEqual(code, 1)
        self.assertIn("실패  USER 사본 안의 seccfg", out)

    def test_truncated_user_image(self):
        with open(self.session / "emmc_user_full.bin", "r+b") as user:
            user.truncate(USER_SIZE - 512)
        code, out = self.check(brom.check_backup, self.session)
        self.assertEqual(code, 1)
        self.assertIn("실패  emmc_user_full.bin", out)

    def test_corrupt_gpt_entries(self):
        with open(self.session / "emmc_user_full.bin", "r+b") as user:
            user.seek(0x400 + 56)  # 첫 항목의 이름
            user.write(b"x")
        code, _ = self.check(brom.check_backup, self.session)
        self.assertEqual(code, "GPT 항목 CRC가 맞지 않아요.")

    def test_unlocked_readback(self):
        (self.session / "seccfg-after.bin").write_bytes(seccfg(3, digest=b"\x44" * 32))
        self.assertEqual(self.check(brom.check_unlocked, self.session)[0], 0)

    def test_readback_still_locked(self):
        (self.session / "seccfg-after.bin").write_bytes(seccfg(1))
        self.assertEqual(self.check(brom.check_unlocked, self.session)[0], 1)

    def test_readback_changed_outside_lock_fields(self):
        (self.session / "seccfg-after.bin").write_bytes(seccfg(3)[:-1] + b"\x01")
        code, out = self.check(brom.check_unlocked, self.session)
        self.assertEqual(code, 1)
        self.assertIn("실패  lock state와 해시 구간", out)


class SkipUserdata(unittest.TestCase):
    """userdata를 뺀 USER 사본: 앞뒤만 읽고 같은 크기에 userdata 구간만 0으로 둔다."""

    @classmethod
    def setUpClass(cls):
        set_language("ko")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)  # mtkclient 자식은 세션 폴더에서 돈다
        self.addCleanup(os.chdir, cwd)
        self.dir = Path(tmp.name)
        self.flash = bytes(range(256)) * (USER_SIZE // 256)
        self.reads = []

    def handler(self, start_lba=USERDATA_LBA, sectors=PART_SIZE // 512, short=None):
        def da_ro(start, length, filename, parttype):
            self.reads.append((start, length, parttype))
            data = self.flash[start:start + length]
            if short == start:
                data = data[:-512]
            Path(filename).write_bytes(data)
            return True
        gpt = SimpleNamespace(partentries=[SimpleNamespace(name="seccfg", sector=SECCFG_LBA, sectors=2048),
                                           SimpleNamespace(name="userdata", sector=start_lba, sectors=sectors)])
        daloader = SimpleNamespace(get_gpt=lambda: (b"", gpt),
                                   daconfig=SimpleNamespace(storage=SimpleNamespace(flashsize=USER_SIZE)))
        return SimpleNamespace(mtk=SimpleNamespace(daloader=daloader), config=SimpleNamespace(pagesize=512),
                               da_ro=da_ro, error=lambda message: print(message))

    def run_dump(self, handler, sparse=True):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(brom, "supports_sparse", return_value=sparse):
            try:
                brom.dump_user_without_userdata(handler, "./emmc_user_full.bin")
            except SystemExit as stop:
                return stop.code, out.getvalue()
        return 0, out.getvalue()

    def test_reads_around_userdata_and_zeroes_it(self):
        code, out = self.run_dump(self.handler())
        self.assertEqual(code, 0, out)
        start, end = USERDATA_LBA * 512, USERDATA_LBA * 512 + PART_SIZE
        self.assertEqual(self.reads, [(0, start, "user"), (end, USER_SIZE - end, "user")])
        image = (self.dir / "emmc_user_full.bin").read_bytes()
        self.assertEqual(len(image), USER_SIZE)
        self.assertEqual(image[:start], self.flash[:start])
        self.assertEqual(image[start:end], bytes(PART_SIZE))
        self.assertEqual(image[end:], self.flash[end:])
        self.assertEqual(json.loads((self.dir / brom.SKIP_MARKER).read_text()),
                         {"partition": "userdata", "offset": start, "length": PART_SIZE, "sparse": True})
        self.assertFalse((self.dir / "emmc_user_full.bin.tail").exists())
        self.assertNotIn("0 채우기", out)  # 희소 파일이 되는 디스크는 따로 채우지 않는다

    def test_fills_zeros_when_sparse_mark_is_refused(self):
        """희소 파일이 된다고 봤어도 사본에 희소 표시(NTFS)를 하지 못하면 직접 0으로 채운다."""
        with patch.object(brom, "set_sparse", return_value=False):
            code, out = self.run_dump(self.handler())
        self.assertEqual(code, 0, out)
        start, end = USERDATA_LBA * 512, USERDATA_LBA * 512 + PART_SIZE
        image = (self.dir / "emmc_user_full.bin").read_bytes()
        self.assertEqual((len(image), image[start:end]), (USER_SIZE, bytes(PART_SIZE)))
        self.assertEqual(image[end:], self.flash[end:])
        self.assertIn("0 채우기", out)

    def test_fills_zeros_with_progress_without_sparse_files(self):
        """exFAT처럼 희소 파일이 안 되는 디스크는 userdata 구간을 직접 0으로 채우며 진행을 알린다."""
        code, out = self.run_dump(self.handler(), sparse=False)
        self.assertEqual(code, 0, out)
        start, end = USERDATA_LBA * 512, USERDATA_LBA * 512 + PART_SIZE
        image = (self.dir / "emmc_user_full.bin").read_bytes()
        self.assertEqual(len(image), USER_SIZE)
        self.assertEqual(image[:start], self.flash[:start])
        self.assertEqual(image[start:end], bytes(PART_SIZE))
        self.assertEqual(image[end:], self.flash[end:])
        self.assertFalse(json.loads((self.dir / brom.SKIP_MARKER).read_text())["sparse"])
        self.assertIn("0으로 채워요", out)
        self.assertIn("0 채우기 0.0/0.0GiB", out)  # 1MiB라 GiB로는 0.0

    def test_fill_zeros_reports_every_gib(self):
        buf = io.BytesIO()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            brom.fill_zeros(buf, 10, 10 + 5 * 1024, chunk=1024, every=2048)
        self.assertEqual(buf.getvalue(), bytes(10 + 5 * 1024))
        self.assertEqual(out.getvalue().count("0 채우기"), 3)  # 2KiB, 4KiB, 마지막

    def test_userdata_at_the_end_needs_no_tail(self):
        sectors = (USER_SIZE - USERDATA_LBA * 512) // 512
        code, _ = self.run_dump(self.handler(sectors=sectors))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.reads), 1)
        self.assertEqual((self.dir / "emmc_user_full.bin").stat().st_size, USER_SIZE)

    def test_short_read_stops(self):
        code, out = self.run_dump(self.handler(short=USERDATA_LBA * 512 + PART_SIZE))
        self.assertEqual(code, 7)
        self.assertIn("다 읽지 못했어요", out)

    def test_missing_userdata_stops_before_reading(self):
        code, _ = self.run_dump(self.handler(sectors=0))
        self.assertEqual(code, 6)
        self.assertEqual(self.reads, [])


class CommandLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        set_language("ko")

    def run_main(self, *argv):
        err = io.StringIO()
        with patch.object(sys, "argv", ["brom_unlock.py", *argv]), contextlib.redirect_stderr(err), \
                patch.object(brom, "device_stage", side_effect=AssertionError("기기 단계에 닿으면 안 된다")):
            with self.assertRaises(SystemExit) as stop:
                brom.main()
        return stop.exception.code

    def test_backup_refuses_to_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "seccfg-before.bin").write_bytes(b"kept")
            self.assertIn("덮어쓰지 않아요", self.run_main("backup", "--session", tmp))
            self.assertEqual((Path(tmp) / "seccfg-before.bin").read_bytes(), b"kept")

    def test_backup_refuses_when_skip_marker_is_left(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / brom.SKIP_MARKER).write_text("{}")
            self.assertIn(brom.SKIP_MARKER, self.run_main("backup", "--session", tmp, "--skip-userdata"))

    def test_unlock_needs_exact_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn("--confirm", self.run_main("unlock", "--session", tmp, "--confirm", "yes"))

    def test_unlock_keeps_previous_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "seccfg-after.bin").write_bytes(b"kept")
            code = self.run_main("unlock", "--session", tmp, "--confirm", brom.CONFIRM)
            self.assertIn("seccfg-after.bin이 이미 있어요", code)


class BootLog(unittest.TestCase):
    """부팅하지 않은 진단용 빌드의 기록을 단말에서 읽어 온다."""

    @classmethod
    def setUpClass(cls):
        set_language("ko")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name) / "bootlogs" / "one"

    def fetch(self, metadata, code=0):
        """단말 대신 metadata 사본을 주고 logs를 돌린다. (종료 값, 출력)을 돌려준다."""
        def device_stage(folder, phase):
            self.assertEqual(phase, "logs")
            if metadata is not None:
                (folder / "metadata.bin").write_bytes(metadata)
            return code
        out = io.StringIO()
        with patch.object(sys, "argv", ["brom_unlock.py", "logs", "--session", str(self.folder)]), contextlib.redirect_stdout(out), \
                patch.object(brom, "device_stage", device_stage), self.assertRaises(SystemExit) as stop:
            brom.main()
        return stop.exception.code, out.getvalue()

    def f2fs(self, files):
        """단말의 /metadata처럼 짧은 파일과 폴더가 아이노드 안에 있는 F2FS."""
        return f2fs_image(files, 864, inline=0x21, extra=36, xattr=50, inside=True)

    def ext4(self, files):
        """저널이 있고, 전원이 끊겨 정리되지 않은 ext4."""
        root, image = Node(stat.S_IFDIR | 0o771, 0, 1000, {}), Path(self.tmp.name) / "metadata.img"
        for path, data in files.items():
            node = root
            *folders, name = path.split("/")[1:]
            for part in folders:
                node = node.children.setdefault(part.encode(), Node(stat.S_IFDIR | 0o700, 0, 0, {}))
            node.children[name.encode()] = Node(stat.S_IFREG | 0o600, 0, 0, {}, data)
        write_image(root, image, 1 << 20)
        data = bytearray(image.read_bytes())
        # has_journal과 이 도구가 모르는 compat, needs_recovery, metadata_csum. 읽기만 할 때는 문제가 되지 않는다.
        for offset, flags in ((92, 0x1004), (96, 0x4), (100, 0x400)):
            struct.pack_into("<I", data, 1024 + offset, struct.unpack_from("<I", data, 1024 + offset)[0] | flags)
        return bytes(data)

    def test_only_reads(self):
        """단말에 쓰는 명령이 섞이지 않는다."""
        self.assertTrue(brom.COMMANDS["logs"])
        for line in brom.COMMANDS["logs"]:
            self.assertRegex(line, r"^r (metadata|expdb) \./\1\.bin$")

    def test_log_is_taken_out_of_the_copy(self):
        long = b"kernel two\n" * 900
        for make in (self.f2fs, self.ext4):
            with self.subTest(make.__name__):
                self.folder = Path(self.tmp.name) / "bootlogs" / make.__name__
                image = make({"/npay-log/current/dmesg.txt": long, "/npay-log/previous/dmesg.txt": b"kernel one\n",
                              "/vold/metadata_encryption/key/secdiscardable": b"secret"})
                code, out = self.fetch(image)
                self.assertEqual(code, 0)
                self.assertEqual((self.folder / "npay-log/current/dmesg.txt").read_bytes(), long)
                self.assertEqual((self.folder / "npay-log/previous/dmesg.txt").read_bytes(), b"kernel one\n")
                self.assertFalse((self.folder / "vold").exists())  # 암호화 키는 꺼내지 않는다
                self.assertEqual((self.folder / "metadata.bin").read_bytes(), image)  # 사본은 고치지 않는다
                self.assertIn(str(self.folder / "npay-log"), out)

    def test_file_cut_off_in_the_middle_does_not_hide_the_others(self):
        """쓰던 중에 전원이 끊겨 읽히지 않는 파일이 있어도 나머지는 꺼낸다."""
        files = {"/npay-log/current/a.txt": b"A" * 9000, "/npay-log/current/b.txt": b"b\n"}
        ext4 = bytearray(self.ext4(files))
        with ext4img.Ext4Image(Path(self.tmp.name) / "metadata.img") as fs:
            node = fs.inode(fs.lookup("/npay-log/current/a.txt"))
            ext4[fs._inode_offset(node.ino) + 40] ^= 0xFF  # extent 머리의 표시
        f2fs = bytearray(self.f2fs(files))
        a = next(at for at in range(0, len(f2fs), 4096) if f2fs[at:at + 4] == b"\xa4\x81\0\x21")  # a.txt의 아이노드
        f2fs[a + 4072] ^= 0xFF  # 꼬리의 노드 번호
        for name, image in (("ext4", ext4), ("f2fs", f2fs)):
            with self.subTest(name):
                self.folder = Path(self.tmp.name) / "bootlogs" / name
                code, out = self.fetch(bytes(image))
                self.assertEqual((code, [p.name for p in (self.folder / "npay-log/current").iterdir()]), (0, ["b.txt"]))
                self.assertIn("current/a.txt", out)

    def test_files_belong_to_the_user_after_sudo(self):
        """macOS에서는 sudo로 읽으므로, 꺼낸 기록까지 사용자의 것으로 돌려준다."""
        owned = []
        with patch.dict(os.environ, {"SUDO_UID": "501", "SUDO_GID": "20"}), \
                patch.object(brom.os, "chown", lambda path, *owner: owned.append((Path(path), owner)), create=True):
            self.fetch(self.f2fs({"/npay-log/current/dmesg.txt": b"x"}))
        for path in (self.folder, self.folder / "npay-log", self.folder / "npay-log/current/dmesg.txt"):
            self.assertIn((path, (501, 20)), owned)

    def test_copy_stays_when_there_is_no_log(self):
        """기록을 시작하기 전에 멈췄거나 읽지 못하는 형식이면, 사본만 남기고 그렇게 말한다."""
        for image in (self.f2fs({"/vold/x": b"x"}), self.ext4({"/vold/x": b"x"}), bytes(1 << 20)):
            with self.subTest(size=len(image)):
                code, out = self.fetch(image)
                self.assertEqual(code, 0)
                self.assertTrue((self.folder / "metadata.bin").exists())
                self.assertFalse((self.folder / "npay-log").exists())
                self.assertIn("metadata.bin", out)

    def test_nothing_read_is_a_failure(self):
        for code in (0, 2):
            self.assertTrue(self.fetch(None, code)[0])



class MtkChild(unittest.TestCase):
    def test_waits_for_usb_with_mtkclient_backend(self):
        """남은 0E8D 장치를 기다릴 때도 mtkclient에 든 libusb를 쓴다. Windows에서 NoBackendError로 probe가 끝났다."""
        import enter_fastboot
        # run_mtkclient처럼 FUSE 경로를 끄고 불러온다. 블록이 끝나면 불러온 mtkclient 모듈과 바꾼 클래스가 사라진다.
        with patch.dict(sys.modules, {"mfusepy": None}):
            try:  # mtkclient는 import할 때 sys.stdout을 떼어 다시 감싸므로 그동안 테스트 출력을 비켜 둔다.
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    import usb.core
                    import mtkclient.mtk
                    import mtkclient.Library.DA.mtk_da_handler  # noqa: F401
            except ImportError:
                self.skipTest("mtkclient 없음")
            backend, seen = object(), []
            device = usb.core.Device
            # Windows에서 mtkclient가 감싼 출력처럼 \n을 \r\n으로 바꾸고 쌓아 두는 래퍼
            raw = io.BytesIO()
            wrapped = io.TextIOWrapper(raw, encoding="utf-8", newline="\r\n")
            with patch.object(enter_fastboot, "libusb_backend", return_value=backend), \
                    patch.object(usb.core, "find", side_effect=lambda **kw: seen.append(kw)), \
                    patch.object(device, "is_kernel_driver_active", device.is_kernel_driver_active), \
                    patch.object(mtkclient.mtk, "main") as mtk_main, \
                    patch.object(sys, "argv", ["brom_unlock.py"]), patch.dict(os.environ, {brom.SKIP_ENV: ""}), \
                    patch.object(sys, "stdout", wrapped), patch.object(sys, "stderr", io.StringIO()):
                brom.run_mtkclient("commands.txt")
                print("DA 보내기")
                self.assertTrue(raw.getvalue().endswith("DA 보내기\n".encode()))  # \r\n이 아니고 바로 나간다
        self.assertEqual(seen, [{"idVendor": 0x0E8D, "backend": backend}])
        mtk_main.assert_called_once()

if __name__ == "__main__":
    unittest.main()
