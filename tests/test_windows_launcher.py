"""app/scripts/windows_launcher.py의 호스트 테스트. NDK가 있으면 NpayConnect.exe를 만들어 본다. 실행은 Windows에서만 할 수 있다."""
import os
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT)]
import windows_launcher  # noqa: E402

NDK = Path(os.environ.get("ANDROID_HOME") or "/nowhere") / "ndk" / "27.2.12479018"


class WindowsLauncherTest(unittest.TestCase):
    def test_icon_is_the_app_mark(self):
        data = windows_launcher.png(32)
        self.assertEqual(struct.unpack(">II", data[16:24]), (32, 32))
        start = data.index(b"IDAT")
        size, = struct.unpack(">I", data[start - 4:start])
        rows = zlib.decompress(data[start + 4:start + 4 + size])

        def pixel(x, y):
            return rows[y * 129 + 1 + x * 4:][:4]
        self.assertEqual(pixel(0, 0)[3], 0)  # 둥근 모서리 밖은 투명
        self.assertEqual(pixel(16, 2), bytes.fromhex("3182f6ff"))  # 파란 바탕
        self.assertEqual(pixel(13, 16), bytes.fromhex("15171bff"))  # 단말의 화면

    @unittest.skipUnless(NDK.is_dir(), "NDK 없음")
    def test_same_input_same_program(self):
        made = []
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a", "b"):
                (Path(tmp) / name).mkdir()
                windows_launcher.build(NDK, Path(tmp) / f"{name}.exe", 202612241130, Path(tmp) / name)
                made.append((Path(tmp) / f"{name}.exe").read_bytes())
        self.assertEqual(made[0], made[1])
        header, = struct.unpack_from("<I", made[0], 60)
        self.assertEqual((made[0][:2], made[0][header:header + 6]), (b"MZ", b"PE\0\0\x64\x86"))  # 64비트 Windows
        self.assertIn((ROOT / "NpayConnect.ps1").read_bytes(), made[0])  # 따로 받아도 쓸 수 있게 실행기를 넣어 둔다
        self.assertNotIn(os.fsencode(str(ROOT)), made[0])
        self.assertNotIn(tempfile.gettempdir().encode(), made[0])


if __name__ == "__main__":
    unittest.main()
