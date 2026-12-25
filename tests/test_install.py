import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import archive  # noqa: E402
from app.i18n import set_language  # noqa: E402
import install_rom as rom
from test_brom_unlock import entry, gpt_header  # noqa: E402


DEVICE_SYSTEM_BYTES = 1649479680


def sparse_file(path, size):
    """size 바이트짜리 빈 파일을 디스크를 거의 쓰지 않는 희소 파일로 만든다. 내용은 테스트가 읽지 않는다.
    Windows는 truncate로 늘리면 0을 실제로 써서(1.6GB, 31GB) 디스크를 채우므로 app.archive의 NTFS 희소 표시를 쓴다.
    희소 파일을 만들 수 없는 파일 시스템이면 그 테스트를 건너뛴다."""
    with open(path, "wb") as f:
        if not archive.set_sparse(f):
            raise unittest.SkipTest("희소 파일을 만들 수 없는 파일 시스템이에요")
        archive.set_size(f, size)


def user_image(path, metadata):
    """3단계의 USER 원본에서 설치가 읽는 부분만: GPT와 metadata 파티션의 앞부분."""
    entries = entry("metadata", 64).ljust(128 * 128, b"\0")
    path.write_bytes((bytes(512) + gpt_header(entries, 0).ljust(512, b"\0") + entries).ljust(64 * 512, b"\0") + metadata)


F2FS, EXT4 = bytes(1024) + b"\x10\x20\xf5\xf2", bytes(1080) + b"\x53\xef"


class Fake(rom.Device):
    def __init__(self, mode="no", unlocked="yes"):
        super().__init__("fixture")
        self.mode, self.unlocked = mode, unlocked
        self.size_a, self.snapshot = DEVICE_SYSTEM_BYTES, "none"
        self.ops = []
        self.fail = None
        self.gsi, self.room = "No GSI is installed", 1 << 40  # gsi wipe의 답(비우면 OKAY)과 system_a를 늘릴 수 있는 크기

    def present(self):
        return True

    def fb(self, *args, timeout=15, stream=False):
        if args[0] == "getvar":
            key = args[1]
            values = {"is-userspace": self.mode, "unlocked": self.unlocked,
                      "secure": "no", "product": "s1551_public_combo", "current-slot": "a",
                      "snapshot-update-status": self.snapshot, "is-logical:system_a": "yes",
                      "partition-type:system_a": "raw", "partition-size:vbmeta_a": "800000",
                      "partition-size:super": "240000000", "partition-size:system_a": hex(self.size_a)}
            return f"(bootloader) {key}: {values[key]}\nFinished. Total time: 0.001s\n"
        self.ops.append(args)
        if args[0] == self.fail:
            raise ValueError("injected transport failure")
        if args[0] == "gsi" and self.gsi:
            raise ValueError(f"FAILED (remote: '{self.gsi}')\nfastboot: error: Command failed")
        if args == ("reboot", "fastboot"):
            self.mode = "yes"
        elif args == ("reboot", "bootloader"):
            self.mode = "no"
        elif args[0] == "resize-logical-partition":
            if int(args[2]) > self.room:
                raise ValueError("FAILED (remote: 'Not enough space to resize partition')")
            self.size_a = int(args[2])
        elif args[0] == "-S":  # 진짜 fastboot는 쓰기 전에 파티션을 이미지 크기에 맞춘다
            self.size_a = Path(args[4]).stat().st_size
        return "OKAY"


class InstallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        set_language("en")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        (self.folder / "stock-vbmeta_a.bin").touch()
        user_image(self.folder / "emmc_user_full.bin", F2FS.ljust(4096, b"\0"))
        self.img = self.folder / "system.img"
        self.img.touch()
        sparse_file(self.folder / "stock-system_a.img", DEVICE_SYSTEM_BYTES)
        self.size = DEVICE_SYSTEM_BYTES + 4096
        sparse_file(self.img, self.size)
        self.device = Fake()
        self.limit = self.size

    def flash(self, action="install", confirm="ERASE-USERDATA:fixture", ota=False):
        rom.flash(self.device, action, self.img, self.folder, {"product": "s1551_public_combo"},
                  (["system_a"], self.limit), confirm, ota)

    def test_order(self):
        self.flash()
        self.assertEqual([c[0] for c in self.device.ops],
                         ["reboot", "gsi", "resize-logical-partition", "-S", "format:f2fs", "format:f2fs",
                          "reboot", "--disable-verity", "reboot"])
        self.assertEqual(self.device.ops[4:6], [("format:f2fs", "userdata"), ("format:f2fs", "metadata")])
        self.assertIn(("-S", "128M", "flash", "system_a", str(self.img)), self.device.ops)
        self.assertEqual(self.device.ops[-2][1:4], ("--disable-verification", "flash", "vbmeta_a"))

    def test_update_keeps_userdata(self):
        self.flash("update", "KEEP-USERDATA:fixture")
        self.assertEqual([c[0] for c in self.device.ops],
                         ["reboot", "gsi", "resize-logical-partition", "-S", "reboot", "--disable-verity", "reboot"])
        self.device = Fake()
        with self.assertRaises(ValueError):
            self.flash("update", "ERASE-USERDATA:fixture")
        self.assertEqual(self.device.ops, [])

    def update_only(self, action="update", confirm="KEEP-USERDATA:fixture"):
        rom.flash(self.device, action, self.img, None, None, None, confirm, True)

    def test_update_without_backups(self):
        """백업 없이 하는 업데이트는 system_a만 쓴다. One UI보다 작은 system_a면 쓰지 않고 다시 켠다."""
        with patch.object(rom, "SMALLEST", DEVICE_SYSTEM_BYTES):
            self.update_only("preflight")
            with self.assertRaises(ValueError):
                self.update_only(confirm="")
            with self.assertRaises(ValueError):
                self.update_only("install", "ERASE-USERDATA:fixture")
            self.assertEqual(self.device.ops, [])
            self.update_only()
            self.assertEqual([c[0] for c in self.device.ops],
                             ["reboot", "gsi", "resize-logical-partition", "-S", "resize-logical-partition", "reboot"])
            self.device = Fake()
            self.device.room = 0  # 늘릴 자리가 없다
            with self.assertRaisesRegex(ValueError, "Not enough space"):
                self.update_only()
            self.assertNotIn("-S", [c[0] for c in self.device.ops])
        self.device = Fake()  # 순정 크기
        with self.assertRaisesRegex(ValueError, "not installed"):
            self.update_only()
        self.assertEqual(self.device.ops, [("reboot", "fastboot"), ("reboot",)])

    def test_only_update_runs_without_backups(self):
        for action, runs in (("preflight", True), ("update", True), ("install", False), ("restore", False)):
            with self.subTest(action), patch.object(sys, "argv", ["install_rom.py", action, "--serial", "SN"]), patch.object(rom, "Device"), \
                    patch.object(rom, "read_manifest", return_value={}), patch.object(rom, "release_image", return_value=self.img), \
                    patch.object(rom, "flash") as flash:
                if runs:
                    rom.main()
                    self.assertIsNone(flash.call_args.args[3])
                else:
                    with self.assertRaisesRegex(ValueError, "--backups"):
                        rom.main()
                    flash.assert_not_called()

    def test_restore(self):
        """다른 Android가 쓴 데이터로는 순정이 켜지지 않으므로 되돌릴 때도 지운다."""
        self.device.size_a = self.size
        self.flash("restore", "RESTORE-A:fixture")
        self.assertEqual([c[0] for c in self.device.ops],
                         ["reboot", "gsi", "-S", "format:f2fs", "format:f2fs", "reboot", "flash", "reboot"])

    def test_metadata_keeps_its_file_system(self):
        """순정 fstab에 적힌 파일 시스템이 아니면 마운트하지 못하므로 언락 전 원본에 있던 것으로 만든다."""
        for content, want in ((F2FS, "format:f2fs"), (EXT4, "format:ext4")):
            with self.subTest(want):
                user_image(self.folder / "emmc_user_full.bin", content.ljust(4096, b"\0"))
                self.device = Fake()
                self.flash()
                self.assertIn((want, "metadata"), self.device.ops)
                self.assertIn(("format:f2fs", "userdata"), self.device.ops)
        user_image(self.folder / "emmc_user_full.bin", b"")
        (self.folder / "emmc_user_full.bin").write_bytes(bytes(1 << 20))  # 읽을 수 없는 원본이면 쓰기 전에 멈춘다
        self.device = Fake()
        with self.assertRaises(ValueError):
            self.flash()
        self.assertEqual(self.device.ops, [])

    def test_staged_update_is_dropped(self):
        """무선 업데이트가 준비해 둔 시스템을 지우지 못하면 쓰지 않는다. 무선 업데이트가 없던 단말이면 낯선 답에도 이어 간다."""
        for reply, ota, goes_on in (("", True, True), ("No GSI is installed", True, True), ("Could not find GSI install", True, True),
                                    ("Unrecognized command gsi:wipe", True, True), ("Read-only file system", True, False),
                                    ("Read-only file system", False, True)):
            with self.subTest(reply=reply, ota=ota):
                self.device = Fake()
                self.device.gsi = reply
                if goes_on:
                    self.flash(ota=ota)
                    self.assertEqual(self.device.ops[-1], ("reboot",))
                else:
                    with self.assertRaisesRegex(ValueError, "Read-only"):
                        self.flash(ota=ota)
                    self.assertEqual(self.device.ops, [("reboot", "fastboot"), ("gsi", "wipe")])
        rom.record_install(self.folder, "install", {"ota": {"version": 1}})  # 순정으로 되돌릴 때는 기록을 본다
        self.device = Fake()
        self.device.gsi = "Read-only file system"
        with self.assertRaisesRegex(ValueError, "Read-only"):
            self.flash("restore", "RESTORE-A:fixture")

    def test_room_for_later_updates(self):
        """무선 업데이트가 있는 빌드면 쓴 뒤에 system_a를 늘려 둔다. 빈자리가 적으면 덜 늘리고, 없으면 그대로 끝낸다."""
        for room, extra in ((1 << 40, 2048), (self.size + (300 << 20), 256), (self.size, 0)):
            with self.subTest(extra):
                self.device = Fake()
                self.device.room = room
                self.flash("update", "KEEP-USERDATA:fixture", ota=True)
                self.assertEqual(self.device.size_a, self.size + (extra << 20))
                self.assertEqual(self.device.ops[-1], ("reboot",))
        self.device = Fake()
        self.flash()
        self.assertEqual(self.device.size_a, self.size)  # 무선 업데이트가 없는 빌드는 전과 같다

    def test_locked_and_missing_confirmation(self):
        self.device.unlocked = "no"
        with self.assertRaises(ValueError):
            self.flash()
        self.device.unlocked = "yes"
        with self.assertRaises(ValueError):
            self.flash(confirm="")
        self.assertEqual(self.device.ops, [])

    def test_snapshot_and_group(self):
        for snapshot, limit in [("merging", self.size), ("none", DEVICE_SYSTEM_BYTES)]:
            self.device = Fake()
            self.device.snapshot, self.limit = snapshot, limit
            with self.assertRaises(ValueError):
                self.flash()
            self.assertEqual(self.device.ops, [("reboot", "fastboot")])

    def test_failed_flash_precedes_wipe(self):
        self.device.fail = "-S"
        with self.assertRaises(ValueError):
            self.flash()
        self.assertEqual(self.device.ops[-1][0], "-S")

    def test_switch_waits_until_the_cable_is_plugged_in_again(self):
        """단말이 다시 시작한 뒤 단말 쪽 USB를 뽑았다 꽂아야 보이는 컴퓨터가 있다(2026-12-22 실기, Mac). fastboot는 단말이 다시
        나타나기를 기다리다 시간 초과로 끝난다. 명령은 이미 갔으므로 오류로 보지 않고, 한 번 알린 뒤 사람이 꽂을 때까지 기다린다."""
        class Hidden(Fake):
            def present(self):
                return self.mode == "no" or clock[0] >= self.plugged

            def fb(self, *args, **more):
                answer = super().fb(*args, **more)
                if args[0] == "reboot":
                    raise subprocess.TimeoutExpired("fastboot", 60)
                return answer

        for plugged, shown in ((10, 0), (400, 1), (10 ** 6, 1)):
            clock, device = [0.0], Hidden()
            device.plugged = plugged
            with self.subTest(plugged=plugged), patch.object(rom.time, "monotonic", lambda: clock[0]), \
                    patch.object(rom.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                    patch("builtins.print") as out:
                if plugged < 1000:
                    device.switch("fastboot")
                else:
                    with self.assertRaises(ValueError):
                        device.switch("fastboot")
                self.assertEqual(sum("plug it back in" in str(call) for call in out.call_args_list), shown)

    def test_wrong_device(self):
        d = rom.Device("fixture")
        with patch.object(rom, "run", return_value="fixture\tfastboot\nsecond\tfastboot\n"):
            with self.assertRaises(ValueError):
                d.fb("reboot")

    def test_getvar_and_group_formats(self):
        self.assertEqual(self.device.size("vbmeta_a"), 8388608)
        with patch.object(rom, "run", return_value="fixture fastboot\n"):
            self.assertTrue(self.device.present())
        layout = ("Partition table:\n Name: system_a\n Group: main_a\n Attributes: readonly\n"
                  " Name: vendor_b\n Group: main_b\n Attributes: readonly\nSuper partition layout:\n"
                  "Group table:\n Name: main_a\n Maximum size: 8589934592 bytes\n")
        self.assertEqual(rom.group_members(layout), (["system_a"], 8589934592))
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "FAILED (bad)")):
            with self.assertRaises(ValueError):
                rom.run(["fastboot", "devices"], 1)

    def test_vbmeta_super_probe_is_not_a_failure(self):
        probe = ("Fetching super (offset=0, size=100000)             FAILED (fetch:super:0x00000000:0x00100000 "
                 "request failed: remote: 'unknown command')\n"
                 "Failed to fetch first 1048576 bytes of super partition\n"
                 "Rewriting vbmeta struct at offset: 0\n")
        done = "Sending 'vbmeta_a' (8192 KB)                       OKAY [  0.196s]\nWriting 'vbmeta_a'" \
               "                                 OKAY [  0.114s]\nFinished. Total time: 0.325s\n"
        for output, ok in ((probe + done, True),
                           (probe + "FAILED (remote: 'not allowed')\n", False),
                           ("Failed to boot into userspace fastboot\n", False)):
            with self.subTest(output[-40:]), \
                    patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)):
                if ok:
                    self.assertEqual(rom.run(["fastboot"], 1), output)
                else:
                    with self.assertRaises(ValueError):
                        rom.run(["fastboot"], 1)
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, probe + done)):
            with self.assertRaises(ValueError):
                rom.run(["fastboot"], 1)

    def test_custom_manifest_tamper(self):
        (self.folder / "manifest.json").write_text('{"profile":"other","base_sha256":"bad"}')
        with self.assertRaises(ValueError):
            rom.release_image(self.folder)

    def test_stock_system_extents(self):
        for size in (DEVICE_SYSTEM_BYTES, 1679482880):
            layout = ("Partition table:\n------------------------\n  Name: system_a\n"
                      "  Group: main_a\n  Attributes: readonly\n  Extents:\n"
                      f"    0 .. 7 linear super 2048\n    8 .. {size // 512 - 1} linear super 4096\n"
                      "------------------------\nSuper partition layout:\n")
            self.assertEqual(rom.stock_system_size(layout), size)
            with self.assertRaisesRegex(ValueError, "extent"):
                rom.stock_system_size(layout.replace("    8 ..", "    7 .."))


class ReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        set_language("en")

    def test_other_images_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good = {"profile": rom.PROFILE, "base_sha256": rom.BASE.sha256}
            (folder / "manifest.json").write_text(json.dumps(good))
            self.assertEqual(rom.read_manifest(folder), good)
            for other in ({"profile": "npay-nc1-kis-p10006-lineage-22.2"}, {"base_sha256": "0" * 64}):
                (folder / "manifest.json").write_text(json.dumps(good | other))
                with self.assertRaisesRegex(ValueError, "(?i)wrong release"):
                    rom.read_manifest(folder)

    def test_update_checks_the_recorded_rom(self):
        """서명 키가 다른 ROM에 데이터를 두고 올리면 부팅하지 못한다. 기록이 다르면 멈추고, 없으면 경고만 한다."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch("builtins.print") as said:
                rom.check_update(folder, "oneui-9")
            self.assertIn("no record", said.call_args[0][0])
            rom.record_install(folder, "install", {"build_id": "abc", "ota": {"version": 1}})
            self.assertEqual(json.loads((folder / rom.INSTALLED).read_text()), {"rom": "oneui-9", "build_id": "abc", "ota": True})
            rom.check_update(folder, "oneui-9")
            with self.assertRaisesRegex(ValueError, "oneui-9"):
                rom.check_update(folder, "oneui-10")
            rom.record_install(folder, "restore", None)  # 순정으로 돌아가면 기록을 지운다
            self.assertFalse((folder / rom.INSTALLED).exists())

    def test_update_refused_before_any_write(self):
        """main은 기록된 ROM이 다르면 기기에 쓰기(flash) 전에 멈추고, 기록도 바꾸지 않는다."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / rom.INSTALLED).write_text('{"rom": "other"}')
            argv = ["install_rom.py", "update", "--serial", "SN", "--backups", str(folder), "--release", str(folder),
                    "--confirm", "KEEP-USERDATA:SN"]
            with patch.object(sys, "argv", argv), patch.object(rom, "Device"), \
                    patch.object(rom, "verify_backups", return_value=({"product": rom.PRODUCT}, ([], 0))), \
                    patch.object(rom, "read_manifest", return_value={}), \
                    patch.object(rom, "release_image", return_value=folder / "system.img"), \
                    patch.object(rom, "flash") as flash:
                with self.assertRaisesRegex(ValueError, "without erasing"):
                    rom.main()
            flash.assert_not_called()
            self.assertEqual(json.loads((folder / rom.INSTALLED).read_text())["rom"], "other")


class BackupCheck(unittest.TestCase):
    """6단계(ROM 설치) 백업 대조: 쓰기·복구에 쓰는 파일은 해시로, USER 원본은 크기만. 통과한 파일은 바뀌지 않았으면 다시 읽지 않는다."""

    @classmethod
    def setUpClass(cls):
        set_language("ko")

    def setUp(self):
        import hashlib
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        vbmeta = bytearray(256)
        vbmeta[:4] = b"AVB0"
        contents = {"emmc_boot1.bin": b"b1".ljust(4194304, b"\0"), "emmc_boot2.bin": b"b2".ljust(4194304, b"\0"),
                    "seccfg-before.bin": b"seccfg", "stock-system_a.img": b"system", "stock-vbmeta_a.bin": bytes(vbmeta),
                    "lpdump-a.txt": b"layout", "device.json": b'{"serial": "fixture", "product": "p"}'}
        for name, data in contents.items():
            (self.folder / name).write_bytes(data)
        sparse_file(self.folder / "emmc_user_full.bin", rom.BACKUPS["emmc_user_full.bin"])  # 빈 자리만 있는 31GB, 내용은 해시하지 않는다
        lines = [f"{hashlib.sha256(d).hexdigest()}  {n}" for n, d in contents.items()]
        lines.append(f"{'0' * 64}  emmc_user_full.bin")  # 6단계는 원본 해시를 읽지 않는다
        (self.folder / "SHA256SUMS").write_text("\n".join(lines) + "\n")
        for target, value in (("stock_system_size", 6), ("group_members", (["system_a"], 0))):
            patcher = patch.object(rom, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(rom, "sha256_files", wraps=rom.sha256_files) as hashed:
            rom.verify_backups(self.folder, "fixture")
        return out.getvalue(), [p.name for call in hashed.call_args_list for p in call.args[0]]

    def test_hash_once_then_remember(self):
        out, hashed = self.check()
        self.assertNotIn("emmc_user_full.bin", hashed)  # 원본은 크기만
        self.assertEqual(len(hashed), 7)
        self.assertIn("크기만 확인했어요", out)
        self.assertTrue((self.folder / rom.VERIFIED).exists())
        out, hashed = self.check()
        self.assertEqual(hashed, [])  # 바뀐 게 없으면 다시 읽지 않는다
        self.assertIn("다시 읽지 않아요", out)

    def test_changed_file_is_hashed_again_and_rejected(self):
        self.check()
        (self.folder / "stock-vbmeta_a.bin").write_bytes(b"AVB0".ljust(256, b"\1"))
        with self.assertRaisesRegex(ValueError, "stock-vbmeta_a.bin"):
            self.check()

    def test_backup_made_after_another_rom_is_accepted(self):
        """fastboot가 켠 검증 끄기 비트(1, 2)는 받아들이고, 모르는 비트가 있으면 손상된 것으로 본다."""
        import hashlib
        sums = (self.folder / "SHA256SUMS").read_text()
        for flags, fine in ((0, True), (2, True), (3, True), (4, False), (0x01010101, False)):
            with self.subTest(flags):
                data = b"AVB0".ljust(120, b"\0") + flags.to_bytes(4, "big") + bytes(132)
                (self.folder / "stock-vbmeta_a.bin").write_bytes(data)
                (self.folder / "SHA256SUMS").write_text("".join(
                    f"{hashlib.sha256(data).hexdigest()}  stock-vbmeta_a.bin\n" if "vbmeta" in line else line for line in sums.splitlines(True)))
                with contextlib.nullcontext() if fine else self.assertRaisesRegex(ValueError, "순정 vbmeta_a"):
                    self.check()

    def test_user_image_size_still_checked(self):
        with (self.folder / "emmc_user_full.bin").open("r+b") as f:
            f.truncate(4096)
        with self.assertRaisesRegex(ValueError, "emmc_user_full.bin"):
            self.check()

    def test_record_for_other_hash_is_ignored(self):
        self.check()
        record = self.folder / rom.VERIFIED
        record.write_text(record.read_text().replace('"sha256": "', '"sha256": "0'))
        _, hashed = self.check()
        self.assertEqual(len(hashed), 7)


class FlashProgress(unittest.TestCase):
    """system_a 기록은 fastboot 출력을 그때그때 보여 주고, sparse 조각 번호를 단계 진행으로 알린다."""

    def stream(self, script, env, timeout=10):
        import contextlib
        import io
        out = io.StringIO()
        with patch.dict(rom.os.environ if hasattr(rom, "os") else __import__("os").environ, env, clear=False), \
                contextlib.redirect_stdout(out):
            result = rom.run_streaming([sys.executable, "-c", script], timeout)
        return result, out.getvalue().splitlines()

    def test_sparse_chunks_become_steps(self):
        script = ("print(\"Sending sparse 'system_a' 1/3 (131068 KB)  OKAY [  3.0s]\"); "
                  "print(\"Writing 'system_a' 1/3  OKAY [  1.0s]\"); "
                  "print(\"Sending sparse 'system_a' 3/3 (1000 KB)  OKAY [  0.1s]\"); print('Finished.')")
        result, lines = self.stream(script, {"NPAY_PROGRESS": "1"})
        self.assertIn("Finished.", result)
        self.assertIn("@@npay-progress 1 3 steps", lines)
        self.assertIn("@@npay-progress 3 3 steps", lines)
        self.assertEqual(lines[-1], "@@npay-progress 0 0")
        _, plain = self.stream(script, {"NPAY_PROGRESS": ""})
        self.assertFalse([line for line in plain if line.startswith("@@")])  # 터미널에서는 진행 줄이 없다

    def test_failure_and_timeout(self):
        with self.assertRaises(ValueError):
            self.stream("print('FAILED (remote: no)')", {})
        with self.assertRaises(subprocess.TimeoutExpired):
            self.stream("import time; time.sleep(5)", {}, timeout=0.5)


if __name__ == "__main__":
    unittest.main()
