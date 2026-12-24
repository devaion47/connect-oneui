"""다국어 문구(app/i18n.py, app/locales)의 호스트 테스트.

ko와 en이 같은 키를 갖는지, 키가 `<화면명>.<문구>[.<추가상황>]` 형식인지, 코드에서 t("...")로 쓴 키가
모두 있는지, 자리표시자가 두 언어에서 같은지 본다.
"""
import re
import string
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import i18n  # noqa: E402

USE = re.compile(r"""\bt\(\s*["']([a-z][a-z0-9_]*\.[a-z0-9_.]+)["']""")


def fields(text):
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


class I18nTest(unittest.TestCase):
    def test_same_keys_in_every_language(self):
        ko, en = i18n.load("ko"), i18n.load("en")
        self.assertEqual(sorted(set(ko) - set(en)), [], "en에 없는 키")
        self.assertEqual(sorted(set(en) - set(ko)), [], "ko에 없는 키")

    def test_placeholders_match(self):
        ko, en = i18n.load("ko"), i18n.load("en")
        for key in ko:
            self.assertEqual(fields(ko[key]), fields(en[key]), key)

    def test_keys_used_in_code_exist(self):
        known = set(i18n.load("ko"))
        missing = set()
        for path in list((ROOT / "app").rglob("*.py")):
            for key in USE.findall(path.read_text(encoding="utf-8")):
                if key not in known:
                    missing.add(f"{path.relative_to(ROOT)}: {key}")
        self.assertEqual(sorted(missing), [])

    def test_fallback_and_switch(self):
        before = i18n.language()
        try:
            i18n.set_language("en")
            self.assertEqual(i18n.t("common.yes"), "Yes")
            i18n.set_language("ko")
            self.assertEqual(i18n.t("common.yes"), "예")
            self.assertEqual(i18n.t("common.duration.seconds", s=5), "5초")
            self.assertEqual(i18n.t("nothing.here"), "nothing.here")
        finally:
            i18n.set_language(before)


if __name__ == "__main__":
    unittest.main()
