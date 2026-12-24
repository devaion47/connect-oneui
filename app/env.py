"""도구 찾기와 점검. 터미널과 창이 같은 판정을 쓴다.

도구는 PATH에 있는지가 아니라 실제로 실행되는지로 본다. 버전이 정해지지 않은 shim처럼 PATH에 있어도
실행하면 오류로 끝나는 것이 있기 때문이다. adb·fastboot는 OS 임시 폴더의 connect-oneui/toolchain/에
받은 것(app/toolchain.py)을 PATH 앞에 둔다.
"""
import os
import re
import shutil
import subprocess
import sys
from collections import namedtuple
from pathlib import Path

from . import toolchain
from .i18n import t

ROOT = Path(__file__).resolve().parents[1]
VENV = Path(os.environ.get("NPAY_VENV", ROOT / "work" / "mtk-venv"))
REQ = ROOT / "requirements.txt"
TC = toolchain.DIR
IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"

# 창(pythonw.exe)에서 부르는 명령이 Windows 콘솔 창을 띄우지 않게 한다.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0

Item = namedtuple("Item", "group name ok detail fix")


def runs(*argv):
    try:
        return subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=120, creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def first_line(*argv):
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
        return (out.stdout or out.stderr).strip().splitlines()[0]
    except (OSError, subprocess.TimeoutExpired, IndexError):
        return ""


def add_path(path):
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if str(path) not in parts:
        os.environ["PATH"] = os.pathsep.join([str(path), *parts])


def _brew_prefix(*formula):
    """Homebrew 접두 경로(brew --prefix [formula]). brew가 없으면 None."""
    brew = shutil.which("brew")
    if not brew:
        return None
    return subprocess.run([brew, "--prefix", *formula], capture_output=True, text=True).stdout.strip()


def refresh():
    """임시 폴더 toolchain의 도구를 PATH 앞에 둔다. Homebrew e2fsprogs처럼 PATH 밖에 있는 도구도 더한다."""
    for d in reversed(toolchain.bin_dirs()):
        add_path(d)
    if not IS_WIN and not runs("e2fsck", "-V"):
        for p in ("/sbin", "/usr/sbin"):
            if Path(p, "e2fsck").exists():
                add_path(p)
        prefix = _brew_prefix("e2fsprogs")
        if prefix and Path(prefix, "sbin", "e2fsck").exists():
            add_path(Path(prefix, "sbin"))


def venv_python():
    return VENV / "Scripts" / "python.exe" if IS_WIN else VENV / "bin" / "python"


def base_python():
    """venv를 만들 Python 3.12. 실행기가 임시 폴더 toolchain/python에 받은 것을 먼저 쓴다."""
    found = toolchain.python_exe()
    if found:
        return str(found)
    if IS_WIN:
        found = shutil.which("python")
        # Microsoft Store로 안내하는 WindowsApps의 python.exe는 쓰지 않는다.
        return found if found and "WindowsApps" not in found else None
    return shutil.which("python3.12") or shutil.which("python3")


def python312_ok():
    py = base_python()
    return bool(py) and runs(py, "-c", "import sys; sys.exit(sys.version_info[:2] != (3, 12))")


VENV_CHECK = """
import importlib.metadata as m, sys
import mtkclient, serial, usb, lz4.frame, Cryptodome, jinja2, PySide6
sys.exit(sys.argv[1] not in m.distribution("mtkclient").read_text("direct_url.json"))
"""


def pinned_commit():
    found = re.search(r"[0-9a-f]{40}", REQ.read_text(encoding="utf-8"))
    return found.group(0) if found else ""


def venv_ok():
    """requirements.txt의 패키지가 모두 있고 mtkclient가 고정 커밋인지 본다."""
    py = venv_python()
    return py.exists() and runs(str(py), "-c", VENV_CHECK, pinned_commit())


WIN_LIBUSB_CHECK = """
import pathlib, mtkclient, usb.backend.libusb1 as b
dll = pathlib.Path(mtkclient.__file__).parent / "Windows" / "libusb-1.0.dll"
assert b.get_backend(find_library=lambda _: str(dll))
"""


def libusb_ok():
    py = venv_python()
    if IS_WIN:  # mtkclient가 Windows용 libusb DLL을 같이 설치한다.
        return py.exists() and runs(str(py), "-c", WIN_LIBUSB_CHECK)
    if py.exists() and runs(str(py), "-c", "import usb.backend.libusb1 as b; assert b.get_backend()"):
        return True
    if IS_MAC:
        prefix = _brew_prefix()
        return prefix is not None and Path(prefix, "opt", "libusb", "lib").is_dir()
    return "libusb-1.0" in subprocess.run(["ldconfig", "-p"], capture_output=True, text=True).stdout


# 단말의 USB 모드. Fastboot 계열은 Google fastboot.exe가 찾도록 Android 장치 인터페이스로 등록한다.
USB_MODES = {"0E8D:2000": "Preloader", "0E8D:0003": "BROM", "0E8D:201C": "Fastboot", "18D1:4EE0": "Fastbootd"}
ANDROID_GUID = "{F72FE0D4-CBCB-407D-8814-9ED673D0DD6B}"


def winusb_missing(inf_dir=None):
    """WinUSB 드라이버가 Windows 드라이버 저장소(%WINDIR%\\INF\\oem*.inf)에 없는 모드 이름들."""
    inf_dir = Path(inf_dir or Path(os.environ.get("WINDIR", r"C:\Windows")) / "INF")
    staged = set()
    for path in inf_dir.glob("oem*.inf"):
        raw = path.read_bytes()
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", errors="replace").upper()
        if not re.search(r"^\s*ADDSERVICE\s*=\s*WINUSB\s*,", text, re.M):
            continue
        for key, name in USB_MODES.items():
            vid, pid = key.split(":")
            if re.search(rf"USB\\VID_{vid}&PID_{pid}(?![A-Z0-9_&])", text) and \
                    (not name.startswith("Fastboot") or ANDROID_GUID in text):
                staged.add(key)
    return [name for key, name in USB_MODES.items() if key not in staged]


def _item(group, name, ok, detail_ok, detail_missing, fix):
    return Item(group, name, ok, detail_ok if ok else detail_missing, None if ok else fix)


def report():
    """점검표. fix는 없을 때 설치할 방법의 이름(core의 install_<fix>)이다."""
    refresh()
    return [*_toolchain_items(), *_venv_items(), *_os_items()]


def _toolchain_items():
    group = t("env.group.toolchain")
    return [_item(group, "python 3.12", python312_ok(), base_python() or "", t("env.python_missing"), "toolchain"),
            # 다른 버전이 PATH에 있어도 고정한 버전(app/toolchain.lock)을 받아 쓴다.
            _item(group, "adb, fastboot", toolchain.is_installed("platform-tools") and runs("adb", "version")
                  and runs("fastboot", "--version"), first_line("fastboot", "--version"),
                  t("env.platform_tools_missing"), "toolchain")]


def _venv_items():
    group = t("env.group.venv", path=VENV)
    return [_item(group, "requirements", venv_ok(), "mtkclient, pyserial, pyusb, lz4, pycryptodomex, Jinja2, PySide6",
                  t("env.venv_missing"), "venv")]


def _os_items():
    group = t("env.group.os")
    if IS_WIN:
        items = [_item(group, "libusb", libusb_ok(), t("env.libusb_ok.windows"), t("env.libusb_missing.windows"), "venv")]
        missing = winusb_missing()
        items.append(_item(group, t("env.winusb_name"), not missing, "Preloader, BROM, Fastboot, Fastbootd",
                           t("env.winusb_missing", modes=", ".join(missing)), "winusb"))
    else:
        items = [_item(group, "libusb", libusb_ok(), t("env.libusb_ok"), t("env.libusb_missing"), "libusb"),
                 _item(group, "e2fsck", runs("e2fsck", "-V"), shutil.which("e2fsck") or "", t("env.e2fsck_missing"),
                       "e2fsprogs")]
    return items
