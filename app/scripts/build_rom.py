#!/usr/bin/env python3
"""삼성 펌웨어로 만든 베이스(import_firmware.py)에 우리 파일을 넣어 단말에 쓸 system 이미지를 만든다.

이미지는 app/scripts/ext4img.py가 고친다(debugfs 없음). 컴파일하지 않고 배포본에 든 prebuilt/를 넣기만 하므로 Python만 있으면
macOS·Linux·Windows 어디서나 돌고, 같은 배포본이면 누가 만들어도 같은 이미지가 나온다. 그래야 모두가 같은 무선 업데이트를 받는다.
"""
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.i18n import t  # noqa: E402
from app.progress import Progress, copy_file, sha256_file  # noqa: E402
from ext4img import Ext4Error, Ext4Image  # noqa: E402
import oneui  # noqa: E402
import ota_format  # noqa: E402
import ota_image  # noqa: E402

PROFILE = "connect-oneui-9"
SELINUX = "/system/etc/selinux/"
TEMPLATES = ROOT / "templates"
SCREEN_TIMEOUT = 2147483647  # 화면을 끄지 않는다. 벽이나 탁자에 두고 늘 전원을 꽂아 쓰는 단말이다. 설정에서 바꿀 수 있다
LEDS = [{"zone": zone, "color": color, "path": f"/devices/platform/{bus}/leds/{color}_{zone}/"}
        for zone, bus in [("msr", "11011000.i2c/i2c-4/4-0065"), ("ic", "11016000.i2c/i2c-5/5-0065")]
        for color in ("red", "green", "blue")]
# IR LED의 sysfs 장치 경로(/sys/class/leds/IRled가 가리키는 곳). templates/ir/npay-ir.rc.j2(권한)와 ir.cil.j2(SELinux 라벨)가 쓴다.
# genfscon은 링크가 아니라 실제 경로에 붙어야 한다.
# 2026-12-20 23.2 디버그 롬 실기기에서 /sys/class/leds/IRled가 가리키는 곳(gpio-leds 드라이버)을 확인했다.
# 플랫폼 정책은 /sys/class/leds를 sysfs_leds로 두지만, 이 노드는 더 긴 경로의 genfscon이 이긴다
IR_LED = "/devices/platform/gpio-leds/leds/IRled/"


@dataclass(frozen=True)
class Base:
    """import_firmware.py가 만드는 베이스 이미지."""
    size: int
    sha256: str
    version: str  # 펌웨어의 빌드 번호(ro.build.PDA)
    rom: str = "oneui-9"
    variant: str = "oneui-9-full"
    mapping: str = "202604"  # plat_sepolicy_and_mapping.sha256에 들어간 SELinux mapping(/system/etc/selinux/mapping/)


# Galaxy Tab A11 Wi-Fi(SM-X133, KOO) 순정 펌웨어 X133DXU5CZK3. 단말 한 대에서 부팅했다(2026-12-22).
BASE = Base(4798525440, "b0fc1c8e571ce88062c950d73b0a8195b31d07311840672e3adb9da491227bdb", "X133DXU5CZK3")
# 배포본에 든 우리 프로그램과 앱(compile_ours.py가 만든다). 저장소에는 없다.
PREBUILT = ROOT / "prebuilt"
PREBUILT_FILES = ("npay-reader", "npay-ir", "npay-light", "npay-tap", "npay-display", "npay-hardware-sdk.jar", "npay-diag.jar",
                  "npay-hwtest.apk", "npay-light.apk", "npay-display.apk", "npay-ramplus.apk", "npay-ota.jar", "npay-update.apk", "ota.der")
# 하드웨어 점검 앱. 사용자가 지울 수 있게 /system/app이 아니라 파일로만 넣고, 부팅 뒤 npay-defaults가 빌드마다 한 번
# "pm install -r -g"로 일반 앱으로 설치한다(실행 권한도 그때 허용한다).
HWTEST_PACKAGE = "kr.npay.connect.hwtest"
HWTEST_APK = "/system/etc/npay-hwtest/NpayHwTest.apk"
HWTEST_SOURCES = ROOT / "sdk" / "src" / "hwtest"
OTA_DEVICE = "npay-nc1-kis-p10006"  # 무선 업데이트를 받아도 되는 단말. 목록과 이미지에 적힌 것이 같아야 받는다

# RAM Plus 메뉴의 글만 바꾸는 오버레이(One UI). 메뉴가 든 디바이스 케어는 Play 스토어가 새 버전으로 올려서, 이미지 안의 앱을 고치면
# 보이지 않는다(2026-12-24 실기). 자원의 이름으로 덧씌우므로 앱이 올라가도 이름이 같으면 남는다
RAM_PLUS_TEXTS = "/system/product/overlay/NpayRamPlus.apk"

LANGUAGE = "ko-KR"  # 이미지의 기본 언어(ro.product.locale). 첫 설정에서 다른 언어를 고를 수 있다
# product의 build.prop은 마지막에 읽혀, 같은 이름이면 단말 vendor와 system의 값보다 앞선다.
PRODUCT_PROP = "/system/product/etc/build.prop"

# --boot-debug: 부팅 초기부터 승인 없이 ADB를 연다. USB-C 스위치는 npay-usb가 옮긴다.
BOOT_DEBUG_PROPS = {"persist.sys.usb.config": "adb", "ro.adb.secure": "0"}



def digest(path):
    """SHA-256. 큰 파일(이미지)이면 설치 도우미의 작업 막대에 진행을 알린다(app/progress.py)."""
    return sha256_file(path)


def note(name, **values):
    """빌드 단계 안내 한 줄. 이미지 복사·컴파일처럼 출력 없이 오래 걸리는 구간 앞에 찍는다."""
    print(t(f"build_rom.stage.{name}", **values), flush=True)


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def checked_ext4_size(path):
    with path.open("rb") as f:
        f.seek(1024)
        sb = f.read(1024)
    require(sb[56:58] == b"\x53\xef", t("build_rom.base.not_ext4"))
    blocks = int.from_bytes(sb[4:8], "little")
    if int.from_bytes(sb[96:100], "little") & 0x80:
        blocks += int.from_bytes(sb[336:340], "little") << 32
    shift = int.from_bytes(sb[24:28], "little")
    require(shift <= 6 and blocks > 0, t("build_rom.base.bad_geometry"))
    size = blocks * (1024 << shift)
    require(size <= path.stat().st_size, t("build_rom.base.truncated"))
    return size


def with_props(text, props):
    """build.prop에서 같은 이름의 줄을 빼고 끝에 더한다."""
    lines = [line for line in text.splitlines() if line.split("=", 1)[0] not in props]
    return "\n".join([*lines, "# Npay Connect", *(f"{name}={value}" for name, value in props.items())]) + "\n"


def patch_locale(text, language):
    """build.prop의 기본 언어를 바꾼다."""
    lines = text.splitlines()
    found = [i for i, line in enumerate(lines) if line.startswith("ro.product.locale=")]
    require(len(found) == 1, t("build_rom.image.locale"))
    lines[found[0]] = "ro.product.locale=" + language
    return "\n".join(lines) + "\n"


def render(name, **values):
    """templates/<name>을 Jinja로 렌더링한다. 없는 변수는 오류로 멈춘다(StrictUndefined)."""
    from jinja2 import Environment, FileSystemLoader, StrictUndefined
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), trim_blocks=True, lstrip_blocks=True,
                      keep_trailing_newline=True, undefined=StrictUndefined, autoescape=False)
    return env.get_template(name).render(**values)


def template_digests():
    """templates/ 안 모든 파일의 SHA-256. 빌드 id 계산에 쓴다. Windows의 git이 줄바꿈을 CRLF로 바꿨으면 멈춘다. 그대로 넣은 셸
    스크립트는 단말에서 돌지 않는다."""
    digests = {}
    for p in sorted(TEMPLATES.rglob("*")):
        if p.is_file():
            data, name = p.read_bytes(), p.relative_to(TEMPLATES).as_posix()
            require(b"\r\n" not in data or b"\0" in data, t("build_rom.templates.crlf", name=name))
            digests[name] = hashlib.sha256(data).hexdigest()
    return digests


def defaults_scripts(build_id, adb="off"):
    """부팅 뒤 기본값 스크립트(npay-adb, npay-defaults, npay-usb)를 렌더링한다. {이미지 경로: 내용}"""
    values = {"build_id": build_id, "adb": adb, "screen_timeout_ms": SCREEN_TIMEOUT, "hw_test_apk": HWTEST_APK}
    return {f"/system/bin/{name}": render(f"boot/{name}.j2", **values).encode() for name in ("npay-adb", "npay-defaults", "npay-usb")}


def copy_base(base, image):
    """베이스를 image로 복사하고 크기와 SHA-256을 확인한다."""
    size = base.stat().st_size
    require(size == BASE.size, t("build_rom.base.unknown_size"))
    note("copy", size=f"{size / (1 << 30):.1f}")
    copy_file(base, image)
    note("hash_base")
    require(digest(image) == BASE.sha256, t("build_rom.base.unknown_hash"))


def read_prebuilt(folder):
    """배포본에 든 우리 파일의 목록(prebuilt.json). 빠졌거나 바뀐 것이 있으면 멈춘다."""
    require((folder / "prebuilt.json").is_file(), t("build_rom.prebuilt.missing", path=folder))
    made = json.loads((folder / "prebuilt.json").read_text(encoding="utf-8"))
    require(set(made["files"]) == set(PREBUILT_FILES), t("build_rom.prebuilt.changed", name="prebuilt.json"))
    for name, sha in made["files"].items():
        require((folder / name).is_file() and digest(folder / name) == sha, t("build_rom.prebuilt.changed", name=name))
    return made


def compute_build_id(made, options):
    """같은 배포본과 옵션이면 같은 값이다. 단말은 이 값이 바뀐 첫 부팅을 새 빌드의 첫 부팅으로 본다. 데이터를 두고 업데이트할 때
    Android도 이 값으로 바뀐 것을 알아채므로, 이미지를 고치는 코드만 바뀌어도 달라야 한다."""
    code = {name: hashlib.sha256(Path(__file__).with_name(name).read_text(encoding="utf-8").encode()).hexdigest()
            for name in ("build_rom.py", "ext4img.py", "ogg_lead.py", "oneui.py", "ota_image.py")}
    inputs = [BASE.sha256, options, template_digests(), code, made["ota"], made["files"]]
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]


class ImageWriter:
    """이미지에 파일·폴더를 넣고 바로 다시 읽어 내용·권한·소유자·SELinux 라벨을 확인한다.
    embedded는 넣은 파일의 {경로: SHA-256}이고, 넣은 순서대로 manifest에 들어간다."""

    def __init__(self, fs):
        self.fs = fs
        self.embedded = {}

    def _check_metadata(self, path, kind, mode, context):
        st = self.fs.stat(path)
        require((st["type"], st["mode"], st["uid"], st["gid"], st["context"]) ==
                (kind, mode, 0, 0, context), t("build_rom.image.metadata", path=path))

    def put(self, path, data, mode=0o644, label="system_file", replace=False):
        context = f"u:object_r:{label}:s0".encode() + b"\0"
        self.fs.write(path, data, mode, context, replace)
        self.fs.flush()
        self._check_metadata(path, "regular", mode, context)
        self._check_content(path, data)

    def _check_content(self, path, data):
        require(self.fs.read(path) == data, t("build_rom.image.readback", path=path))
        self.embedded[path] = hashlib.sha256(data).hexdigest()

    def rewrite(self, path, data):
        """있는 파일의 내용만 바꾼다. 소유자·권한·라벨은 그대로다."""
        self.fs.rewrite(path, data)
        self.fs.flush()
        self._check_content(path, data)

    def record(self, path):
        """제자리에서 고친 파일(Ext4Image.patch)도 embedded에 남긴다."""
        self.embedded[path] = hashlib.sha256(self.fs.read(path)).hexdigest()

    def mkdir(self, path):
        context = b"u:object_r:system_file:s0\0"
        self.fs.mkdir(path, 0o755, context)
        self.fs.flush()
        self._check_metadata(path, "directory", 0o755, context)


def add_selinux_policy(w, boot_debug):
    """리더·IR LED 서비스와 부팅 스크립트의 SELinux 규칙과 file_contexts를 더하고 정책 해시를 다시 맞춘다."""
    fs = w.fs
    policy_path = SELINUX + "plat_sepolicy.cil"
    hash_path = SELINUX + "plat_sepolicy_and_mapping.sha256"
    original = fs.read(policy_path)
    mapping = fs.read(SELINUX + f"mapping/{BASE.mapping}.cil")
    require(hashlib.sha256(original + mapping).hexdigest() == fs.read(hash_path).decode().strip(),
            t("build_rom.image.policy_mapping"))
    rules = render("reader/reader.cil.j2", leds=LEDS) + "\n" + render("ir/ir.cil.j2", led=IR_LED)
    boot_rules = (TEMPLATES / "boot/npay-boot.cil").read_bytes()  # root 부팅 스크립트 전용 도메인
    if boot_debug:
        boot_rules += (TEMPLATES / "boot/npay-bootlog.cil").read_bytes()
    boot_rules += (ota_image.TEMPLATES / "npay-ota.cil").read_bytes()
    boot_rules += (TEMPLATES / "light/npay-light.cil").read_bytes()
    boot_rules += (TEMPLATES / "oneui/npay-quiet.cil").read_bytes()  # 실기에서 본 거부 기록 정리
    boot_rules += (TEMPLATES / "display/npay-display.cil").read_bytes()
    labels = ["reader/file_contexts", "ir/file_contexts", "light/file_contexts", "display/file_contexts"]
    policy = original + b"\n" + rules.encode() + b"\n" + boot_rules
    contexts = SELINUX + "plat_file_contexts"
    ours = b"".join((TEMPLATES / name).read_bytes() for name in labels)
    w.rewrite(contexts, fs.read(contexts) + b"\n" + ours)  # 라벨은 그대로 둔다. init과 zygote만 읽게 되어 있는 파일도 있다
    w.rewrite(policy_path, policy)
    w.rewrite(hash_path, (hashlib.sha256(policy + mapping).hexdigest() + "\n").encode())


def add_reader_and_defaults(w, stage, options, build_id):
    """리더 서비스, IR LED 서비스, SDK, 진단기와 부팅 뒤 기본값 스크립트를 넣는다."""
    w.put("/system/bin/npay-reader", (stage / "npay-reader").read_bytes(), 0o755, "npay_reader_exec")
    w.put("/system/etc/init/npay-reader.rc", render("reader/npay-reader.rc.j2", leds=LEDS).encode())
    w.put("/system/bin/npay-ir", (stage / "npay-ir").read_bytes(), 0o755, "npay_ir_exec")
    w.put("/system/etc/init/npay-ir.rc", render("ir/npay-ir.rc.j2", led=IR_LED).encode())
    w.put("/system/etc/npay-hardware-sdk.jar", (stage / "npay-hardware-sdk.jar").read_bytes())
    w.put("/system/framework/npay-diag.jar", (stage / "npay-diag.jar").read_bytes())
    w.put("/system/bin/npay-hw", (TEMPLATES / "tools/npay-hw").read_bytes(), 0o755)
    for path, data in defaults_scripts(build_id, options["adb"]).items():
        w.put(path, data, 0o755)
    w.put("/system/etc/init/npay-defaults.rc", (TEMPLATES / "boot/npay-defaults.rc").read_bytes())


def add_light(w, stage):
    """설정의 LED 조명 메뉴(One UI만): 색을 내는 서비스와 화면. 서비스는 priv-app의 말만 듣는다."""
    w.put("/system/bin/npay-light", (stage / "npay-light").read_bytes(), 0o755, "npay_light_exec")
    w.put("/system/etc/init/npay-light.rc", (TEMPLATES / "light/npay-light.rc").read_bytes())
    w.put("/system/etc/sysconfig/npay-light.xml", (TEMPLATES / "light/npay-light-sysconfig.xml").read_bytes())
    w.mkdir("/system/priv-app/NpayLight")
    w.put("/system/priv-app/NpayLight/NpayLight.apk", (stage / "npay-light.apk").read_bytes())


def add_display(w, stage):
    """설정 > 디스플레이의 화면 색 메뉴: 색을 바꾸는 서비스와 화면."""
    w.put("/system/bin/npay-display", (stage / "npay-display").read_bytes(), 0o755, "npay_display_exec")
    w.put("/system/etc/init/npay-display.rc", (TEMPLATES / "display/npay-display.rc").read_bytes())
    w.put("/system/etc/sysconfig/npay-display.xml", (TEMPLATES / "display/npay-display-sysconfig.xml").read_bytes())
    w.mkdir("/system/priv-app/NpayDisplay")
    w.put("/system/priv-app/NpayDisplay/NpayDisplay.apk", (stage / "npay-display.apk").read_bytes())


def add_tap(w, stage):
    """두 번 두드려 화면 켜기와 터치 민감도. 설정의 스위치는 삼성 것을 쓴다(oneui.HEALTH의 checkInputFeature)."""
    w.put("/system/bin/npay-tap", (stage / "npay-tap").read_bytes(), 0o755)
    w.put("/system/etc/init/npay-tap.rc", (TEMPLATES / "tap/npay-tap.rc").read_bytes())


def add_hwtest(w, hwtest):
    """점검 앱 APK를 파일로 넣는다. manifest의 hw_test 항목을 돌려준다."""
    w.mkdir(str(PurePosixPath(HWTEST_APK).parent))  # 이미지 안 경로다. Path면 Windows에서 \system\etc가 된다
    w.put(HWTEST_APK, hwtest.read_bytes())
    return {"package": HWTEST_PACKAGE, "path": HWTEST_APK, "sha256": digest(hwtest),
            "install": "npay-defaults: pm install -r -g, once per build"}


def add_boot_debug(w):
    """부팅 진단 로그 서비스(--boot-debug). ADB를 여는 속성은 patch_system_props가 넣는다."""
    w.put("/system/bin/npay-bootlog", (TEMPLATES / "boot/npay-bootlog").read_bytes(), 0o755)
    w.put("/system/etc/init/npay-bootlog.rc", (TEMPLATES / "boot/npay-bootlog.rc").read_bytes())


def patch_system_props(w, options, build_id):
    """펌웨어를 확인하고 build.prop(기본 언어, 단말에 맞는 속성)을 고친다."""
    fs = w.fs
    build_prop = fs.read("/system/build.prop")
    require(f"ro.build.PDA={BASE.version}".encode() in build_prop.splitlines(), t("build_rom.image.firmware"))
    # 원본과 같게 root 0600, system_file이다.
    w.put("/system/build.prop", patch_locale(build_prop.decode(), LANGUAGE).encode(), 0o600, replace=True)
    product_prop = fs.read(PRODUCT_PROP).decode()
    # 기본 언어가 여기에도 있으면 함께 바꿔야 듣는다
    changed = patch_locale(product_prop, LANGUAGE) if "\nro.product.locale=" in product_prop else product_prop
    # 같은 펌웨어로 만든 빌드는 지문이 모두 같아, 데이터를 두고 업데이트하면 Android가 바뀐 앱을 알아채지 못하고 예전에 읽어 둔
    # 정보를 쓴다. 삼성이 지문과 함께 보지만 화면이나 앱에는 쓰지 않는 이름에 빌드마다 다른 값을 둔다
    props = {**oneui.PROPS, **oneui.identity(product_prop), **oneui.csc(fs), "ro.carrier.build.fingerprint": build_id,
             **ota_image.PROPS, **(BOOT_DEBUG_PROPS if "boot_debug" in options else {})}
    w.rewrite(PRODUCT_PROP, with_props(changed, props).encode())


def edit_image(image, prebuilt, made, options, build_id):
    """베이스 이미지에 우리 파일을 넣고 고친다. {넣은 파일: SHA-256}을 돌려준다."""
    debug = options.get("boot_debug")
    with Ext4Image(image) as fs:
        w = ImageWriter(fs)
        oneui.adapt(w, permissive=debug == "permissive", ota=True)
        add_selinux_policy(w, bool(debug))
        add_reader_and_defaults(w, prebuilt, options, build_id)
        add_light(w, prebuilt)
        add_display(w, prebuilt)
        add_tap(w, prebuilt)
        w.put(RAM_PLUS_TEXTS, (prebuilt / "npay-ramplus.apk").read_bytes())
        add_hwtest(w, prebuilt / "npay-hwtest.apk")
        if debug:
            add_boot_debug(w)
        ota_image.add(w, made["ota"], (prebuilt / "ota.der").read_bytes(), prebuilt / "npay-ota.jar", prebuilt / "npay-update.apk")
        patch_system_props(w, options, build_id)
        note("check")
        fs.check()
    return w.embedded


def check_filesystem(image):
    """e2fsck -fn으로 확인한다. Windows에는 e2fsck가 없어 자체 검사(Ext4Image.check)로 대신한다."""
    e2fsck = shutil.which("e2fsck")
    if e2fsck:
        subprocess.run([e2fsck, "-fn", image], check=True)
    else:
        # Windows에는 e2fsck가 없다. 위의 자체 검사(비트맵과 빈 개수, 디스크립터 체크섬)와 읽기 대조로 대신한다.
        require(os.name == "nt", t("build_rom.check.no_e2fsck"))
        print(t("build_rom.check.self_check_only"), file=sys.stderr)


def build(args, stage):
    """stage에 system.img, 블록마다의 해시, manifest.json을 만든다."""
    prebuilt, image = args.prebuilt.resolve(), stage / "system.img"
    made = read_prebuilt(prebuilt)
    options = {"rom": BASE.rom, "adb": "off"}
    if args.boot_debug != "off":  # 부팅을 살피는 빌드라 부팅이 끝난 뒤에도 ADB를 닫지 않는다
        options.update(adb="always", boot_debug=args.boot_debug)
    copy_base(args.base, image)
    build_id = compute_build_id(made, options)
    note("image")
    embedded = edit_image(image, prebuilt, made, options, build_id)
    check_filesystem(image)
    note("hash_result")
    with Progress(BASE.size) as progress:
        size, sha, blocks = ota_format.fingerprint(image, progress.add)
    # 무선 업데이트는 배포한 system과 1비트라도 다르면 받지 못한다. 고쳐 쓰는 사람은 알고 만들 수 있게 --modified로 연다
    same = made.get("system_sha256") in (None, sha)
    require(same or args.modified or args.boot_debug != "off", t("build_rom.different"))
    if not same:
        print(t("build_rom.modified"), flush=True)
    (stage / "system.blocks").write_bytes(blocks)
    manifest = {"profile": PROFILE, "variant": BASE.variant, "base_sha256": BASE.sha256, "system_sha256": sha, "system_bytes": size,
                "embedded_sha256": embedded, "options": options, "build_id": build_id, "ota": made["ota"]}
    (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def arg_parser():
    p = argparse.ArgumentParser(description=t("build_rom.help.description"))
    p.add_argument("--base", required=True, type=Path, help=t("build_rom.help.base"))
    p.add_argument("--out", required=True, type=Path, help=t("build_rom.help.out"))
    p.add_argument("--prebuilt", type=Path, default=PREBUILT, help=t("build_rom.help.prebuilt"))
    p.add_argument("--modified", action="store_true", help=t("build_rom.help.modified"))
    p.add_argument("--boot-debug", choices=["off", "log", "permissive"], default="off", help=t("build_rom.help.boot_debug"))
    return p


def work_folder(out):
    """빌드하는 동안 쓰는 임시 폴더. 이름이 정해져 있어야 Windows에서 멈춘 빌드가 남긴 것(이미지 하나, 3~5GB)을 지울 수 있다."""
    return out.with_name(f".{out.name}.tmp")


def main():
    args = arg_parser().parse_args()
    target = args.out.resolve()
    require(not target.exists(), t("build_rom.out_exists"))
    scratch = work_folder(target)
    shutil.rmtree(scratch, ignore_errors=True)
    stage = scratch / "release"
    stage.mkdir(parents=True)
    try:
        build(args, stage)
        stage.rename(target)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(target)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as e:  # Ext4Error is a ValueError
        raise SystemExit(str(e))
