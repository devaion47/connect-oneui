"""화면 문구의 다국어 지원 (한국어, 영어).

문구는 app/locales/<언어>/<화면>.json에 두고, 키는 `<화면명>.<문구>[.<추가상황>]` 형태로 쓴다
(예: `main.next_button`, `main.stop_button.writing`). 파일 이름은 키의 화면명과 같다.
한국어는 해요체로 쓴다. 값은 str.format 자리표시자({name})를 쓸 수 있다.

언어는 NPAY_LANG 환경 변수 → work/settings.json에 저장한 값 → 운영체제 언어 순서로 정한다.
"""
import json
import locale
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCALES = ROOT / "app" / "locales"
SETTINGS = ROOT / "work" / "settings.json"
LANGUAGES = ("ko", "en")
KEY = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")

_catalogs = {}
_current = None


def load(lang):
    """언어 하나의 문구 전체. 같은 키가 두 파일에 있으면 오류다."""
    if lang not in _catalogs:
        merged = {}
        for path in sorted((LOCALES / lang).glob("*.json")):
            screen = path.stem
            for key, value in json.loads(path.read_text(encoding="utf-8")).items():
                if not KEY.match(key) or key.split(".", 1)[0] != screen:
                    raise ValueError(f"{path.name}: 키 형식이 맞지 않아요: {key}")
                if key in merged:
                    raise ValueError(f"{path.name}: 키가 겹쳐요: {key}")
                merged[key] = value
        _catalogs[lang] = merged
    return _catalogs[lang]


def _mac_languages():
    """macOS 설정의 첫 언어 코드(AppleLanguages). 읽지 못하면 []."""
    try:
        out = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True,
                             timeout=5).stdout
        return re.findall(r'"?([A-Za-z]{2})[-_A-Za-z]*"?', out)[:1]
    except (OSError, subprocess.TimeoutExpired):
        return []


def _windows_languages():
    """Windows 표시 언어(GetUserDefaultUILanguage). 읽지 못하면 []."""
    try:
        import ctypes
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        return ["ko" if lang_id & 0x3FF == 0x12 else "en"]
    except (AttributeError, OSError):
        return []


def system_language():
    """운영체제의 표시 언어. 한국어가 아니면 영어로 본다."""
    names = []
    if sys.platform == "darwin":
        names += _mac_languages()
    elif os.name == "nt":
        names += _windows_languages()
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if os.environ.get(var):
            names.append(os.environ[var])
    names.append(locale.getlocale()[0] or "")
    for name in names:
        if name:
            return "ko" if name.lower().startswith("ko") else "en"
    return "en"


def _load_settings():
    """work/settings.json. 없거나 JSON이 아니면 OSError·ValueError가 난다."""
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def saved_language():
    try:
        value = _load_settings().get("language")
    except (OSError, ValueError):
        return None
    return value if value in LANGUAGES else None


def language():
    global _current
    if _current is None:
        env = os.environ.get("NPAY_LANG", "").lower()[:2]
        _current = env if env in LANGUAGES else saved_language() or system_language()
    return _current


def set_language(lang, persist=False):
    """지금 프로세스의 언어를 바꾼다. persist면 다음 실행에도 쓰도록 work/settings.json에 남긴다."""
    global _current
    if lang not in LANGUAGES:
        raise ValueError(lang)
    _current = lang
    if persist:
        try:
            data = _load_settings()
        except (OSError, ValueError):
            data = {}
        data["language"] = lang
        SETTINGS.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def t(key, **values):
    """키의 문구. 지금 언어에 없으면 영어, 그것도 없으면 키 자체를 돌려준다."""
    text = load(language()).get(key)
    if text is None:
        text = load("en").get(key, key)
    return text.format(**values) if values else text
