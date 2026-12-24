#!/usr/bin/env python3
"""삼성 순정 펌웨어 zip(SM-X133, One UI 9.0, Android 17)으로 build_rom.py가 쓸 베이스 이미지를 만든다.

펌웨어의 system, product, system_ext를 파일 트리 하나로 합쳐 ext4 이미지로 쓴다(Android GSI와 같은 모양이다).
한국어 입력 자료가 든 prism과 optics, userdata에만 있는 삼성 인터넷을 함께 넣고, 이 단말에서 쓸 수 없는 앱은 뺀다
(oneui_apps.json). 단말에 맞춘 수정은 여기서 하지 않고 build_rom.py가 oneui.py로 한다.

같은 펌웨어면 같은 이미지가 나온다. 결과의 크기와 SHA-256을 build_rom.BASE의 값과 대조하므로 다른 판이나
깨진 파일은 여기서 걸린다. 삼성의 파일이라 펌웨어도 만든 이미지도 저장소에 넣거나 나누어 주지 않는다.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import stat
import struct
import sys
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.i18n import t  # noqa: E402
from app.progress import Progress, sha256_file  # noqa: E402
from build_rom import BASE  # noqa: E402
from erofs import Erofs  # noqa: E402
from ext4_writer import Node, pieces, walk, write_image  # noqa: E402
from ext4img import Ext4Image  # noqa: E402
from f2fs import F2fs  # noqa: E402
from odin import CHUNK, FirmwareError, Store, logical_partitions, lz4_blocks, require, tar_members, unsparse  # noqa: E402
import oneui_policy  # noqa: E402

BUILD = BASE.version
ARCHIVES = {f"AP_{BUILD}_": ("super", "userdata"), "CSC_KOO_X133KOO5CZK3_": ("prism", "optics")}
APPS = json.loads(Path(__file__).with_name("oneui_apps.json").read_text(encoding="utf-8"))
# build_rom.py가 넣는 파일이 들어갈 자리. 무선 업데이트는 단말의 system_a보다 큰 system을 받지 못하므로,
# 여기를 늘리거나 옮기는 파일이 늘어 이미지가 커지면 여유 없이 설치한 단말은 PC로만 업데이트할 수 있다
FREE_BYTES = 20 << 20
SELINUX = "etc/selinux/"
SYSTEM_FILE = {"selinux": b"u:object_r:system_file:s0\0"}
ALLOWED_APPS = "/system/etc/sysconfig/allowed-system-preload-apps.xml"
# 순정에서는 vendor의 build.prop에 있어 함께 오지 않는 값. {옮길 파일: 이름의 정규식}
VENDOR_PROPS = {
    # 4GB 태블릿의 메모리 관리. 단말 vendor에 같은 이름이 있으면 그 값이 이긴다(vendor의 build.prop이 나중에 읽힌다)
    "/system/build.prop": r"ro\.slmk\.|ro\.lmk\.|dalvik\.vm\.heap",
    # 이 이미지에 든 알림음, Wi-Fi 전용 모델 표시, 화면 배율(짧은 변 800픽셀), 삼성 보안 기능의 기본값. product의
    # build.prop은 마지막에 읽혀 단말 vendor의 값보다 앞선다
    "/system/product/etc/build.prop": r"ro\.config\.(ringtone|notification_sound|alarm_alert|media_sound)|ro\.carrier=|"
                                      r"ro\.radio\.noril=|ro\.sf\.lcd_density=|security\.(ASKS|ADP|securehw|securenvm)\b",
}
# 순정에서는 vendor에 있어 함께 오지 않는 파일. {넣을 경로: vendor 안의 경로}
VENDOR_FILES = {
    # 돌비 애트모스의 모드별 값. 없으면 메뉴에서 켜고 모드를 골라도 돌비가 값을 읽지 못한다(oneui.py가 읽는 자리를 여기로 바꾼다)
    "/system/etc/dolby/dax-default.xml": "/etc/dolby/dax-default.xml",
}
# oneui.py가 services.jar를 고치므로 이 파일과 system_server가 그 뒤에 여는 파일의 미리 컴파일된 코드는 맞지 않는다. 남겨 두면
# 쓰지도 않고 다시 만들지도 않아(odrefresh는 파일이 있는지만 본다) 부팅할 때마다 느려진다. 빼 두면 첫 부팅 때 다시 만든다.
# 뒤에 여는 파일은 아래 두 개와 APEX의 jar 전부(이름이 apex@로 시작)다
CODE = "/system/framework/oat/arm64"
STALE_CODE = [f"{CODE}/{jar}.{kind}" for jar, kinds in (
    ("services", ("art", "odex", "vdex")), ("semwifi-service", ("art", "odex", "vdex")), ("ssrm", ("odex", "vdex")))
              for kind in kinds]


# ------------------------------------------------------------------ 펌웨어 읽기

def archive_entries(z):
    """zip 안의 AP·CSC 묶음. {ZipInfo: 꺼낼 이미지 이름들}. 다른 모델이나 판이면 멈춘다."""
    found = {}
    for prefix, images in ARCHIVES.items():
        names = [i for i in z.infolist() if i.filename.startswith(prefix) and i.filename.endswith(".tar.md5")]
        require_firmware(len(names) == 1)
        found[names[0]] = images
    return found


def require_firmware(ok):
    if not ok:
        raise FirmwareError(t("import_firmware.unsupported", build=BUILD))


def read_images(z, folder, stores):
    """필요한 이미지를 folder에 풀어 stores에 {이름: Store}로 넣는다. 도중에 멈춰도 부른 쪽이 연 파일을 닫을 수 있다."""
    entries = archive_entries(z)
    with Progress(sum(info.file_size for info in entries)) as progress:
        for info, images in entries.items():
            wanted = {f"{name}.img.lz4": name for name in images}
            with z.open(info) as f:
                for member_name, member in tar_members(f, progress):
                    if name := wanted.pop(member_name, None):
                        stores[name] = Store(folder / f"{name}.data")
                        unsparse(lz4_blocks(member), stores[name])
            require(not wanted, ", ".join(wanted))


# ------------------------------------------------------------------ 파일 트리

def erofs_tree(fs, inode=None):
    """EROFS 이미지의 트리."""
    inode = inode or fs.inode(fs.root)
    node = Node(inode.mode, inode.uid, inode.gid, fs.xattrs(inode))
    if inode.is_dir:
        for name, nid in fs.listdir(inode):
            node.children[name] = erofs_tree(fs, fs.inode(nid))
    elif inode.is_link:
        node.data, node.size = fs.read_inode(inode), inode.size
    else:
        require(stat.S_ISREG(inode.mode), "EROFS")
        node.data, node.size = (lambda: fs.stream(inode)), inode.size
    return node


def ext4_tree(fs, path="/"):
    """ext4 이미지(prism, optics)의 트리. 내용은 쓸 때 읽는다."""
    st = fs.stat(path)
    require(st["context"], path)
    if st["type"] == "directory":
        node = Node(stat.S_IFDIR | st["mode"], st["uid"], st["gid"], {"selinux": st["context"]})
        for name in fs.listdir(path):
            if name != "lost+found":
                node.children[name.encode()] = ext4_tree(fs, path.rstrip("/") + "/" + name)
        return node
    require(st["type"] == "regular", path)
    return Node(stat.S_IFREG | st["mode"], st["uid"], st["gid"], {"selinux": st["context"]},
                lambda: [fs.read(path)], st["size"])


def split(path):
    parent, _, name = path.rpartition("/")
    return parent or "/", name.encode()


def find(root, path):
    node = root
    for part in path.strip("/").encode().split(b"/"):
        node = node.children.get(part)
        require(node is not None, path)
    return node


def attach(root, path, node):
    """path에 넣는다. 이미 있으면(마운트 지점으로 비워 둔 폴더나 링크) 바꾼다."""
    parent, name = split(path)
    (root if parent == "/" else find(root, parent)).children[name] = node


def remove(root, path):
    """목록이 펌웨어와 맞는지 알 수 있게 없는 경로면 멈춘다."""
    parent, name = split(path)
    require((root if parent == "/" else find(root, parent)).children.pop(name, None), path)


def new_folder():
    return Node(stat.S_IFDIR | 0o755, 0, 0, SYSTEM_FILE)


def new_file(data, size=None):
    return Node(stat.S_IFREG | 0o644, 0, 0, SYSTEM_FILE, data, size)


def content(node):
    return b"".join(pieces(node))


def set_content(node, data):
    node.data, node.size = data, len(data)


def merge_partitions(partitions):
    """system 트리에 product와 system_ext를 넣는다. GSI처럼 /product는 /system/product로 가는 링크다."""
    root = erofs_tree(Erofs(partitions["system"]))
    for name in ("product", "system_ext"):
        attach(root, f"/system/{name}", erofs_tree(Erofs(partitions[name])))
        attach(root, f"/{name}", Node(stat.S_IFLNK | 0o777, 0, 0, SYSTEM_FILE, f"/system/{name}".encode()))
    return root


# ------------------------------------------------------------------ 넣고 빼기

def dropped():
    return [path for group in APPS["drop"] for path in group["paths"]] + STALE_CODE


def open_preloads(fs):
    """userdata에 든 앱 묶음들. 순정은 첫 부팅 때 여기서 /data/app으로 푼다."""
    return [zipfile.ZipFile(fs.open(f"/pdp_bkup/{name}.zip")) for name in ("pdp_ramload", "apps_apks")]


def add_preloads(root, archives):
    """userdata의 앱을 시스템 앱으로 넣는다. 도구가 userdata를 지우고 새로 만들기 때문이다."""
    allowed = find(root, ALLOWED_APPS)
    xml = content(allowed).decode()
    for app in APPS["userdata_apps"]:
        apk = f"{app['name']}/{app['name']}.apk"
        found = [a for a in archives if apk in a.namelist()]
        require(len(found) == 1, apk)
        attach(root, f"/system/app/{app['name']}", app_folder(found[0], apk))
        if f'package="{app["package"]}"' not in xml:  # 목록에 없는 시스템 앱은 PackageManager가 무시한다
            head, end, tail = xml.rpartition("</")
            xml = f'{head}\t<allowed-system-preload package="{app["package"]}"/>\n{end}{tail}'
    set_content(allowed, xml.encode())


def app_folder(z, apk):
    """APK 하나가 든 폴더. 라이브러리는 APK 안에 압축 없이 있어 따로 풀지 않는다."""
    info = z.getinfo(apk)

    def data():
        with z.open(info) as f:
            while chunk := f.read(CHUNK):
                yield chunk

    node = new_folder()
    node.children[apk.split("/")[1].encode()] = new_file(data, info.file_size)
    return node


def add_policy(root, vendor):
    """삼성 vendor에만 있는 시스템 쪽 SELinux 규칙을 system_ext 정책에 더한다(oneui_policy.py)."""
    system = {name: f"/system/{path}{SELINUX}" for name, path in (("plat", ""), ("system_ext", "system_ext/"),
                                                                 ("product", "product/"))}

    def text(name, file):
        return content(find(root, system[name] + file)).decode("latin-1")

    samsung = oneui_policy.Vendor(*(vendor.read(path).decode("latin-1") for path in (
        f"/{SELINUX}vendor_sepolicy.cil", f"/{SELINUX}vendor_file_contexts", f"/{SELINUX}plat_sepolicy_vers.txt",
        "/etc/passwd")))
    added = oneui_policy.additions(
        oneui_policy.Platform([text(name, f"{name}_sepolicy.cil") for name in system],
                              [text(name, f"{name}_file_contexts") for name in system],
                              [text(name, f"mapping/{samsung.version.strip()}.cil") for name in system]),
        samsung, text("system_ext", "system_ext_seapp_contexts"))
    for kind, extra in (("sepolicy.cil", added.policy), ("file_contexts", added.file_contexts),
                        ("seapp_contexts", added.seapp_contexts)):
        node = find(root, f"{system['system_ext']}system_ext_{kind}")
        set_content(node, content(node).rstrip(b"\n") + b"\n" + extra.encode("latin-1"))


# ------------------------------------------------------------------ 만들기

def add_vendor_props(root, vendor):
    """순정 vendor의 build.prop에 있던 값 가운데 One UI가 읽는 것을 옮긴다."""
    lines = vendor.read("/build.prop").decode("latin-1").split("\n")
    for path, wanted in VENDOR_PROPS.items():
        found = dict(line.split("=", 1) for line in lines if "=" in line and re.match(wanted, line))
        require(found, path)
        node = find(root, path)
        text = content(node).decode("latin-1").rstrip("\n")
        set_content(node, "\n".join([text, "# from this firmware's vendor/build.prop", *(
            f"{name}={value}" for name, value in found.items())]).encode("latin-1") + b"\n")


def add_vendor_files(root, vendor):
    for path, source in VENDOR_FILES.items():
        folder, _ = split(path)
        attach(root, folder, new_folder())
        attach(root, path, new_file(vendor.read(source)))


def build_tree(stores, work, opened):
    """펌웨어에서 읽은 이미지로 넣을 트리를 만든다. 내용은 쓸 때 읽으므로 연 이미지를 opened에 남긴다."""
    partitions = logical_partitions(stores["super"])
    root = merge_partitions(partitions)
    for name in ("prism", "optics"):  # 순정에서는 따로 마운트하는 파티션이다
        stores[name].write_raw(work / f"{name}.img")
        opened.append(Ext4Image(work / f"{name}.img"))
        attach(root, f"/{name}", ext4_tree(opened[-1]))
    for path in dropped():
        remove(root, path)
    code = find(root, CODE).children
    for name in [n for n in code if n.startswith(b"apex@")]:
        del code[name]
    vendor = Erofs(partitions["vendor"])
    add_policy(root, vendor)
    add_vendor_props(root, vendor)
    add_vendor_files(root, vendor)
    add_preloads(root, open_preloads(F2fs(stores["userdata"])))
    return root


def note(name, **values):
    print(t(f"import_firmware.stage.{name}", **values), flush=True)


def import_firmware(path, out):
    """펌웨어 zip으로 베이스 이미지 out을 만들고 알려진 값과 대조한다."""
    # 이름을 정해 두면, Windows에서 취소해 지우지 못하고 끝난 폴더를 다음에 만들 때 지울 수 있다
    work, stores, opened = out.with_name(out.name + ".tmp"), {}, []
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    try:
        try:
            note("read")
            with zipfile.ZipFile(path) as z:
                read_images(z, work, stores)
            note("tree")
            root = build_tree(stores, work, opened)
            note("write")
            image = work / "system.img"
            with Progress(sum(node.size for node in walk(root) if stat.S_ISREG(node.mode))) as progress:
                size = write_image(root, image, FREE_BYTES, progress=progress)
        finally:  # Windows는 열어 둔 파일이 있으면 폴더를 지우지 못한다
            for f in [*opened, *stores.values()]:
                f.close()
        note("hash")
        digest = sha256_file(image)
        if (size, digest) != (BASE.size, BASE.sha256):
            raise FirmwareError(t("import_firmware.unexpected", size=size, sha256=digest))
        image.replace(out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def arg_parser():
    p = argparse.ArgumentParser(description=t("import_firmware.help.description"))
    p.add_argument("firmware", type=Path, help=t("import_firmware.help.firmware"))
    p.add_argument("--out", required=True, type=Path, help=t("import_firmware.help.out"))
    return p


def main():
    args = arg_parser().parse_args()
    out = args.out.resolve()
    if out.exists():
        raise FirmwareError(t("import_firmware.out_exists", path=out))
    out.parent.mkdir(parents=True, exist_ok=True)
    import_firmware(args.firmware, out)
    print(out)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, zlib.error, struct.error) as e:
        raise SystemExit(str(e))
