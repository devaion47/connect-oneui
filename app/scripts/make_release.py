#!/usr/bin/env python3
"""GitHub 릴리즈에 붙일 파일을 만든다. 배포본을 만드는 사람만 쓴다. 올리는 일은 하지 않는다.

우리 프로그램을 컴파일하고(compile_ours.py), 받는 사람과 같은 방법으로 이미지를 만들어 SHA-256을 배포본에 적은 뒤, 지난 배포의
이미지와의 차이로 무선 업데이트를 만든다(ota_patch.py). 이미지에는 삼성 파일이 들어 있으므로 <out>/build에 두고 올리지 않는다.
올릴 것은 <out>/upload에만 있다. 서명 키는 어디에도 넣지 않는다.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.i18n import t  # noqa: E402
import build_rom  # noqa: E402
from build_rom import require  # noqa: E402
import compile_ours  # noqa: E402
import ota_patch  # noqa: E402
import windows_launcher  # noqa: E402

NAME = "connect-oneui"
CODE = ("app", "docs", "sdk", "templates", "tests")  # 이 폴더들과 맨 위의 파일들이 배포본에 들어간다
TOP = ("AGENTS.md", "LICENSE", "NpayConnect.ps1", "NpayConnect.sh", "README.en.md", "README.md", "requirements.txt")
SECRET = (".pem", ".p12", ".pass", ".key", ".img", ".blocks")  # 코드 폴더에 있으면 안 되는 것


def code_files(root=ROOT):
    """배포본에 넣을 {배포본 안의 이름: 경로}. 키나 이미지가 섞여 있으면 멈춘다."""
    files = {name: root / name for name in TOP}
    for folder in CODE:
        for path in sorted((root / folder).rglob("*")):
            name = path.relative_to(root)
            if path.is_file() and not any(part == "__pycache__" or part.startswith(".") for part in name.parts):
                files[name.as_posix()] = path
    for name in files:
        require(not name.endswith(SECRET), t("make_release.secret", name=name))
    return files


def pack(prebuilt, out, exe, root=ROOT):
    """코드와 우리 프로그램을 묶은 connect-oneui.tar.gz(macOS·Linux)와 .zip(Windows), 실행기. 압축 파일에는 만든 사람의 이름을 남기지 않는다."""
    files = code_files(root) | {exe.name: exe} | {f"prebuilt/{path.name}": path for path in sorted(prebuilt.iterdir())}

    def plain(info):
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info
    with tarfile.open(out / f"{NAME}.tar.gz", "w:gz") as tar, zipfile.ZipFile(out / f"{NAME}.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name, path in sorted(files.items()):
            tar.add(path, f"{NAME}/{name}", filter=plain)
            z.write(path, f"{NAME}/{name}")
    for path in (exe, root / "NpayConnect.sh", root / "NpayConnect.ps1"):  # 따로 받아 바로 실행하는 것
        shutil.copyfile(path, out / path.name)


def check_address(url, root=ROOT):
    """실행기가 새 버전을 받는 주소와 단말이 업데이트를 받는 주소는 같은 릴리즈여야 한다."""
    for name, archive in (("NpayConnect.sh", "tar.gz"), ("NpayConnect.ps1", "zip")):
        require(f"{url}{NAME}.{archive}" in (root / name).read_text(encoding="utf-8"), t("make_release.other_address", name=name, url=url))


def make(args):
    out = args.out.resolve()
    check_address(args.ota_url)
    require(not out.exists(), t("make_release.out_exists", path=out))
    prebuilt, built, upload = out / "prebuilt", out / "build", out / "upload"
    out.mkdir(parents=True)
    info = compile_ours.compile_all(args, prebuilt)
    subprocess.run([sys.executable, Path(build_rom.__file__), "--base", args.base, "--prebuilt", prebuilt, "--out", built], check=True)
    manifest = json.loads((built / "manifest.json").read_text(encoding="utf-8"))
    listed = json.loads((prebuilt / "prebuilt.json").read_text(encoding="utf-8")) | {"system_sha256": manifest["system_sha256"]}
    (prebuilt / "prebuilt.json").write_text(json.dumps(listed, indent=2) + "\n", encoding="utf-8")
    report = ota_patch.publish(built, args.old, args.base, upload, args.ota_key, args.notes.read_text(encoding="utf-8") if args.notes else "")
    with tempfile.TemporaryDirectory() as work:
        exe = Path(work) / "NpayConnect.exe"
        windows_launcher.build(args.ndk, exe, info["version"], Path(work))
        pack(prebuilt, upload, exe)
    print(t("make_release.done", version=info["version"], path=upload))
    for version, (size, _) in report.items():
        print(t("ota_patch.download", version=version, size=ota_patch.readable(size)))


def main():
    p = argparse.ArgumentParser(description=t("make_release.help.description"))
    p.add_argument("--base", required=True, type=Path, help=t("ota_patch.help.base"))
    p.add_argument("--old", action="append", default=[], type=Path, help=t("ota_patch.help.old"))
    p.add_argument("--out", required=True, type=Path, help=t("make_release.help.out"))
    p.add_argument("--notes", type=Path, metavar="TXT", help=t("ota_patch.help.notes"))
    compile_ours.add_arguments(p)
    make(p.parse_args())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise SystemExit(str(e))
