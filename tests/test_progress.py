"""스크립트의 진행 알림(app/progress.py). 설치 도우미가 NPAY_PROGRESS=1로 실행할 때만 쓴다."""
import contextlib
import hashlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import progress  # noqa: E402


class ProgressTest(unittest.TestCase):
    def run_quiet(self, env, task):
        out = io.StringIO()
        with patch.dict(os.environ, env, clear=False), contextlib.redirect_stdout(out):
            result = task()
        return result, out.getvalue().splitlines()

    def test_hash_reports_bytes_then_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = [Path(tmp) / "a.bin", Path(tmp) / "b.bin"]
            files[0].write_bytes(b"a" * (9 << 20))
            files[1].write_bytes(b"b" * 100)
            sums, lines = self.run_quiet({"NPAY_PROGRESS": "1"}, lambda: progress.sha256_files(files))
            total = (9 << 20) + 100
            self.assertEqual(sums[files[1]], hashlib.sha256(b"b" * 100).hexdigest())
            self.assertEqual(lines[-2:], [f"@@npay-progress {total} {total} bytes", "@@npay-progress 0 0"])
            _, quiet = self.run_quiet({"NPAY_PROGRESS": ""}, lambda: progress.sha256_files(files))
            self.assertEqual(quiet, [])

    def test_copy_keeps_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            src.write_bytes(os.urandom(3 << 20))
            _, lines = self.run_quiet({"NPAY_PROGRESS": "1"}, lambda: progress.copy_file(src, dst))
            self.assertEqual(dst.read_bytes(), src.read_bytes())
            self.assertEqual(lines[-1], "@@npay-progress 0 0")

    def test_steps_and_throttle(self):
        def task():
            with progress.Progress(5, "steps", every=60) as p:
                for _ in range(5):
                    p.add()
        _, lines = self.run_quiet({"NPAY_PROGRESS": "1"}, task)
        # 첫 줄과 마지막(완료) 줄만 쓴다. 사이의 줄은 간격 때문에 건너뛴다.
        self.assertEqual(lines, ["@@npay-progress 1 5 steps", "@@npay-progress 5 5 steps", "@@npay-progress 0 0"])


if __name__ == "__main__":
    unittest.main()
