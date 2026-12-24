"""Windows에서 더블클릭하는 NpayConnect.exe를 만든다(app/windows/launcher.c, 안에 NpayConnect.ps1).

배포본을 만드는 사람만 쓴다. NDK에 든 clang, lld-link, llvm-rc, llvm-dlltool이면 되고 Windows나 Windows SDK는 필요 없다.
같은 소스와 버전이면 같은 파일이 나온다. 코드 서명은 하지 않으므로 처음 열 때 Windows가 경고할 수 있다.
"""
from pathlib import Path
import re
import struct
import subprocess
import zlib

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "app" / "windows" / "launcher.c"
SCRIPT = ROOT / "NpayConnect.ps1"
USER32 = ("MessageBoxW",)
MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
<trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
<requestedExecutionLevel level="asInvoker" uiAccess="false"/></requestedPrivileges></security></trustInfo>
<application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
<dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true</dpiAware></windowsSettings></application>
<compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
<supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/></application></compatibility></assembly>
"""


# 창의 앱 표시(app/gui_theme.py의 paint_app_mark)와 같은 모양: (왼쪽, 위, 폭, 높이, 모서리, 색, 그리는 가장 작은 크기). 뒤의 것이 위에 온다
MARK = ((0, 0, 1, 1, .22, 0x3182F6, 0), (.22, .12, .56, .76, .07, 0x4A4F57, 0), (.255, .155, .392, .66, .035, 0x15171B, 0),
        (.696, .12, .035, .365, 0, 0x6E8CFF, 0), (.696, .591, .035, .152, .017, 0x2FC07A, 24))


def png(size):
    """아이콘 한 장(RGBA PNG). 점마다 16곳을 보고 평균을 낸다."""
    shapes = [(x, y, x + max(w, 1 / size), y + h, r, color.to_bytes(3, "big")) for x, y, w, h, r, color, least in MARK if size >= least]
    rows, fine = [], [(i + .5) / 4 for i in range(4)]

    def color_at(x, y):
        found = None
        for left, top, right, bottom, r, color in shapes:
            if left <= x < right and top <= y < bottom:
                dx, dy = max(left + r - x, x - right + r, 0), max(top + r - y, y - bottom + r, 0)
                if dx * dx + dy * dy <= r * r or not r:
                    found = color
        return found
    for row in range(size):
        line = bytearray([0])  # 거르지 않은 줄
        for column in range(size):
            seen = [c for c in (color_at((column + i) / size, (row + j) / size) for j in fine for i in fine) if c]
            line += bytes(sum(c[n] for c in seen) // len(seen) if seen else 0 for n in range(3)) + bytes([255 * len(seen) // 16])
        rows.append(bytes(line))

    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")


def icon(sizes=(16, 24, 32, 48, 64, 256)):
    images = [png(size) for size in sizes]
    head, at = struct.pack("<HHH", 0, 1, len(sizes)), 6 + 16 * len(sizes)
    for size, data in zip(sizes, images):
        head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), at)
        at += len(data)
    return head + b"".join(images)


def resources(version):
    """버전은 연월일시분(202612241130)이다. Windows의 버전 칸은 16비트 넷이라 연.월.일.시분으로 나눈다."""
    text = str(version)
    parts = [int(text[a:b] or 0) for a, b in ((0, 4), (4, 6), (6, 8), (8, 12))]
    numbers = ",".join(map(str, parts))
    return f'''1 ICON "app.ico"
1 24 "app.manifest"
1 10 "NpayConnect.ps1"
1 VERSIONINFO
FILEVERSION {numbers}
PRODUCTVERSION {numbers}
FILEOS 0x40004
FILETYPE 0x1
BEGIN
BLOCK "StringFileInfo"
BEGIN
BLOCK "040904B0"
BEGIN
VALUE "FileDescription", "Connect One UI setup"
VALUE "FileVersion", "{text}"
VALUE "LegalCopyright", "GPL-3.0. Based on npay-connect by nabi-chan."
VALUE "OriginalFilename", "NpayConnect.exe"
VALUE "ProductName", "connect-oneui"
VALUE "ProductVersion", "{text}"
END
END
BLOCK "VarFileInfo"
BEGIN
VALUE "Translation", 0x0409, 0x04B0
END
END
'''


def build(ndk, out, version, work):
    """work(빈 폴더)에서 만들어 out에 둔다."""
    tools = next(iter(sorted(Path(ndk).glob("toolchains/llvm/prebuilt/*/bin"))), None)
    if tools is None:
        raise FileNotFoundError(ndk)
    exe = ".exe" if (tools / "clang.exe").is_file() else ""

    def run(tool, *args):
        subprocess.run([tools / (tool + exe), *args], check=True, cwd=work)
    names = re.findall(r"(?m)^API [\w ]+?\*?(\w+)\(", SOURCE.read_text(encoding="utf-8"))
    for dll, wanted in (("kernel32", [name for name in names if name not in USER32]), ("user32", USER32)):
        (work / f"{dll}.def").write_text(f"LIBRARY {dll}.dll\nEXPORTS\n" + "".join(f"{name}\n" for name in wanted), encoding="ascii")
        run("llvm-dlltool", "-m", "i386:x86-64", "-d", f"{dll}.def", "-l", f"{dll}.lib")
    (work / "app.ico").write_bytes(icon())
    (work / "app.manifest").write_text(MANIFEST, encoding="ascii")
    (work / "NpayConnect.ps1").write_bytes(SCRIPT.read_bytes())
    (work / "app.rc").write_text(resources(version), encoding="ascii")
    run("llvm-rc", "/no-preprocess", "/fo", "app.res", "app.rc")
    run("clang", "--target=x86_64-pc-windows-msvc", "-std=c17", "-Wall", "-Wextra", "-Werror", "-O2", "-ffreestanding", "-fno-stack-protector",
        "-mno-stack-arg-probe", "-c", SOURCE, "-o", "launcher.obj")
    run("lld-link", "/nologo", "/entry:start", "/subsystem:console", "/nodefaultlib", "/Brepro", "/machine:x64", "/dynamicbase", "/nxcompat",
        "/highentropyva", "/manifest:no", f"/out:{Path(out).resolve()}", "launcher.obj", "app.res", "kernel32.lib", "user32.lib")
