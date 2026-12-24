"""app/toolchain.py의 호스트 테스트. 네트워크 대신 file:// URL로 받고, 임시 폴더에 푼다."""
import hashlib
import io
import os
import re
import stat
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import toolchain  # noqa: E402

PLAT = "macos-arm64"


def tar_bytes(entries):
    """entries: [(이름, 내용 또는 None(폴더), 모드, 링크대상)]"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data, mode, link in entries:
            info = tarfile.TarInfo(name)
            info.mode = mode
            if link is not None:
                info.type, info.linkname = tarfile.SYMTYPE, link
                tar.addfile(info)
            elif data is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | mode) << 16
            z.writestr(info, data)
    return buf.getvalue()


class ToolchainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.lines = []
        patches = [mock.patch.object(toolchain, "DIR", self.dir / "toolchain"),
                   mock.patch.object(toolchain, "LOCK", self.dir / "toolchain.lock"),
                   mock.patch.object(toolchain, "platform_key", return_value=PLAT)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def publish(self, name, version, filename, data, sha=None):
        path = self.dir / "srv" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        sha = sha or hashlib.sha256(data).hexdigest()
        self.lines.append(f"{name} {version} {PLAT} {path.as_uri()} {sha}")
        (self.dir / "toolchain.lock").write_text("# test\n" + "\n".join(self.lines) + "\n")

    def test_tar_install_strips_top_folder_and_keeps_exec_bit(self):
        self.publish("platform-tools", "37", "k.tar.gz", tar_bytes([
            ("platform-tools", None, 0o755, None),
            ("platform-tools/adb", b"#!/bin/sh\n", 0o755, None), ("platform-tools/NOTICE.txt", b"jar", 0o644, None)]))
        self.assertEqual(toolchain.missing(), ["platform-tools"])
        home = toolchain.install("platform-tools")
        self.assertEqual(home, self.dir / "toolchain" / "platform-tools" / "37")
        exe = home / "adb"
        self.assertTrue(exe.is_file())
        if os.name != "nt":
            self.assertTrue(os.stat(exe).st_mode & stat.S_IXUSR)
        self.assertTrue(toolchain.is_installed("platform-tools"))
        self.assertEqual(toolchain.missing(), [])
        self.assertIn(home, toolchain.bin_dirs())
        self.assertFalse(any((self.dir / "toolchain").glob("platform-tools/.tmp-*")))

    def test_strips_top_folder_despite_macos_sidecar_files(self):
        # exFAT 볼륨에서는 새 파일마다 ._이름 부속 파일이 생긴다. 최상위 폴더를 셀 때 빼야 한다.
        self.publish("platform-tools", "37", "k.tar.gz", tar_bytes([
            ("platform-tools", None, 0o755, None),
            ("platform-tools/adb", b"#!/bin/sh\n", 0o755, None), ("._platform-tools", b"x", 0o644, None),
            (".DS_Store", b"x", 0o644, None)]))
        home = toolchain.install("platform-tools")
        self.assertTrue((home / "adb").is_file())
        self.assertTrue(toolchain.is_installed("platform-tools"))

    def test_checksum_mismatch_leaves_nothing(self):
        self.publish("platform-tools", "37", "p.zip", zip_bytes([("platform-tools/adb", b"adb", 0o755)]),
                     sha="0" * 64)
        with self.assertRaises(toolchain.ToolchainError):
            toolchain.install("platform-tools")
        self.assertFalse(toolchain.is_installed("platform-tools"))
        self.assertEqual(list((self.dir / "toolchain" / ".downloads").glob("*")), [])

    def test_zip_path_traversal_refused(self):
        self.publish("platform-tools", "37", "c.zip", zip_bytes([("../evil", b"x", 0o644)]))
        with self.assertRaises(toolchain.ToolchainError):
            toolchain.install("platform-tools")
        self.assertFalse((self.dir / "toolchain" / "evil").exists())
        self.assertFalse(toolchain.home("platform-tools").exists())

    def test_tar_symlink_outside_refused(self):
        self.publish("platform-tools", "37", "j.tar.gz", tar_bytes([
            ("jdk", None, 0o755, None), ("jdk/link", None, 0o777, "../../../etc/passwd")]))
        with self.assertRaises(toolchain.ToolchainError):
            toolchain.install("platform-tools")
        self.assertFalse(toolchain.is_installed("platform-tools"))

    def test_plain_file_is_copied(self):
        self.publish("wdi-simple", "1.5.1", "wdi-simple.exe", b"MZ")
        home = toolchain.install("wdi-simple")
        self.assertEqual((home / "wdi-simple.exe").read_bytes(), b"MZ")

    def test_windows_long_path(self):
        """Windows는 압축을 확장 경로(\\\\?\\)로 푼다. cmdline-tools의 guava jar가 MAX_PATH(260자)를 넘었다."""
        self.assertEqual(toolchain.win_long(r"C:\Users\a\x"), r"\\?\C:\Users\a\x")
        self.assertEqual(toolchain.win_long(r"\\?\C:\x"), r"\\?\C:\x")
        self.assertEqual(toolchain.win_long(r"\\srv\share\x"), r"\\?\UNC\srv\share\x")
        if os.name == "nt":  # 절대 경로로 바꾼 뒤 확장 경로를 붙인다
            self.assertEqual(str(toolchain.long_path("a/b")), "\\\\?\\" + os.path.abspath("a/b"))
        else:  # Windows가 아니면 그대로
            self.assertEqual(toolchain.long_path("a/b"), Path("a/b"))

    def test_unknown_platform(self):
        self.publish("platform-tools", "37", "j.zip", zip_bytes([("platform-tools/adb", b"platform-tools", 0o755)]))
        with mock.patch.object(toolchain, "platform_key", return_value=None):
            self.assertIsNone(toolchain.artifact("platform-tools"))
            self.assertFalse(toolchain.is_installed("platform-tools"))
            with self.assertRaises(toolchain.ToolchainError):
                toolchain.home("platform-tools")


class LockFileTest(unittest.TestCase):
    """저장소의 app/toolchain.lock이 형식에 맞고 플랫폼마다 빠짐이 없는지."""

    def test_lock_entries(self):
        rows = toolchain.read_lock(toolchain.LOCK)
        platforms = ("macos-arm64", "macos-x64", "linux-x64", "windows-x64")
        for name in ("python",) + toolchain.TOOLS:
            for plat in platforms:
                a = rows.get((name, plat))
                self.assertIsNotNone(a, f"{name} {plat}")
                self.assertRegex(a.sha256, r"^[0-9a-f]{64}$")
                self.assertTrue(a.url.startswith("https://"), a.url)
        self.assertIn(("wdi-simple", "windows-x64"), rows)
        versions = {name: {a.version for (n, _), a in rows.items() if n == name} for name, _ in rows}
        for name, vs in versions.items():
            self.assertEqual(len(vs), 1, f"{name}의 버전이 플랫폼마다 다르다: {vs}")

    def test_launchers_read_the_same_python(self):
        root = Path(toolchain.ROOT)
        sh = (root / "NpayConnect.sh").read_text(encoding="utf-8")
        ps1 = (root / "NpayConnect.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("app/toolchain.lock", sh)
        self.assertIn(r"app\toolchain.lock", ps1)
        self.assertTrue(re.search(r"\$1 == \"python\"", sh))
        self.assertIn("'python'", ps1)


class TempRootTest(unittest.TestCase):
    """임시 작업 폴더: NPAY_TEMP → 기억해 둔 위치(파일이 남아 있을 때) → OS 임시 폴더/connect-oneui."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.file = self.dir / "work" / "temp-root"
        self.patch = mock.patch.object(toolchain, "TEMP_ROOT_FILE", self.file)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_order(self):
        with mock.patch.dict(os.environ, {"NPAY_TEMP": ""}):
            os.environ.pop("NPAY_TEMP")
            default = Path(tempfile.gettempdir()) / "connect-oneui"
            self.assertEqual(toolchain.temp_root(), default)  # 기억해 둔 것이 없다
            old = self.dir / "old-temp" / "connect-oneui"
            self.file.parent.mkdir(parents=True)
            self.file.write_text(str(old) + "\n")
            self.assertEqual(toolchain.temp_root(), default)  # 기억한 폴더가 없다
            old.mkdir(parents=True)
            self.assertEqual(toolchain.temp_root(), default)  # 비어 있다
            (old / "toolchain").mkdir()
            self.assertEqual(toolchain.temp_root(), old)  # 파일이 남아 있으면 계속 쓴다
            with mock.patch.dict(os.environ, {"NPAY_TEMP": str(self.dir / "env")}):
                self.assertEqual(toolchain.temp_root(), self.dir / "env")

    def test_remember(self):
        with mock.patch.object(toolchain, "TEMP", self.dir / "connect-oneui"), mock.patch.object(toolchain, "CHOSEN", False):
            toolchain.remember_temp_root()
        self.assertEqual(self.file.read_text().strip(), str(self.dir / "connect-oneui"))
        with mock.patch.object(toolchain, "TEMP", self.dir / "tools"), mock.patch.object(toolchain, "CHOSEN", True):
            toolchain.remember_temp_root()  # 고른 폴더라는 표시를 지우지 않는다
        self.assertEqual(self.file.read_text().splitlines(), [str(self.dir / "tools"), "chosen"])

    def test_chosen_folder_used_even_if_empty(self):
        picked = self.dir / "my-tools"
        self.file.parent.mkdir(parents=True)
        self.file.write_text(f"{picked}\nchosen\n")
        with mock.patch.dict(os.environ, {"NPAY_TEMP": ""}):
            os.environ.pop("NPAY_TEMP")
            self.assertEqual(toolchain.saved_temp_root(), (picked, True))
            self.assertEqual(toolchain.temp_root(), picked)  # 아직 없는 폴더여도 고른 곳을 쓴다
            with mock.patch.dict(os.environ, {"NPAY_TEMP": str(self.dir / "env")}):
                self.assertEqual(toolchain.temp_root(), self.dir / "env")  # NPAY_TEMP가 먼저다

    def test_choose_and_reset(self):
        names = ("TEMP", "DIR", "DOWNLOADS", "CHOSEN")
        saved = {n: getattr(toolchain, n) for n in names}
        self.addCleanup(lambda: [setattr(toolchain, n, v) for n, v in saved.items()])
        picked = self.dir / "my-tools"
        toolchain.choose_temp_root(picked)
        self.assertTrue(picked.is_dir())
        self.assertEqual((toolchain.TEMP, toolchain.CHOSEN), (picked, True))
        self.assertEqual((toolchain.DIR, toolchain.DOWNLOADS), (picked / "toolchain", picked / "downloads"))
        self.assertEqual(self.file.read_text().splitlines(), [str(picked), "chosen"])
        toolchain.choose_temp_root(None)  # 기본(OS 임시 폴더)으로 돌아간다
        self.assertEqual((toolchain.TEMP, toolchain.CHOSEN), (toolchain.default_temp_root(), False))
        self.assertEqual(self.file.read_text().splitlines(), [str(toolchain.default_temp_root())])


if __name__ == "__main__":
    unittest.main()
