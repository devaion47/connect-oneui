"""실행기(NpayConnect.sh)의 한 줄 설치 모드 테스트. curl | sh 처럼 스크립트를 표준 입력으로 넣고,
코드는 네트워크 대신 file:// tar.gz(NPAY_ARCHIVE_URL)로 받는다. Python·venv 준비는 NPAY_SKIP_SETUP=1로 건너뛴다.
NpayConnect.ps1은 이 호스트에서 실행할 수 없어서 파일 형식만 확인한다."""
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SH = ROOT / "NpayConnect.sh"
PS1 = ROOT / "NpayConnect.ps1"


def make_archive(path, files):
    """릴리즈의 파일처럼 connect-oneui/ 아래에 files({상대 경로: 내용})를 넣은 tar.gz를 만든다."""
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"connect-oneui/{name}")
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))


@unittest.skipIf(os.name == "nt" or not shutil.which("sh"), "POSIX sh 전용")
class InstallModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="npay-launcher-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.url = (self.tmp / "code.tar.gz").as_uri()
        self.write_archive({"README.md": b"v1\n"})

    def write_archive(self, extra):
        files = {"app/core.py": b"# core\n", "NpayConnect.sh": SH.read_bytes(),
                 "work/from-archive.txt": b"x\n"}
        files.update(extra)
        make_archive(self.tmp / "code.tar.gz", files)

    def run_launcher(self, home=None, url=None, yes=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("NPAY_")}
        env.update(NPAY_HOME=str(home or self.home), NPAY_ARCHIVE_URL=url or self.url,
                   NPAY_SKIP_SETUP="1", NPAY_LANG="en", TMPDIR=str(self.tmp))
        if yes:
            env["NPAY_YES"] = "1"
        # 새 세션이라 /dev/tty가 없다. 질문이 터미널을 기다리며 멈추지 않는다.
        result = subprocess.run(["sh"], input=SH.read_bytes(), env=env, capture_output=True,
                                start_new_session=True, timeout=60)
        leftovers = list(self.tmp.glob("connect-oneui-install.*"))
        self.assertEqual(leftovers, [], "임시 폴더가 남았다")
        return result

    def run_launcher_in_place(self):
        """설치한 폴더의 실행기를 바로 실행한다."""
        env = {**os.environ, "NPAY_SKIP_SETUP": "1", "NPAY_LANG": "en", "TMPDIR": str(self.tmp)}
        return subprocess.run(["sh", self.home / "NpayConnect.sh"], env=env, capture_output=True, start_new_session=True, timeout=60)

    def test_fresh_install_copies_code_and_runs_installed_launcher(self):
        result = self.run_launcher()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual((self.home / "README.md").read_text(), "v1\n")
        self.assertEqual((self.home / "NpayConnect.sh").read_bytes(), SH.read_bytes())
        self.assertFalse((self.home / "work" / "from-archive.txt").exists())
        marker = (self.home / ".npay-installed").read_text().splitlines()
        self.assertRegex(marker[0], r"^installed_at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(marker[1], f"source={self.url}")
        # 설치 위치의 실행기가 이어서 실행됐다.
        self.assertIn(b"skipping Python setup", result.stdout)

    def test_reinstall_keeps_work_and_replaces_code(self):
        self.assertEqual(self.run_launcher().returncode, 0)
        for name in ("work", "out"):
            (self.home / name).mkdir(exist_ok=True)
            (self.home / name / "keep.txt").write_text(name)
        (self.home / "app" / "stale.py").write_text("old")
        self.write_archive({"README.md": b"v2\n", "docs/new.md": b"new\n"})

        result = self.run_launcher()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        for name in ("work", "out"):
            self.assertEqual((self.home / name / "keep.txt").read_text(), name)
        self.assertFalse((self.home / "app" / "stale.py").exists())
        self.assertEqual((self.home / "README.md").read_text(), "v2\n")
        self.assertTrue((self.home / "docs" / "new.md").exists())

    def test_keeps_chosen_tools_folder(self):
        # 시작 화면에서 고른 도구 폴더(둘째 줄 chosen)는 비어 있어도 쓰고, 표시를 지우지 않는다.
        self.assertEqual(self.run_launcher().returncode, 0)
        picked = self.tmp / "my-tools"
        (self.home / "work" / "temp-root").write_text(f"{picked}\nchosen\n")
        result = self.run_launcher()
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertTrue(picked.is_dir())
        self.assertEqual((self.home / "work" / "temp-root").read_text().splitlines(), [str(picked), "chosen"])
        # 고르지 않은 빈 폴더는 기억만 해 둔 것이라 OS 임시 폴더로 돌아간다.
        (self.home / "work" / "temp-root").write_text(f"{self.tmp / 'empty'}\n")
        self.assertEqual(self.run_launcher().returncode, 0)
        self.assertEqual((self.home / "work" / "temp-root").read_text().splitlines(), [str(self.tmp / "connect-oneui")])

    def test_removes_mac_companion_files(self):
        """맥에서 exFAT 디스크로 옮긴 코드에는 ._ 파일이 섞여 있다. 문구나 소스로 읽지 않게 창을 열기 전에 지운다."""
        self.assertEqual(self.run_launcher().returncode, 0)
        kept = [self.home / "app" / "locales" / "ko" / "build.json", self.home / "work" / "._mine", self.home / "._note"]
        junk = [kept[0].with_name("._build.json"), self.home / "sdk" / "src" / "._Sdk.kt"]
        for path in kept + junk:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        self.assertEqual(self.run_launcher_in_place().returncode, 0)
        self.assertEqual([path.exists() for path in kept + junk], [True] * 3 + [False] * 2)

    def test_refuses_git_checkout(self):
        (self.home / ".git").mkdir(parents=True)
        (self.home / "mine.txt").write_text("mine")
        result = self.run_launcher()
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"has .git", result.stderr)
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), [".git", "mine.txt"])

    def test_refuses_unrelated_folder(self):
        self.home.mkdir()
        (self.home / "notes.txt").write_text("mine")
        result = self.run_launcher()
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"is not empty", result.stderr)
        self.assertEqual([p.name for p in self.home.iterdir()], ["notes.txt"])

    def test_without_tty_defaults_to_yes(self):
        result = self.run_launcher(yes=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"Continue? [Y/n]", result.stdout)
        self.assertTrue((self.home / ".npay-installed").exists())

    def test_download_failure_stops(self):
        result = self.run_launcher(url=(self.tmp / "missing.tar.gz").as_uri())
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"Could not download", result.stderr)
        self.assertFalse(self.home.exists())


class Ps1FormatTest(unittest.TestCase):
    def test_ascii_only_and_crlf(self):
        """irm | iex는 BOM을 지우지 않고, PowerShell 5.1의 -File은 BOM 없는 UTF-8을 ANSI로 읽는다.
        그래서 파일을 ASCII로만 쓰고 한글 문구는 base64(K 함수)로 둔다."""
        data = PS1.read_bytes()
        self.assertFalse(data.startswith(b"\xef\xbb\xbf"))
        data.decode("ascii")
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))

    def test_korean_messages_decode(self):
        import base64
        import re
        text = PS1.read_text(encoding="ascii")
        found = re.findall(r"\(K '([A-Za-z0-9+/=]+)'\)", text)
        self.assertGreater(len(found), 20)
        for b in found:
            self.assertRegex(base64.b64decode(b).decode("utf-8"), r"[가-힣]")

    def test_hidden_output_does_not_stop_the_launcher(self):
        """PowerShell 5.1은 숨긴 stderr 한 줄도 오류로 만들어 'Stop'에서는 실행기를 끝낸다. 예전 Python 환경에 새 패키지가
        없으면 설치를 묻기 전에 끝났다. 출력을 숨기는 실행은 'Continue'로 바꾸는 Test-Run 한 곳에만 둔다."""
        text = PS1.read_text(encoding="ascii")
        body = text.split("function Test-Run", 1)[1].split("\n}", 1)[0]
        self.assertLess(body.index("$ErrorActionPreference = 'Continue'"), body.index("*> $null"))
        self.assertEqual(text.count("*> $null"), 1)
        self.assertNotIn("2>", text)

    def test_reads_utf8_files_as_utf8(self):
        """PowerShell 5.1의 Get-Content는 적지 않으면 ANSI로 읽는다. 도구 폴더 이름에 한글이 있으면 다음 실행이 깨졌다."""
        text = PS1.read_text(encoding="ascii")
        for name in ("$TempRootFile", "$Lock"):
            lines = [line for line in text.splitlines() if "Get-Content" in line and name in line]
            self.assertTrue(lines)
            for line in lines:
                self.assertIn("-Encoding UTF8", line)

    def test_removes_mac_companion_files_too(self):
        text = PS1.read_text(encoding="ascii")
        self.assertRegex(text, r"(?s)foreach \(\$dir in 'app', 'sdk', 'templates', 'tests'\).{0,200}-Filter '\._\*'")
        self.assertLess(text.index("-Filter '._*'"), text.index("NPAY_SKIP_SETUP -eq '1'"))

    def test_no_param_block_for_iex(self):
        # 편집기가 BOM을 붙여도 irm | iex에서 param 블록이 구문 오류를 내지 않게 param 블록을 두지 않는다.
        text = PS1.read_text(encoding="ascii")
        self.assertNotRegex(text, r"(?m)^\s*(\[CmdletBinding\(\)\]\s*)?param\s*\(")

if __name__ == "__main__":
    unittest.main()
