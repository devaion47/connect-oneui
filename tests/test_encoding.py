"""한국어 Windows(cp949)에서 UTF-8 파일을 읽다 죽지 않도록, app/의 텍스트 파일 읽기·쓰기는 인코딩을 적는다.
requirements.txt처럼 한국어 주석이 든 파일을 인코딩 없이 읽으면 1단계에서
'cp949' codec can't decode byte 0xec 로 멈췄다."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVES = ("os", "zf", "z", "tar", "zipfile", "tarfile", "fs", "self")  # os.open과 압축 파일·이미지 안의 open은 바이트다.


def missing_encoding(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or any(k.arg == "encoding" for k in node.keywords):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name in ("read_text", "write_text"):
            yield f"{path.relative_to(ROOT)}:{node.lineno} {name}"
        elif name == "open" and not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                                     and func.value.id in ARCHIVES):
            args = node.args[1:] if isinstance(func, ast.Name) else node.args
            mode = next((k.value for k in node.keywords if k.arg == "mode"), args[0] if args else None)
            mode = mode.value if isinstance(mode, ast.Constant) else "r"
            if isinstance(mode, str) and "b" not in mode:
                yield f"{path.relative_to(ROOT)}:{node.lineno} open({mode!r})"


class EncodingTest(unittest.TestCase):
    def test_text_files_name_their_encoding(self):
        found = [hit for path in sorted((ROOT / "app").rglob("*.py")) for hit in missing_encoding(path)]
        self.assertEqual(found, [], "encoding=\"utf-8\"를 적어야 한다")


if __name__ == "__main__":
    unittest.main()
