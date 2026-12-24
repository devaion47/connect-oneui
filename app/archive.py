"""수십 GB를 다루는 파일 작업. 진행도는 tick(done, total) 콜백으로 알린다.

결과물은 임시 이름에 쓰고 다 끝났을 때만 최종 이름으로 옮긴다. 중간에 멈춘 결과를 완성본으로 오인하지 않게 한다.
"""
import hashlib
import json
import os
import shutil
import threading
import time
import zipfile
from pathlib import Path

from .i18n import t

CHUNK = 8 << 20
IS_WIN = os.name == "nt"
FSCTL_SET_SPARSE = 0x000900C4


def _copy(src, dst, tick, done, total):
    for chunk in iter(lambda: src.read(CHUNK), b""):
        dst.write(chunk)
        done += len(chunk)
        tick(done, total)
    return done


def _hash(src, tick, done, total):
    """열린 파일 src의 SHA-256(hex)과 늘어난 done. 읽을 때마다 tick(done, total)을 부른다."""
    h = hashlib.sha256()
    for chunk in iter(lambda: src.read(CHUNK), b""):
        h.update(chunk)
        done += len(chunk)
        tick(done, total)
    return h.hexdigest(), done


def _refuse_existing(path):
    if path.exists():
        raise ValueError(t("archive.exists", path=path))


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k.DeviceIoControl.restype = wintypes.BOOL
    k.SetEndOfFile.argtypes = [wintypes.HANDLE]
    k.SetEndOfFile.restype = wintypes.BOOL
    k.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.GetCompressedFileSizeW.restype = wintypes.DWORD
    return k


def _handle(f):
    import msvcrt
    return msvcrt.get_osfhandle(f.fileno())


def set_sparse(f):
    """열린 파일 f를 희소 파일로 표시한다. 표시하지 못하면(exFAT·FAT) False.
    APFS·ext4는 표시가 필요 없다. NTFS는 표시가 없으면 파일 끝 너머에 쓰거나 늘릴 때 그 사이를 0으로 실제로 쓴다."""
    if not IS_WIN:
        return True
    import ctypes
    from ctypes import wintypes
    f.flush()
    returned = wintypes.DWORD()
    return bool(_kernel32().DeviceIoControl(_handle(f), FSCTL_SET_SPARSE, None, 0, None, 0,
                                            ctypes.byref(returned), None))


def set_size(f, size):
    """열린 파일 f의 크기를 size로 바꾼다. Windows는 truncate로 늘리면 늘린 구간을 0으로 써 채우므로
    파일 끝만 옮긴다(SetEndOfFile). 희소 표시를 한 파일이면 늘린 구간은 디스크를 쓰지 않는다."""
    if not IS_WIN:
        f.truncate(size)
        return
    import ctypes
    f.seek(size)  # 버퍼를 비우고 운영체제의 파일 위치를 옮긴다
    if not _kernel32().SetEndOfFile(_handle(f)):
        raise ctypes.WinError(ctypes.get_last_error())


def allocated_size(path):
    """파일이 디스크에서 실제로 차지하는 바이트. 모르면 None."""
    if not IS_WIN:
        blocks = getattr(Path(path).stat(), "st_blocks", None)
        return None if blocks is None else blocks * 512
    import ctypes
    from ctypes import wintypes
    high = wintypes.DWORD()
    low = _kernel32().GetCompressedFileSizeW(str(path), ctypes.byref(high))
    if low == 0xFFFFFFFF and ctypes.get_last_error():
        return None
    return (high.value << 32) | low


def supports_sparse(folder):
    """folder의 파일 시스템이 희소 파일(쓰지 않은 구간을 디스크에 두지 않음)을 지원하는지 시험 파일로 본다.
    APFS·ext4·NTFS는 지원하고, exFAT·FAT는 늘린 구간을 0으로 실제로 써 채운다. 알 수 없으면 아니라고 본다."""
    folder = Path(folder)
    while not folder.exists() and folder != folder.parent:  # 아직 만들지 않은 세션 폴더면 있는 상위 폴더로 본다
        folder = folder.parent
    probe = folder / ".sparse-probe"
    try:
        with open(probe, "wb") as f:
            if not set_sparse(f):
                return False
            set_size(f, 64 << 20)
        used = allocated_size(probe)
        return used is not None and used < (1 << 20)
    except OSError:
        return False
    finally:
        probe.unlink(missing_ok=True)


def read_sums(folder):
    sums = {}
    path = Path(folder) / "SHA256SUMS"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                digest, name = line.split(maxsplit=1)
                sums[name.lstrip("*")] = digest.lower()
    return sums


def write_sums(folder, names, tick):
    """언락 전 백업 파일의 SHA-256을 SHA256SUMS로 쓴다. 이미 있으면 거부한다."""
    folder = Path(folder)
    target = folder / "SHA256SUMS"
    if target.exists():
        raise ValueError(t("archive.sums_exists"))
    files = [folder / name for name in names]
    total = sum(f.stat().st_size for f in files)
    done, lines = 0, []
    for f in files:
        with f.open("rb") as src:
            digest, done = _hash(src, tick, done, total)
        lines.append(f"{digest}  {f.name}\n")
    target.write_text("".join(lines), encoding="utf-8")


def make_zip(folder, dest, tick_zip, tick_verify):
    """세션 폴더를 zip으로 묶고, 다시 읽어 SHA256SUMS와 대조한 뒤에만 최종 이름으로 옮긴다."""
    folder, dest = Path(folder), Path(dest)
    _refuse_existing(dest)
    # .state(mtkclient 접속 상태), .DS_Store 같은 숨은 파일은 넣지 않는다.
    files = sorted(p for p in folder.rglob("*") if p.is_file() and not p.name.startswith("."))
    total = sum(p.stat().st_size for p in files)
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    _write_zip(part, folder, files, dest.stem, tick_zip, total)
    bad = _first_mismatch(part, read_sums(folder), tick_verify, total)
    if bad:  # Windows는 열려 있는 파일을 지울 수 없어 zip을 닫은 뒤에 지운다.
        part.unlink()
        raise ValueError(t("archive.zip_mismatch", name=bad))
    part.rename(dest)
    return dest


def _write_zip(part, folder, files, top, tick, total):
    """files를 zip(part)의 top/ 아래에 folder 기준 상대 경로로 넣는다."""
    done = 0
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for p in files:
            info = zipfile.ZipInfo.from_file(p, f"{top}/{p.relative_to(folder).as_posix()}")
            info.compress_type = zipfile.ZIP_DEFLATED
            with p.open("rb") as src, zf.open(info, "w", force_zip64=True) as out:
                done = _copy(src, out, tick, done, total)


def _first_mismatch(part, sums, tick, total):
    """zip을 다시 읽어 SHA256SUMS 기록(sums)과 다른 첫 파일 이름. 모두 맞으면 None."""
    done = 0
    with zipfile.ZipFile(part) as zf:
        for info in zf.infolist():
            name = info.filename.split("/", 1)[1]
            with zf.open(info) as src:  # zipfile이 끝에서 CRC를 확인한다.
                digest, done = _hash(src, tick, done, total)
            if name in sums and digest != sums[name]:
                return name
    return None


def unzip(zip_path, dest, tick):
    """zip을 <dest>.part에 풀어 <dest>로 옮기고, emmc_user_full.bin이 있는 폴더를 돌려준다."""
    dest = Path(dest).resolve()
    _refuse_existing(dest)
    part = dest.with_name(dest.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    with zipfile.ZipFile(zip_path) as zf:
        members = [i for i in zf.infolist() if not i.is_dir()]
        total = sum(i.file_size for i in members)
        done = 0
        for info in members:
            target = (part / info.filename).resolve()
            if part not in target.parents:
                raise ValueError(t("archive.zip_outside", name=info.filename))
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                done = _copy(src, out, tick, done, total)
    part.rename(dest)
    return find_session(dest)


def find_session(folder):
    found = sorted(Path(folder).rglob("emmc_user_full.bin"))
    if len(found) != 1:
        raise ValueError(t("archive.session_not_one"))
    return found[0].parent


def releases(out_dir, image=True):
    """완성된 빌드(system.img와 manifest.json이 있는 폴더)를 최신순으로 [(경로, manifest, 만든 시각 문자열)]로 돌려준다.
    image가 False면 이미지를 지우고 manifest만 남은 빌드도 센다. 화면 문구는 부르는 쪽(core.release_label)이 만든다."""
    rows = []
    for m in Path(out_dir).glob("*/manifest.json"):
        if image and not (m.parent / "system.img").is_file():
            continue
        try:
            j = json.loads(m.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not isinstance(j, dict):
            continue
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(m.stat().st_mtime))
        rows.append((m.stat().st_mtime, m.parent, j, when))
    return [(path, manifest, when) for _, path, manifest, when in sorted(rows, key=lambda r: r[0], reverse=True)]
