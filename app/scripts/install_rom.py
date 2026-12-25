#!/usr/bin/env python3
"""Install or restore slot A on the documented Npay board with Android platform-tools."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.i18n import t  # noqa: E402
from app.progress import Progress, sha256_files  # noqa: E402
from brom_unlock import gpt_partitions, region  # noqa: E402
from build_rom import BASE, PROFILE, checked_ext4_size, require  # noqa: E402

PRODUCT = "s1551_public_combo"
SUPER = 9663676416
BACKUPS = {"emmc_user_full.bin": 31272730624, "emmc_boot1.bin": 4194304,
           "emmc_boot2.bin": 4194304, "seccfg-before.bin": None,
           "stock-system_a.img": None, "stock-vbmeta_a.bin": None,
           "lpdump-a.txt": None, "device.json": None}
# 5단계(ROM 설치)의 install·update·restore는 언락 전 USER 원본을 쓰지 않는다. 원본은 2단계(SHA256SUMS를 쓸 때)와
# 5단계(zip을 다시 읽어 대조할 때)에 해시로 확인했으므로 여기서는 크기만 본다. 나머지는 쓰기·복구에 쓰여 해시로 대조한다.
SIZE_ONLY = {"emmc_user_full.bin"}
# 해시 대조를 통과한 파일의 기록(세션 폴더, 점으로 시작해 백업 zip에는 들어가지 않는다). 크기·수정 시각·inode와
# 기대 해시가 그대로면 다시 읽지 않는다. 내용이 바뀌면서 이 셋이 그대로인 경우(디스크 오류 등)는 잡지 못한다.
VERIFIED = ".verified-sha256.json"
# 마지막으로 이 기기에 쓴 빌드의 기록(세션 폴더). bootloader에서는 무엇이 깔려 있는지 읽을 수 없어서, install·update가 끝날 때
# 남기고 다음 update에서 비교한다. 서명 키가 다른 ROM에 데이터를 남긴 채 바꾸면 부팅하지 못한다. restore는 기록을 지운다.
INSTALLED = "installed.json"
# 무선 업데이트(templates/ota)는 새 시스템을 /data에 준비해 두고 다음에 켤 때 그것으로 켠다. 준비된 것이 없으면 fastbootd가 이렇게 답한다.
NO_STAGED = ("No GSI is installed", "Could not find GSI install", "Unrecognized command")
# 무선 업데이트가 있는 빌드의 system_a에 더 줄 자리(MiB). 앞의 것부터 해 본다.
ROOM = (2048, 1536, 1286, 1024, 512, 256, 128)
# 공개한 One UI 9 이미지 가운데 가장 작은 것의 크기(202612241208). system_a가 이보다 작으면 One UI 9가 깔린 단말이 아니다(순정은 1.6GB)
SMALLEST = 4725043200


def stamp(path):
    st = path.stat()
    return [st.st_size, st.st_mtime_ns, st.st_ino]


def checked(argv, code, out):
    # platform-tools 37 probes `fetch super` before flashing vbmeta. This bootloader answers
    # 'unknown command', fastboot prints the line below, then sends and writes vbmeta_a normally.
    rest = re.sub(r"(?m)^Failed to fetch first \d+ bytes of super partition\r?\n?", "", out)
    if code or re.search(r"(?im)^\s*(?:FAILED|fastboot: error:|Formatting is not supported)", rest):
        raise ValueError(out.strip() or t("install_rom.command_failed", command=argv[0], code=code))
    return out


def run(argv, timeout):
    r = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout, check=False)
    return checked(argv, r.returncode, r.stdout)


# fastboot's sparse flash prints one line per chunk, e.g. "Sending sparse 'system_a' 3/13 (131068 KB)".
FLASH_STEP = re.compile(r"(?:Sending|Writing)(?: sparse)? '[^']+' (\d+)/(\d+)")


def run_streaming(argv, timeout):
    """run()과 같지만 출력을 그때그때 보여 주고, sparse 조각 번호를 설치 도우미의 단계 진행으로 알린다."""
    proc = subprocess.Popen(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1)
    expired = threading.Event()

    def stop():
        expired.set()
        proc.kill()
    timer = threading.Timer(timeout, stop)
    timer.start()
    lines, progress = [], None
    try:
        for line in proc.stdout:
            print(line, end="", flush=True)
            lines.append(line)
            step = FLASH_STEP.search(line)
            if step:
                done, total = int(step[1]), int(step[2])
                progress = progress or Progress(total, "steps", every=0)
                progress.set(max(done, progress.done))
        code = proc.wait()
    finally:
        timer.cancel()
        if progress:
            progress.end()
    if expired.is_set():
        raise subprocess.TimeoutExpired(argv, timeout, "".join(lines))
    return checked(argv, code, "".join(lines))


def group_members(layout):
    parts, rest = layout.split("Partition table:", 1)[1].split("Super partition layout:", 1)
    groups = rest.split("Group table:", 1)[1]
    limits = re.findall(r"Name:\s+main_a\s+Maximum size:\s+(\d+) bytes", groups)
    require(len(limits) == 1, t("install_rom.layout.main_a"))
    members = re.findall(r"Name:\s+(\w+)\s+Group:\s+main_a\s", parts)
    require("system_a" in members and len(set(members)) == len(members), t("install_rom.layout.members"))
    return members, int(limits[0])


def stock_system_size(layout):
    table = layout.split("Partition table:", 1)[1].split("Super partition layout:", 1)[0]
    blocks = [b for b in re.split(r"(?m)^-+[ \t]*$", table)
              if re.search(r"(?m)^[ \t]*Name:[ \t]+system_a[ \t]*$", b)]
    require(len(blocks) == 1 and "Extents:" in blocks[0], t("install_rom.layout.no_extents"))
    sectors = 0
    for row in blocks[0].split("Extents:", 1)[1].strip().splitlines():
        extent = re.fullmatch(r"(\d+) \.\. (\d+) (?:linear \S+ \d+|zero)", row.strip())
        require(extent and int(extent[1]) == sectors and int(extent[2]) >= sectors,
                t("install_rom.layout.bad_extent"))
        sectors = int(extent[2]) + 1
    size = sectors * 512
    require(0 < size <= SUPER, t("install_rom.layout.bad_size"))
    return size


def verify_backups(folder, serial):
    entries = {}
    for line in (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        m = re.fullmatch(r"([0-9a-fA-F]{64}) [ *]([^/]+)", line)
        require(m and m[2] not in entries, t("install_rom.backup.bad_sums"))
        entries[m[2]] = m[1].lower()
    for name, size in BACKUPS.items():
        f = folder / name
        require(f.is_file() and f.stat().st_size > 0, t("install_rom.backup.missing", name=name))
        require(not size or f.stat().st_size == size, t("install_rom.backup.size", name=name))
    require(all(entries.get(name) for name in BACKUPS), t("install_rom.backup.bad_sums"))
    record = folder / VERIFIED
    try:
        known = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    fresh = {name: v for name, v in known.items() if name in BACKUPS and name not in SIZE_ONLY and
             isinstance(v, dict) and v.get("stamp") == stamp(folder / name) and v.get("sha256") == entries[name]}
    todo = [name for name in BACKUPS if name not in SIZE_ONLY and name not in fresh]
    if fresh:
        print(t("install_rom.backup.remembered", files=", ".join(sorted(fresh))), flush=True)
    if todo:
        files = [folder / name for name in todo]
        print(t("install_rom.backup.hashing", size=f"{sum(f.stat().st_size for f in files) / (1 << 30):.2f}"), flush=True)
        sums = sha256_files(files)
        for name in todo:
            require(entries[name] == sums[folder / name], t("install_rom.backup.digest", name=name))
            fresh[name] = {"stamp": stamp(folder / name), "sha256": entries[name]}
        try:
            record.write_text(json.dumps(fresh, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        except OSError:  # 읽기 전용 폴더면 기억하지 않을 뿐이다
            pass
    print(t("install_rom.backup.size_only", files=", ".join(sorted(SIZE_ONLY))), flush=True)
    identity = json.loads((folder / "device.json").read_text(encoding="utf-8"))
    require(identity["serial"] == serial and identity["product"], t("install_rom.backup.device"))
    vbmeta = folder / "stock-vbmeta_a.bin"
    with vbmeta.open("rb") as f:
        hdr = f.read(256)
    # 다른 ROM(LineageOS 등)을 설치한 뒤의 백업이면 fastboot가 켠 검증 끄기 비트(1, 2)가 남아 있다. 설치할 때 어차피 같은 비트를 켜고
    # 쓰므로 막지 않는다. 순정이 아니라는 안내는 흐름(core.py)이 한다.
    require(len(hdr) == 256 and hdr[:4] == b"AVB0" and int.from_bytes(hdr[120:124], "big") <= 3 and
            256 + int.from_bytes(hdr[12:20], "big") + int.from_bytes(hdr[20:28], "big")
            <= vbmeta.stat().st_size, t("install_rom.backup.vbmeta"))
    layout = (folder / "lpdump-a.txt").read_text(encoding="utf-8")
    require((folder / "stock-system_a.img").stat().st_size == stock_system_size(layout),
            t("install_rom.backup.stock_size"))
    return identity, group_members(layout)


def read_manifest(folder):
    m = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    require(m["profile"] == PROFILE and m["base_sha256"] == BASE.sha256, t("install_rom.release.profile"))
    return m


def last_install(folder):
    """마지막으로 쓴 빌드의 기록. 없거나 읽을 수 없으면 빈 dict."""
    if folder is None:
        return {}
    try:
        return json.loads((folder / INSTALLED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def check_update(folder, rom):
    """데이터를 두고 업데이트하기 전에 기록된 ROM과 이 빌드의 ROM을 비교한다. 다르면 멈추고, 기록이 없으면 경고만 한다."""
    installed = last_install(folder).get("rom")
    if installed is None:
        print(t("install_rom.update.rom_unknown"), flush=True)
        return
    require(installed == rom, t("install_rom.update.rom_changed", installed=installed))


def record_install(folder, action, manifest):
    """쓰기가 끝난 뒤 설치 기록을 남긴다(restore면 지운다). 시리얼·해시 같은 기기 정보는 넣지 않는다."""
    record = folder / INSTALLED
    if action == "restore":
        record.unlink(missing_ok=True)
        return
    record.write_text(json.dumps({"rom": BASE.rom, "build_id": manifest.get("build_id"),
                                  **({"ota": True} if manifest.get("ota") else {})}, indent=2) + "\n", encoding="utf-8")


def release_image(folder):
    m = read_manifest(folder)
    image = folder / "system.img"
    require(image.stat().st_size == checked_ext4_size(image) == m["system_bytes"] and
            sha256_files([image])[image] == m["system_sha256"], t("install_rom.release.image"))
    return image


class Device:
    def __init__(self, serial):
        require(serial and not serial.startswith("-") and not any(c.isspace() for c in serial),
                t("install_rom.device.serial"))
        self.serial = serial

    def present(self):
        rows = [r.split() for r in run(["fastboot", "devices"], 5).splitlines() if r.strip()]
        return rows == [[self.serial, "fastboot"]]

    def fb(self, *args, timeout=15, stream=False):
        require(self.present(), t("install_rom.device.not_alone"))
        return (run_streaming if stream else run)(["fastboot", "-s", self.serial, *args], timeout)

    def var(self, key):
        out = self.fb("getvar", key)
        values = re.findall(r"(?m)^(?:\(bootloader\)\s*)?" + re.escape(key) + r":\s*([^\r\n]+)$", out)
        require(len(values) == 1, t("install_rom.device.getvar", var=key))
        return values[0].strip()

    def expect(self, key, value):
        require(self.var(key) == value, t("install_rom.device.unexpected", var=key, value=value))

    def size(self, name):
        raw = self.var("partition-size:" + name)
        require(re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]+", raw), t("install_rom.device.partition_size", name=name))
        return int(raw, 16)

    def bootloader(self, product):
        self.expect("is-userspace", "no")
        self.expect("current-slot", "a")
        self.expect("unlocked", "yes")
        self.expect("secure", "no")
        require(product == PRODUCT, t("install_rom.device.product"))
        self.expect("product", product)

    def switch(self, mode):
        print(t("install_rom.device.switching", mode="fastbootd" if mode == "fastboot" else "bootloader"), flush=True)
        try:
            self.fb("reboot", mode, timeout=60)
        except subprocess.TimeoutExpired:
            pass  # 명령은 갔고, fastboot가 단말이 다시 나타나기를 기다리던 것이다
        target = "yes" if mode == "fastboot" else "no"
        start, told = time.monotonic(), False
        while time.monotonic() < start + REPLUG_WAIT:
            if not told and time.monotonic() > start + 20:
                told = True
                print(t("install_rom.device.replug"), flush=True)
            if self.present():
                try:
                    if self.var("is-userspace") == target:
                        self.expect("current-slot", "a")
                        return
                except (ValueError, subprocess.TimeoutExpired):
                    pass
            time.sleep(0.5)
        raise ValueError(t("install_rom.device.switch_timeout"))

    def logical(self):
        self.expect("is-userspace", "yes")
        self.expect("current-slot", "a")
        self.expect("snapshot-update-status", "none")
        self.expect("is-logical:system_a", "yes")
        self.expect("partition-type:system_a", "raw")
        require(self.size("super") == SUPER, t("install_rom.device.super_size"))


# 다시 시작한 단말이 USB에 나타나기를 기다리는 시간(초). USB를 뽑았다 꽂아야 보이는 컴퓨터가 있어 사람이 움직일 만큼 기다린다
REPLUG_WAIT = 600


def drop_staged(device, ota):
    """무선 업데이트가 준비해 둔 시스템을 버린다. 남아 있으면 이번에 쓴 것 대신 그것이 켜지고, 잘 켜지면 system_a까지 덮어쓴다."""
    try:
        device.fb("gsi", "wipe", timeout=60)
    except (ValueError, subprocess.TimeoutExpired) as e:
        # 이 단말에 무선 업데이트가 있는 빌드를 쓴 적이 없으면 준비된 것도 없다. 그때는 낯선 답에도 이어 간다.
        require(not ota or any(text in str(e) for text in NO_STAGED), t("install_rom.flash.staged", detail=e))


def leave_room(device, size):
    """무선으로 받을 다음 시스템이 더 커도 들어가게 system_a를 늘린다. fastboot가 쓸 때 이미지 크기로 맞추므로 쓴 뒤에 한다."""
    for mib in ROOM:
        try:
            device.fb("resize-logical-partition", "system_a", str(size + (mib << 20)), timeout=90)
        except ValueError:
            continue
        print(t("install_rom.flash.room", mib=mib), flush=True)
        return
    print(t("install_rom.flash.no_room"), flush=True)


def metadata_format(folder):
    """단말의 metadata가 쓰는 파일 시스템. 순정 fstab에 적힌 것이 아니면 마운트하지 못하므로 언락 전 원본에서 본다."""
    user = folder / "emmc_user_full.bin"
    head = region(user, gpt_partitions(user)[0]["metadata"][0], 2048)
    return "ext4" if head[1080:1082] == b"\x53\xef" else "f2fs"


def flash_update(device, action, image, confirm, ota):
    """One UI 9가 깔린 단말의 system_a만 새 빌드로 바꾼다. 백업은 쓰지 않는다. vbmeta_a는 설치할 때 검증을 끄고 써 두었으므로 그대로 둔다."""
    require(action in ("preflight", "update"), t("install_rom.need_backups"))
    device.bootloader(PRODUCT)
    if action == "preflight":
        print(t("install_rom.flash.preflight_ok"))
        return
    require(confirm == "KEEP-USERDATA:" + device.serial, t("install_rom.flash.confirm", expected="KEEP-USERDATA:" + device.serial))
    device.switch("fastboot")
    device.logical()
    size, now = image.stat().st_size, device.size("system_a")
    if now < SMALLEST:
        device.fb("reboot", timeout=60)  # 아직 아무것도 쓰지 않았으므로 쓰던 시스템으로 돌려보낸다
        raise ValueError(t("install_rom.update.not_oneui"))
    drop_staged(device, ota)
    if size > now:
        print(t("install_rom.flash.resizing"), flush=True)
        try:  # 백업의 분할 표가 없으니 자리가 있는지는 fastbootd가 판단한다. 모자라면 쓰기 전에 거절한다
            device.fb("resize-logical-partition", "system_a", str(size), timeout=90)
        except ValueError as e:
            raise ValueError(f"{t('install_rom.flash.no_space')}\n{e}") from e
        require(device.size("system_a") >= size, t("install_rom.flash.resize_check"))
    print(t("install_rom.flash.system"), flush=True)
    device.fb("-S", "128M", "flash", "system_a", str(image), timeout=900, stream=True)
    if ota:
        leave_room(device, size)
    device.fb("reboot", timeout=60)
    print(t("install_rom.flash.rebooted"))


def flash(device, action, image, folder, identity, group, confirm, ota=False):
    """ota는 쓸 이미지에 무선 업데이트가 들어 있는지다. folder가 None이면 백업 없이 하는 업데이트다(flash_update)."""
    if folder is None:
        flash_update(device, action, image, confirm, ota)
        return
    metadata = metadata_format(folder)
    device.bootloader(identity["product"])
    vbmeta = folder / "stock-vbmeta_a.bin"
    require(vbmeta.stat().st_size <= device.size("vbmeta_a"), t("install_rom.flash.vbmeta_size"))
    if action == "preflight":
        print(t("install_rom.flash.preflight_ok"))
        return
    restoring = action == "restore"
    # update replaces system_a with another build of the same base and keeps userdata and its keys in metadata.
    expected = {"install": "ERASE-USERDATA:", "restore": "RESTORE-A:",
                "update": "KEEP-USERDATA:"}[action] + device.serial
    require(confirm == expected, t("install_rom.flash.confirm", expected=expected))
    device.switch("fastboot")
    device.logical()
    members, limit = group
    sizes = {name: device.size(name) for name in members}
    size = image.stat().st_size
    require(sizes["system_a"] >= (folder / "stock-system_a.img").stat().st_size,
            t("install_rom.flash.system_small"))
    used = sum(sizes.values())
    growth = max(0, size - sizes["system_a"])
    require(used + growth <= SUPER and (limit == 0 or used + growth <= limit),
            t("install_rom.flash.no_space"))
    drop_staged(device, ota or last_install(folder).get("ota"))
    if growth:
        print(t("install_rom.flash.resizing"), flush=True)
        device.fb("resize-logical-partition", "system_a", str(size), timeout=90)
        require(device.size("system_a") >= size, t("install_rom.flash.resize_check"))
    print(t("install_rom.flash.system"), flush=True)
    device.fb("-S", "128M", "flash", "system_a", str(image), timeout=900, stream=True)
    if ota:
        leave_room(device, size)
    if action != "update":
        # metadata에는 지난 시스템이 userdata를 암호화한 키가 있다. 남겨 두면 새 시스템이 막 포맷한 userdata를 그 키로 열려다
        # 실패해, 데이터를 지우라는 복구 화면에서 멈춘다. fastboot -w도 둘을 함께 지운다.
        print(t("install_rom.flash.format"), flush=True)
        device.fb("format:f2fs", "userdata", timeout=300)
        device.fb("format:" + metadata, "metadata", timeout=90)
    device.switch("bootloader")
    device.bootloader(identity["product"])
    flags = [] if restoring else ["--disable-verity", "--disable-verification"]
    print(t("install_rom.flash.vbmeta"), flush=True)
    device.fb(*flags, "flash", "vbmeta_a", str(vbmeta), timeout=90)
    device.fb("reboot", timeout=60)
    print(t("install_rom.flash.rebooted"))


def main():
    p = argparse.ArgumentParser(description=t("install_rom.help.description"))
    p.add_argument("action", choices=["plan", "probe", "preflight", "install", "update", "restore"])
    p.add_argument("--serial")
    p.add_argument("--release", type=Path, help=t("install_rom.help.release"))
    p.add_argument("--backups", type=Path)
    p.add_argument("--confirm", help=t("install_rom.help.confirm"))
    a = p.parse_args()
    if a.action == "plan":
        print(t("install_rom.plan"))
        return
    require(a.serial, t("install_rom.need_serial"))
    if a.action == "probe":
        device = Device(a.serial)
        for k in ("product", "current-slot", "is-userspace", "unlocked", "secure"):
            print(f"{k}={device.var(k)}")
        return
    require(a.backups or a.action in ("preflight", "update"), t("install_rom.need_backups"))
    device = Device(a.serial)
    device.bootloader(PRODUCT)
    identity, group = verify_backups(a.backups, a.serial) if a.backups else (None, None)
    release = a.release or Path("out/npay")
    manifest = None if a.action == "restore" else read_manifest(release)
    image = a.backups / "stock-system_a.img" if a.action == "restore" else release_image(release)
    if a.action == "update" and a.backups:
        check_update(a.backups, BASE.rom)
    flash(device, a.action, image, a.backups, identity, group, a.confirm, bool(manifest and manifest.get("ota")))
    if a.action != "preflight" and a.backups:
        record_install(a.backups, a.action, manifest)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError) as e:
        raise SystemExit(str(e))
