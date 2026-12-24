"""임시 작업 폴더(connect-oneui/)의 toolchain/ 아래에 직접 받아 쓰는 도구 (mise를 쓰지 않는다).

임시 작업 폴더(도구·다운로드 폴더)는 NPAY_TEMP → 기억해 둔 위치(work/temp-root) →
tempfile.gettempdir()/connect-oneui(macOS·Linux $TMPDIR 또는 /tmp, Windows %TEMP%) 순서로 정한다.
work/temp-root의 첫 줄은 폴더, 둘째 줄이 "chosen"이면 사용자가 시작 화면에서 고른 폴더라 비어 있어도 쓴다.
표시가 없으면(예전에 쓴 OS 임시 폴더) 파일이 남아 있을 때만 쓴다(OS가 임시 폴더를 비운 경우).
받은 파일은 같은 폴더의 downloads/에 둔다. 실행기(NpayConnect.sh, .ps1)도 같은 규칙을 쓴다.
OS가 임시 폴더를 비우면 실행기와 1단계가 다시 받는다.

받을 파일과 SHA-256은 app/toolchain.lock에 고정한다. 실행기(NpayConnect.sh, NpayConnect.ps1)도 같은 파일에서
python 줄을 읽어 Python을 먼저 준비한다. 나머지(platform-tools)는 1단계(의존성 설치)가
이 모듈로 받는다. 풀 때는 임시 폴더에 푼 뒤 이름을 바꿔 원자적으로 설치하고, 압축 밖으로 나가는 경로는 거절한다.
"""
import hashlib
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from collections import namedtuple
from pathlib import Path

from .i18n import t

ROOT = Path(__file__).resolve().parents[1]
TEMP_ROOT_FILE = ROOT / "work" / "temp-root"  # 임시 작업 폴더 위치. 실행기와 같이 쓴다.
CHOSEN_MARK = "chosen"


def saved_temp_root():
    """work/temp-root에서 (폴더, 사용자가 고른 폴더인지)를 읽는다. 없으면 (None, False)."""
    try:
        lines = TEMP_ROOT_FILE.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None, False
    if not lines or not lines[0].strip():
        return None, False
    return Path(lines[0].strip()), len(lines) > 1 and lines[1].strip() == CHOSEN_MARK


def default_temp_root():
    return Path(tempfile.gettempdir()) / "connect-oneui"


def temp_root():
    """임시 작업 폴더. NPAY_TEMP → 사용자가 고른 폴더 → 기억해 둔 OS 임시 폴더(파일이 남아 있을 때) → 기본."""
    if os.environ.get("NPAY_TEMP"):
        return Path(os.environ["NPAY_TEMP"])
    saved, chosen = saved_temp_root()
    if saved and (chosen or (saved.is_dir() and any(saved.iterdir()))):
        return saved
    return default_temp_root()


def remember_temp_root():
    """지금 임시 작업 폴더를 work/temp-root에 남겨, OS 임시 폴더 위치가 바뀌어도 받아 둔 파일을 계속 쓴다.
    사용자가 고른 폴더라는 표시는 그대로 둔다."""
    try:
        TEMP_ROOT_FILE.parent.mkdir(parents=True, exist_ok=True)
        TEMP_ROOT_FILE.write_text(str(TEMP) + "\n" + (CHOSEN_MARK + "\n" if CHOSEN else ""), encoding="utf-8")
    except OSError:
        pass


def choose_temp_root(path):
    """시작 화면에서 고른 도구·다운로드 폴더를 기억하고 이 프로세스에도 바로 적용한다. None이면 기본(OS 임시 폴더)으로
    돌아간다. 이미 받은 도구는 옮기지 않는다(새 위치에 다시 받는다)."""
    global TEMP, DIR, DOWNLOADS, CHOSEN
    TEMP_ROOT_FILE.parent.mkdir(parents=True, exist_ok=True)
    if path is None:
        TEMP, CHOSEN = default_temp_root(), False
    else:
        TEMP, CHOSEN = Path(path), True
        TEMP.mkdir(parents=True, exist_ok=True)
    DIR, DOWNLOADS = TEMP / "toolchain", TEMP / "downloads"
    remember_temp_root()


TEMP = temp_root()
CHOSEN = not os.environ.get("NPAY_TEMP") and saved_temp_root() == (TEMP, True)
DIR = TEMP / "toolchain"
DOWNLOADS = TEMP / "downloads"  # 받는 중인 파일: toolchain/
LOCK = ROOT / "app" / "toolchain.lock"
IS_WIN = os.name == "nt"
MARKER = ".sha256"  # 설치를 마친 폴더에 받은 파일의 SHA-256을 남긴다.
# 1단계가 받는 도구. python은 실행기가 준비하고, wdi-simple은 WinUSB 설치 때만 받는다.
TOOLS = ("platform-tools",)

Artifact = namedtuple("Artifact", "name version url sha256")


class ToolchainError(Exception):
    pass


def platform_key():
    """lock 파일의 플랫폼 이름. 지원하지 않으면 None."""
    machine = platform.machine().lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(machine)
    system = {"darwin": "macos", "linux": "linux", "win32": "windows"}.get(sys.platform)
    if sys.platform.startswith("linux"):
        system = "linux"
    if not arch or not system:
        return None
    key = f"{system}-{arch}"
    return key if key in ("macos-arm64", "macos-x64", "linux-x64", "windows-x64") else None


def read_lock(path=None):
    """{(이름, 플랫폼): Artifact}"""
    rows = {}
    for line in Path(path or LOCK).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, version, plat, url, sha = line.split()
        rows[(name, plat)] = Artifact(name, version, url, sha.lower())
    return rows


def artifact(name, plat=None):
    """이 플랫폼에서 받을 파일. lock에 없으면 None."""
    return read_lock().get((name, plat or platform_key()))


def _required_artifact(name):
    """이 플랫폼에서 받을 파일. lock에 없으면 ToolchainError."""
    a = artifact(name)
    if a is None:
        raise ToolchainError(t("toolchain.unsupported", name=name, platform=platform_key() or platform.machine()))
    return a


def home(name):
    return DIR / name / _required_artifact(name).version


def is_installed(name):
    a = artifact(name)
    if a is None:
        return False
    marker = DIR / name / a.version / MARKER
    return marker.is_file() and marker.read_text(encoding="utf-8").strip() == a.sha256


def missing():
    """이 플랫폼에서 받아야 하는데 아직 없는 도구 (python, wdi-simple 제외)."""
    return [n for n in TOOLS if artifact(n) is not None and not is_installed(n)]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(name, path):
    a = artifact(name)
    got = sha256(path)
    if a is None or got != a.sha256:
        raise ToolchainError(t("toolchain.checksum_mismatch", name=name, expected=a.sha256 if a else "-", actual=got))


def fetch(name, dest, progress=None):
    """lock의 URL에서 dest로 받고 SHA-256을 확인한다. progress(done, total)를 받으면 진행도를 알린다."""
    a = _required_artifact(name)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    remember_temp_root()
    part = dest.with_name(dest.name + ".part")
    _download(a.url, part, progress)
    try:
        verify(name, part)
    except ToolchainError:
        part.unlink(missing_ok=True)
        raise
    part.replace(dest)
    return dest


def _download(url, path, progress):
    request = urllib.request.Request(url, headers={"User-Agent": "connect-oneui"})
    with urllib.request.urlopen(request, timeout=60) as response, open(path, "wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)


def win_long(path):
    """Windows 확장 경로(\\\\?\\). 압축 안의 깊은 경로가 MAX_PATH(260자)를 넘어도 만들고 지울 수 있다.
    절대 경로를 받는다. 이미 확장 경로면 그대로 둔다."""
    path = str(path)
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):  # \\server\share
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def long_path(path):
    """파일을 만들고 지울 때 쓸 경로. Windows만 확장 경로로 바꾸고, 경로 검사는 원래 경로로 한다."""
    return Path(win_long(os.path.abspath(path))) if IS_WIN else Path(path)


def _inside(root, target):
    root = os.path.realpath(root)
    target = os.path.realpath(target)
    return target == root or target.startswith(root + os.sep)


def _unsafe(path):
    return ToolchainError(t("toolchain.unsafe_path", path=path))


def _extract_zip(archive, dest):
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            target = dest / info.filename
            if not _inside(dest, target) or Path(info.filename).is_absolute():
                raise _unsafe(info.filename)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                _extract_zip_link(z, info, dest, target)
            elif info.is_dir():
                long_path(target).mkdir(parents=True, exist_ok=True)
            else:
                _extract_zip_file(z, info, target, mode)


def _extract_zip_link(z, info, dest, target):
    """zip 안의 심볼릭 링크. 풀 폴더 밖을 가리키면 거절하고, Windows에서는 만들지 않는다."""
    link = z.read(info).decode()
    if not _inside(dest, os.path.join(os.path.dirname(target), link)):
        raise _unsafe(info.filename)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not IS_WIN:
        os.symlink(link, target)


def _extract_zip_file(z, info, target, mode):
    long_path(target.parent).mkdir(parents=True, exist_ok=True)
    with z.open(info) as src, open(long_path(target), "wb") as out:
        shutil.copyfileobj(src, out)
    if not IS_WIN and mode & 0o111:  # zip에 남은 실행 비트를 살린다 (adb 등).
        os.chmod(target, (mode & 0o777) | 0o200)


def _extract_tar(archive, dest):
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            target = dest / member.name
            if Path(member.name).is_absolute() or not _inside(dest, target):
                raise _unsafe(member.name)
            if (member.issym() or member.islnk()) and not _inside(
                    dest, os.path.join(os.path.dirname(target), member.linkname) if member.issym()
                    else dest / member.linkname):
                raise _unsafe(member.name)
        # data 필터는 경로 탈출과 특수 파일을 한 번 더 막고, 실행 비트는 남긴다.
        try:
            tar.extractall(dest, filter="data")
        except tarfile.FilterError as exc:
            raise _unsafe(str(exc)) from exc


def is_mac_junk(name):
    """macOS가 만드는 부속 파일. exFAT 같은 볼륨에서는 새 파일마다 확장 속성(com.apple.provenance)을 담은 ._이름 파일이
    생겨서, 최상위 폴더가 하나뿐인지 셀 때 빼야 한다."""
    return name.startswith("._") or name == ".DS_Store"


def extract(name, archive):
    """받은 파일을 home(name)에 원자적으로 푼다. 최상위 폴더가 하나뿐이면 벗겨 낸다. 압축이 아니면 그대로 둔다."""
    a = artifact(name)
    target = home(name)
    remember_temp_root()
    tmp = target.parent / f".tmp-{a.version}-{os.getpid()}"
    shutil.rmtree(long_path(tmp), ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        _unpack(a.url, archive, tmp)
        root = _single_root(tmp)
        (root / MARKER).write_text(a.sha256 + "\n", encoding="utf-8")
        if target.exists():
            shutil.rmtree(long_path(target))
        long_path(root).rename(long_path(target))
    finally:
        shutil.rmtree(long_path(tmp), ignore_errors=True)
    return target


def _unpack(url, archive, dest):
    """URL의 확장자로 압축 종류를 정해 dest에 푼다. 압축이 아니면 파일을 그대로 둔다."""
    lower = url.lower()
    if lower.endswith((".tar.gz", ".tgz")):
        _extract_tar(archive, dest)
    elif lower.endswith(".zip"):
        _extract_zip(archive, dest)
    else:
        shutil.copyfile(archive, dest / Path(url).name)


def _single_root(folder):
    """(부속 파일을 빼면) 폴더 하나만 있으면 그 폴더, 아니면 folder 자체."""
    entries = [p for p in folder.iterdir() if not is_mac_junk(p.name)]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return folder


def install(name, progress=None):
    """받기 → 확인 → 풀기. 이미 같은 파일로 설치돼 있으면 그대로 둔다."""
    if is_installed(name):
        return home(name)
    archive = DIR / ".downloads" / Path(artifact(name).url).name
    try:
        fetch(name, archive, progress)
        return extract(name, archive)
    finally:
        archive.unlink(missing_ok=True)


def python_exe():
    """실행기가 받은 Python. 없으면 None."""
    if not is_installed("python"):
        return None
    base = home("python")
    exe = base / "python.exe" if IS_WIN else base / "bin" / "python3"
    return exe if exe.exists() else None


def bin_dirs():
    """PATH 앞에 둘 폴더 (설치된 것만)."""
    dirs = []
    if is_installed("platform-tools"):
        dirs.append(home("platform-tools"))
    return [d for d in dirs if d.is_dir()]
