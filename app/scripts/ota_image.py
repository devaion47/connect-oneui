"""무선 업데이트를 받는 데 필요한 것을 이미지에 넣는다. build_rom.py가 쓴다.

업데이트 앱, root 쪽 프로그램, 이 빌드가 무엇인지 적은 release.txt, 업데이트의 서명을 알아볼 공개 키다. 단말에 깔려 있는
빌드에 이것이 이미 들어 있어야 다음 빌드를 무선으로 받는다. 올릴 파일은 ota_patch.py가 만든다.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.i18n import t  # noqa: E402

TEMPLATES = ROOT / "templates" / "ota"
# 단말이 여기에 파일 이름을 이어 붙이므로 로그인 정보나 ?, #은 쓸 수 없다
SERVER_URL = r"https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~%/-]*)?"
ETC = "/system/etc/npay-ota"
APP = "/system/priv-app/NpayUpdate"
FILES = {  # {이미지 안 경로: (templates/ota의 파일, 권한)}
    "/system/bin/npay-ota": ("npay-ota", 0o755),
    "/system/bin/npay-ota-guard": ("npay-ota-guard", 0o755),
    "/system/etc/init/npay-ota.rc": ("npay-ota.rc", 0o644),
    "/system/etc/sysconfig/npay-update.xml": ("npay-update-sysconfig.xml", 0o644),
    "/system/etc/default-permissions/npay-update.xml": ("npay-update-permissions.xml", 0o644),
}
# product의 build.prop에 넣는다. 새 system을 /data에 쓰는 것은 지금 도는 system의 gsid라서, 처음 까는 빌드부터 있어야 한다.
PROPS = {
    # true면(순정 vendor의 값) gsid가 새 system의 크기에 더해 super만큼(9.7GB)의 빈자리를 요구한다
    "ro.virtual_ab.enabled": "false",
    # init은 이미지로 켜질 때만 이 값을 끈다. 켤 때마다 값이 다르면 apexd가 Play로 받은 시스템 모듈을 지운다. 늘 꺼 둔다
    "apexd.config.use_fiemap": "false",
}


def url(value):
    """--ota-url의 값. HTTPS 주소만 받고 끝을 /로 맞춘다. 단말은 여기에 파일 이름을 이어 붙인다."""
    value = value.strip()
    if value and not re.fullmatch(SERVER_URL, value):
        raise argparse.ArgumentTypeError(t("compile_ours.ota.bad_url", url=value))
    return value.rstrip("/") + "/" if value else ""


def version(value):
    """--ota-version의 값. 단말이 읽을 수 있는 정수(16자리까지)만 받는다."""
    if not re.fullmatch("[1-9][0-9]{0,15}", value):
        raise argparse.ArgumentTypeError(t("compile_ours.ota.bad_version", version=value))
    return int(value)


def prepare(args, device, rom, base):
    """(업데이트 정보, 공개 키). 받을 곳(GitHub 릴리즈)에는 폴더가 없어 flat이다. 단말은 주소에 파일 이름만 이어 붙인다. 버전을 정하지 않았으면 지금(UTC)이다. 서명 키가 없으면 만들지 않고 멈춘다. 새 키로 만들면
    이미 설치한 단말은 이 빌드가 나온 것을 알지 못한다."""
    import ota_keys  # pycryptodomex가 없는 Python에서도 다른 빌드와 설치는 되게 여기서 부른다
    if not args.ota_key.is_file():
        raise ValueError(t("compile_ours.ota.no_key", path=args.ota_key))
    key = ota_keys.load(args.ota_key)
    der = ota_keys.public_der(key)
    now = int(datetime.now(timezone.utc).strftime("%Y%m%d%H%M"))
    return {"version": args.ota_version or now, "device": device, "rom": rom, "base": base, "key": ota_keys.key_id(der),
            "server": args.ota_url, "flat": "yes"}, der


def add(w, info, der, jar, apk):
    """w(build_rom.ImageWriter)의 이미지에 넣는다. 정책과 속성, init은 build_rom.py와 oneui.py가 고친다."""
    for folder in (ETC, ETC + "/keys", APP):
        w.mkdir(folder)
    for path, (name, mode) in FILES.items():
        w.put(path, (TEMPLATES / name).read_bytes(), mode)
    w.put(ETC + "/release.txt", "".join(f"{name}={info[name]}\n" for name in ("version", "device", "rom", "base", "server", "flat")).encode())
    w.put(f"{ETC}/keys/{info['key']}.der", der)
    w.put("/system/framework/npay-ota.jar", jar.read_bytes())
    w.put(APP + "/NpayUpdate.apk", apk.read_bytes())
