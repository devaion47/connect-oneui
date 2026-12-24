"""templates/tap(두 번 두드려 화면 켜기)의 호스트 테스트. 두드림을 가리는 계산은 tap_test.cpp가 본다."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT)]
import build_rom  # noqa: E402

TAP = build_rom.TEMPLATES / "tap"


class TapTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "c++가 없다")
    def test_double_tap(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "tap_test"
            subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=all", ROOT / "tests/tap_test.cpp", "-o", program], check=True)
            subprocess.run([program], check=True)

    def test_domain_and_rules(self):
        """init이 부르는 파일과 도메인이 정책에 있는 것과 같다."""
        rc = (TAP / "npay-tap.rc").read_text()
        self.assertIn('service npay-tap /system/bin/sh -c "exec /system/bin/npay-tap"\n', rc)
        domain, = re.findall(r"seclabel u:r:(\w+):s0", rc)
        self.assertIn(f"(type {domain})", (build_rom.TEMPLATES / "boot/npay-boot.cil").read_text())
        quiet = (build_rom.TEMPLATES / "oneui/npay-quiet.cil").read_text()
        for rule in ("input_device (chr_file (getattr open read ioctl))", "proc (file (getattr open read write))",
                     "system_data_file (dir (getattr open read search watch))"):
            self.assertIn(f"(allow {domain} {rule})", quiet)


if __name__ == "__main__":
    unittest.main()
