"""templates/ota의 단말 쪽(npay-ota.jar, npay-ota, npay-ota-guard) 호스트 테스트.

파티션 대신 파일을 쓰고, 단말의 도구는 같은 순서로 파일을 쓰는 작은 스크립트로 바꾼다. 순정 첫 단계 init과 gsid가 켜질 때
하는 일은 AOSP 소스(libgsi.cpp, gsi_service.cpp)를 따라 흉내 낸다. 꾸러미는 진짜 tests/ota_server.py로 만든다. 설치 도중 아무
때나 모두 죽여(kill -9) 전원이 끊긴 것처럼 하고, 늘 온전한 system으로 켜지는지 본다. JDK가 없거나 Windows면 건너뛴다.
NPAY_OTA_CUTS로 전원을 끊는 횟수를 늘릴 수 있다.
"""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT / "tests"), str(ROOT)]
import ota_format  # noqa: E402
import ota_keys  # noqa: E402
import ota_server  # noqa: E402

OTA = ROOT / "templates" / "ota"
MIB = 1 << 20
SIZE, NEW_SIZE, PARTITION = 12 * MIB, 13 * MIB, 15 * MIB  # 지금 system, 그보다 커진 새 system, 여유가 있는 system_a
BOX = "data/user_de/0/kr.npay.connect.update/files/outbox"
CUTS = int(os.environ.get("NPAY_OTA_CUTS", "2"))

TOOLS = {
    "blockdev": '[ "$1" = --getsize64 ] && wc -c < "$2"; exit 0',
    "dmctl": """case "$1" in
        table) echo "Targets in the device-mapper table for $2:"; [ "$2" = system_gsi ] && { cat "$NPAY_OTA_ROOT/gsi_table" 2>/dev/null; exit; }; echo "0-10240: linear, 179:40 2048"; echo "10240-30720: linear, 179:40 90000" ;;
        create) echo "$*" > "$NPAY_OTA_ROOT/dmctl.log" ;;
        getpath) echo "$NPAY_OTA_ROOT/dev/block/mapper/system_a" ;;
        esac""",
    "getprop": 'cat "$NPAY_OTA_ROOT/props/$1" 2>/dev/null; echo',
    "log": '{ [ $# -gt 2 ] && echo "$*" || sed "s/^/$* /"; } >> "$NPAY_OTA_ROOT/log"',
    "logcat": 'echo "logcat $*"; cat "$NPAY_OTA_ROOT/log"',
    "setprop": 'mkdir -p "$NPAY_OTA_ROOT/props"; printf %s "$2" > "$NPAY_OTA_ROOT/props/$1"',
    "pidof": "echo 1234",
    "reboot": 'echo reboot >> "$NPAY_OTA_ROOT/reboots"',
    "svc": 'echo "svc $*" >> "$NPAY_OTA_ROOT/reboots"',
    "sync": "exit 0",
    "timeout": 'shift; exec "$@"',
}
GSI_TOOL = '''
import hashlib, os, struct, sys, time
root = os.environ["NPAY_OTA_ROOT"]; dsu = root + "/metadata/gsi/dsu"; image = root + "/data/gsi/dsu/dsu/system_gsi.img"
def put(name, text):
    with open(f"{dsu}/{name}", "w") as f: f.write(text)
def remove():
    for path in [image, *(f"{dsu}/{n}" for n in ("dsu/lp_metadata", "install_status", "one_shot_boot", "dsu/install_dir", "dsu/complete"))]:
        if os.path.exists(path): os.unlink(path)
def table(size):
    """gsid가 쓰는 표. /data의 파일은 여러 구간으로 나뉘어 있고, 이미지 파일에서의 자리는 DATA_STARTS가 정한 순서 그대로다."""
    sectors = size // 512; cut = min(sectors, 3000)
    runs = [(n, start) for n, start in ((cut, 5000000), (sectors - cut, 700000)) if n]
    body = struct.pack("<36s4I", b"system_gsi", 1, 0, len(runs), 0) + b"".join(struct.pack("<QIQI", n, 0, start, 0) for n, start in runs)
    body += struct.pack("<36sIQ", b"default", 0, 0) + struct.pack("<QIIQ36sI", 2048, 4096, 0, 1 << 34, b"userdata", 0)
    ends = [0, 52, 52 + 24 * len(runs), 100 + 24 * len(runs)]
    tail = struct.pack("<12I", *(x for at, n, w in zip(ends, (1, len(runs), 1, 1), (52, 24, 48, 64)) for x in (at, n, w)))
    head = lambda total: struct.pack("<IHHI32sI32s", 0x414c5030, 10, 0, 128, total, len(body), hashlib.sha256(body).digest()) + tail
    geometry = struct.pack("<II32sIII", 0x616c4467, 52, bytes(32), 262144, 1, 4096)
    return geometry.ljust(4096, bytes(1)) + head(hashlib.sha256(head(bytes(32))).digest()) + body
running = os.path.exists(dsu + "/booted")
if sys.argv[1] == "wipe":
    if running: put("install_status", ""); time.sleep(.01); put("install_status", "wipe")
    else: remove()
elif sys.argv[1] == "create-partition":
    if running: sys.exit("Could not install DSU within an active DSU.")
    left = int(sys.argv[sys.argv.index("--size") + 1])
    os.makedirs(os.path.dirname(image), exist_ok=True); os.makedirs(dsu + "/dsu", exist_ok=True)
    remove(); put("dsu/install_dir", "/data/gsi/dsu/dsu/"); time.sleep(.05)
    with open(dsu + "/dsu/lp_metadata", "wb") as f: f.write(table(left))
    with open(image, "wb") as f:
        while left:
            data = sys.stdin.buffer.read(min(left, 1 << 20))
            if not data: sys.exit(f"image incomplete; expected {left} more bytes")
            f.write(data); f.flush(); left -= len(data)
    put("dsu/complete", "OK"); open(root + "/armed", "w").close()
    for name, text in (("install_status", "disabled"), ("one_shot_boot", "1"), ("install_status", "0"), ("active", "dsu")):
        put(name, text); time.sleep(.005)
'''


def read_table(data):
    """순정 첫 단계 init이 하듯 표를 검사하고 (구간의 섹터 수, 장치 이름, 시작 섹터)를 차례로 돌려준다. 틀린 표면 AssertionError다."""
    magic, size, _, limit = struct.unpack_from("<II32sI", data)
    assert (magic, size) == (0x616c4467, 52)
    magic, major, minor, header_size, header_sum, tables_size, tables_sum = struct.unpack_from("<IHHI32sI32s", data, 4096)
    assert magic == 0x414c5030 and major == 10 and minor <= 2 and header_size == (256 if minor == 2 else 128) and tables_size <= limit
    header, body = bytearray(data[4096:4096 + header_size]), data[4096 + header_size:]
    header[12:44] = bytes(32)
    assert hashlib.sha256(header).digest() == header_sum and len(body) == tables_size and hashlib.sha256(body).digest() == tables_sum
    rows = []
    for i, shape in enumerate(("<36s4I", "<QIQI", "<36sIQ", "<QIIQ36sI")):
        at, count, width = struct.unpack_from("<3I", header, 80 + 12 * i)
        assert width == struct.calcsize(shape) and at + count * width <= tables_size
        rows.append([struct.unpack_from(shape, body, at + n * width) for n in range(count)])
    (part,), runs, groups, devices = rows
    names = [d[4].rstrip(b"\0").decode() for d in devices]
    assert part[0].rstrip(b"\0") == b"system_gsi" and part[2:5] == (0, len(runs), 0) and len(groups) == 1
    for count, kind, start, source in runs:
        assert count and kind == 0 and source < len(devices) and (start + count) * 512 <= devices[source][3]
    assert not any(names[r[3]] == names[0] and r[2] < devices[0][0] for r in runs)
    return [(count, names[source], start) for count, _, start, source in runs]


def jdk(tool):
    """JAVA_HOME이나 PATH의 JDK 도구. macOS의 /usr/bin/javac처럼 이름만 있는 것은 실행해 보고 뺀다."""
    for path in (Path(os.environ.get("JAVA_HOME") or "/none") / "bin" / tool, shutil.which(tool)):
        if path and Path(path).is_file() and not subprocess.run([path, "-version"], capture_output=True).returncode:
            return str(path)
    return None


def image(noise, base=None, changes=(), size=SIZE):
    """단말 쪽이 읽는 만큼만(블록 수, 블록 크기, 표식) ext4처럼 보이는 이미지. 4 MiB마다 1 MiB는 0이다."""
    data = bytearray(base or b"".join(noise.randbytes(MIB) if i % 4 else bytes(MIB) for i in range(size // MIB)))
    data += noise.randbytes(size - len(data))
    struct.pack_into("<I", data, 1024 + 4, size // 4096)
    struct.pack_into("<I", data, 1024 + 24, 2)
    struct.pack_into("<H", data, 1024 + 56, 0xEF53)
    for at, count in changes:
        data[at * 4096:(at + count) * 4096] = noise.randbytes(count * 4096)
    return bytes(data)


class Device:
    """단말 하나. A가 설치돼 있고, 앱이 B의 꾸러미(작은 것이나 전체)를 받아 두었다."""

    def __init__(self, world, root, pack="delta"):
        self.world, self.root, self.spare, self.tools, self.shows_table = world, root, 1, world.tools, True
        for folder in ("metadata/gsi/dsu", "metadata/npay-ota", "data/system", "dev/block/mapper", "dev/block/by-name", "sys/dev/block/179:40",
                       "system/etc/npay-ota/keys", "proc/sys/vm", "props", BOX):
            (root / folder).mkdir(parents=True)
        (root / f"system/etc/npay-ota/keys/{world.key_id}.der").write_bytes(world.der)
        self.system = root / "dev/block/mapper/system_a"
        self.system.write_bytes(world.images["A"] + bytes(PARTITION - SIZE))
        (root / "sys/dev/block/179:40/uevent").write_text("MAJOR=179\nPARTN=40\nPARTNAME=super\n")
        with open(root / "dev/block/by-name/super", "wb") as f:
            f.truncate(64 * MIB)
        self.apps = root / "data/system/packages.list"
        self.apps.write_text("android 1000 0\nkr.npay.connect.update 10100 0\n")
        self.box = root / BOX
        shutil.copy(world.site / "update.txt", self.box)
        self.fetch(pack)
        self.seen = hashlib.sha256((self.box / "update.txt").read_bytes()).hexdigest()
        self.release("A")

    def fetch(self, pack):
        name = "full" if pack == "full" else "delta." + self.world.sums["A"]
        plan = self.world.index[name].split()[0]
        shutil.copy(self.world.site / f"plans/{plan}.txt", self.box)
        for _, part in ota_format.read_plan((self.box / f"{plan}.txt").read_bytes())["parts"]:
            shutil.copy(self.world.site / f"parts/{part}.bin", self.box)

    def release(self, name, **changed):
        values = {"version": self.world.versions[name], "device": "npay", "rom": "oneui-9", "base": "CZK3", "server": self.world.server} | changed
        (self.root / "system/etc/npay-ota/release.txt").write_text("".join(f"{k}={v}\n" for k, v in values.items()))

    def read(self, path):
        return (self.root / path).read_text() if (self.root / path).exists() else None

    def status(self):
        return self.read("metadata/gsi/dsu/install_status")

    def note(self):
        return self.read("metadata/npay-ota/update")

    def state(self):
        """npay.update.state. 실패한 때와 모자라는 크기는 뺀다."""
        return " ".join((self.read("props/npay.update.state") or "").split()[:2])

    def last(self):
        return (self.read("props/persist.npay.update.last") or "").split()[:3]

    def holds(self, path):
        """파일에 든 system의 이름. 어느 것도 아니면 MIXED다."""
        with open(path, "rb") as f:
            blocks, = struct.unpack_from("<I", f.read(2048), 1024 + 4)
            f.seek(0)
            found = hashlib.sha256(f.read(blocks * 4096)).hexdigest()
        return next((name for name, value in self.world.sums.items() if value == found), "MIXED")

    def assemble(self, img, to):
        """표가 적은 대로 /data의 이미지와 super의 system_a를 이어 붙인다. 순정 init처럼 못 읽는 표면 False다. 쓴 바이트 수를 written에 둔다."""
        try:
            runs = read_table((self.root / "metadata/gsi/dsu/dsu/lp_metadata").read_bytes())
        except (AssertionError, struct.error, ValueError):
            return False
        at, rows = 0, []
        for count, device, start in runs:
            rows.append(f"{at}-{at + count}: linear, {'179:40' if device == 'super' else '254:5'} {start}\n")
            at += count
        if self.shows_table:
            (self.root / "gsi_table").write_text("".join(rows))
        data, base, out = img.read_bytes(), self.system.read_bytes(), []
        cut = min(len(data) // 512, 3000)
        places = {"userdata": ((0, cut, 5000000), (cut, len(data) // 512, 700000)), "super": ((0, 10240, 2048), (10240, 30720, 90000))}
        for count, device, start in runs:
            first, last, at = next(p for p in places[device] if p[2] <= start and start + count <= p[2] + p[1] - p[0])
            out.append((data if device == "userdata" else base)[(first + start - at) * 512:(first + start - at + count) * 512])
        self.devices, self.written = {device for _, device, _ in runs}, len(data)
        to.write_bytes(b"".join(out))
        return True

    def worker(self, *args, cut=None):
        """npay-ota.jar를 돌리고 종료 코드를 돌려준다. cut이 True를 돌려주는 순간 전원이 끊긴다."""
        env = os.environ | {"NPAY_OTA_ROOT": str(self.root), "PATH": f"{self.tools}:/usr/bin:/bin"}
        process = subprocess.Popen([self.world.java, "-XX:TieredStopAtLevel=1", f"-Dnpay.spare={self.spare}", "-Dnpay.healthy=1", "-Dnpay.step=1",
                                    "-cp", self.world.classes, "kr.npay.connect.ota.Ota", *args],
                                   env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        while cut and process.poll() is None:
            if cut():
                with contextlib.suppress(ProcessLookupError, PermissionError):  # 그사이 스스로 끝났다. macOS는 PermissionError를 낸다
                    os.killpg(process.pid, signal.SIGKILL)
                break
            time.sleep(.0005)
        self.error = process.communicate(timeout=60)[1]
        return process.returncode

    def install(self, cut=None):
        return self.worker("install", self.seen, cut=cut)

    def power_on(self, cut=None, hangs=False):
        """전원을 한 번 넣는다: 첫 단계 init → gsid → npay-ota. (켜진 system, 이미지로 켜졌는가)를 돌려준다."""
        dsu = self.root / "metadata/gsi/dsu"
        (dsu / "booted").unlink(missing_ok=True)
        shutil.rmtree(self.root / "props", ignore_errors=True)
        status, from_image = self.status(), False
        if status and (status.isdigit() or status == "ok"):
            if status.isdigit():
                (dsu / "install_status").write_text("disabled" if (dsu / "one_shot_boot").exists() else str(int(status) + 1))
            from_image = (dsu / "active").exists() and (dsu / "dsu/lp_metadata").exists()
        img, mapped = self.root / "data/gsi/dsu/dsu/system_gsi.img", self.root / "dev/block/mapper/system_gsi"
        mapped.unlink(missing_ok=True)
        from_image = from_image and self.assemble(img, mapped)
        if from_image:
            (dsu / "booted").touch()
            (self.root / "props").mkdir()
            (self.root / "props/ro.npay.image_running").write_text("1")  # init이 정한다. 이름은 oneui.py가 바꾼 것이다
        runs = self.holds(mapped if from_image else self.system)
        if runs == "MIXED":
            return runs, from_image
        self.release(runs)
        unfinished = (dsu / "dsu/install_dir").exists() and not (self.status() is not None and (dsu / "dsu/complete").exists())
        if not from_image and (unfinished or self.status() == "wipe"):
            for path in (img, *(dsu / name for name in ("install_status", "one_shot_boot", "dsu/install_dir", "dsu/lp_metadata", "dsu/complete"))):
                path.unlink(missing_ok=True)
        if not (from_image and hangs):  # 멈춘 system은 npay-ota-guard가 다시 켠다
            self.worker("boot", cut=cut)
        return runs, from_image

    def settled(self):
        return self.status() is None and self.note() is None and self.holds(self.system) != "MIXED"


class World:
    """두 빌드(A와 다음 버전 B)를 만들어 내놓고, 단말 쪽 프로그램을 컴파일해 둔다."""

    def __init__(self, tmp, javac, java):
        self.java, self.classes, self.tools, self.server = java, str(tmp / "classes"), tmp / "tools", "https://x/y/"
        subprocess.run([javac, "--release", "11", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8", "-d", self.classes,
                        *sorted((OTA / "java").rglob("*.java"))], check=True)
        self.tools.mkdir()
        for name, text in TOOLS.items():
            (self.tools / name).write_text("#!/bin/sh\n" + text + "\n")
        (self.tools / "gsi_tool").write_text(f"#!{sys.executable}\n" + GSI_TOOL)
        for path in self.tools.iterdir():
            path.chmod(0o755)
        key = self.key = ota_keys.create(tmp / "ota.pem", bits=2048)
        self.der = ota_keys.public_der(key)
        self.key_id, self.site = ota_keys.key_id(self.der), tmp / "ota/site" / ota_keys.folder(key)
        noise = random.Random(7)
        old = image(noise)
        new = image(noise, old, [(300, 200), (1400, 3), (2300, 400)], NEW_SIZE)
        new = new[:4096 * 1500] + new[4096 * 1540:4096 * 1700] + new[4096 * 1660:]  # 자리를 옮긴 블록도 있게 한다
        new = new[:4096 * 600] + (b"npay-ota " * 91023)[:4096 * 200] + new[4096 * 800:]  # 압축되는 내용도 있게 한다
        self.images, self.versions = {"A": old, "B": new}, {"A": 202612220900, "B": 202612231030}
        self.sums = {name: hashlib.sha256(data).hexdigest() for name, data in self.images.items()}
        for name, data in self.images.items():
            release = tmp / "builds" / name
            release.mkdir(parents=True)
            (release / "system.img").write_bytes(data)
            info = {"version": self.versions[name], "device": "npay", "rom": "oneui-9", "base": "CZK3", "key": self.key_id, "server": self.server}
            (release / "manifest.json").write_text(json.dumps({
                "variant": "v", "system_bytes": len(data), "system_sha256": self.sums[name], "build_id": name, "options": {}, "ota": info}))
            with contextlib.redirect_stdout(io.StringIO()):
                ota_server.publish(release, tmp / "ota", tmp / "ota.pem", notes="첫 줄\n둘째 줄")
        self.index = ota_server.current(self.site, key)


@unittest.skipIf(os.name == "nt", "단말의 셸과 POSIX 신호를 흉내 낸다")
class WorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        javac, java = jdk("javac"), jdk("java")
        if not javac or not java:
            raise unittest.SkipTest("JDK가 없다")
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.world = World(Path(folder.name), javac, java)

    def device(self, pack="delta"):
        return Device(self.world, Path(self.enterContext(tempfile.TemporaryDirectory())), pack)

    def test_small_package_becomes_the_new_system(self):
        d = self.device()
        self.assertEqual((d.install(), d.status(), d.state()), (0, "0", "restart"))
        self.assertEqual(d.holds(d.system), "A")  # 다시 켜기 전에는 지금 system을 건드리지 않는다
        self.assertEqual(d.power_on(), ("B", True))
        self.assertEqual((d.devices, d.written), ({"userdata", "super"}, 10 * MIB))  # 13 MiB 가운데 바뀐 조각만 쓴다
        self.assertEqual((d.status(), d.note(), d.state(), d.last()), ("wipe", None, "idle", ["ok", "202612220900", "202612231030"]))
        self.assertEqual(d.holds(d.system), "B")
        self.assertEqual(d.read("dmctl.log").split(), "create npay_system_a linear 0 10240 /dev/block/by-name/super 2048 "
                                                      "linear 10240 20480 /dev/block/by-name/super 90000".split())
        self.assertEqual((d.install(), d.state()), (1, "failed restart_first"))
        self.assertEqual(d.power_on(), ("B", False))
        self.assertTrue(d.settled())
        self.assertFalse((d.root / "data/gsi/dsu/dsu/system_gsi.img").exists())
        self.assertEqual((d.install(), d.state()), (1, "failed not_newer"))

    def test_remembered_hash_saves_a_reading_and_a_wrong_one_does_no_harm(self):
        for known in "AB":
            with self.subTest(known):
                d = self.device()
                (d.root / "metadata/npay-ota/system").write_text(self.world.sums[known])
                self.assertEqual((d.install(), d.power_on(), d.written, d.holds(d.system)), (0, ("B", True), 10 * MIB, "B"))
                self.assertEqual(d.read("metadata/npay-ota/system"), self.world.sums["B"])
        d = self.device()
        (d.root / "metadata/npay-ota/system").write_text(self.world.sums["A"])
        with open(d.system, "r+b") as f:  # 기억한 뒤에 바뀐 system. 새 버전에서도 그대로인 자리다
            f.seek(MIB + 4096)
            f.write(b"changed by hand")
        self.assertEqual((d.install(), d.state(), d.status()), (1, "failed fetch_full", None))

    def test_everything_is_moved_when_the_running_table_is_unknown(self):
        d = self.device()
        d.shows_table = False
        self.assertEqual((d.install(), d.power_on(), d.holds(d.system), d.last()[0]), (0, ("B", True), "B", "ok"))

    def test_many_changes_are_made_twice_instead_of_held(self):
        d = self.device()
        classes = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = classes / "Ota.java"
        source.write_text((OTA / "java/kr/npay/connect/ota/Ota.java").read_text(encoding="utf-8").replace("HELD = 64;", "HELD = 3;"), encoding="utf-8")
        subprocess.run([jdk("javac"), "--release", "11", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8", "-cp", self.world.classes, "-d", classes, source], check=True)
        held, self.world.classes = self.world.classes, f"{classes}{os.pathsep}{self.world.classes}"
        self.addCleanup(setattr, self.world, "classes", held)
        self.assertEqual((d.install(), d.power_on(), d.written, d.holds(d.system)), (0, ("B", True), 10 * MIB, "B"))

    def test_whole_package_repairs_a_system_that_was_changed(self):
        d = self.device()
        with open(d.system, "r+b") as f:
            f.seek(9 * MIB)
            f.write(b"changed by hand")
        self.assertEqual((d.install(), d.state(), d.status()), (1, "failed fetch_full", None))
        d.fetch("full")
        self.assertEqual(d.install(), 0)
        self.assertEqual((d.power_on(), d.holds(d.system)), (("B", True), "B"))
        self.assertEqual((d.devices, d.written), ({"userdata"}, NEW_SIZE))

    def test_whole_image_after_a_mixed_one_did_not_start(self):
        """섞은 표로 켜지지 않으면 옛 system으로 돌아오고, 다음에는 전체를 쓴다. 받아들여지면 그다음부터 다시 섞는다."""
        d = self.device()
        d.install()
        table = d.root / "metadata/gsi/dsu/dsu/lp_metadata"
        table.write_bytes(table.read_bytes()[:-1])  # init이 읽지 못하는 표
        self.assertEqual(d.power_on(), ("A", False))
        self.assertEqual((d.settled(), d.last()[0], table.exists(), d.read("metadata/npay-ota/mixed")), (True, "returned", False, ""))
        self.assertEqual((d.install(), d.power_on()), (0, ("B", True)))
        self.assertEqual((d.devices, d.written, d.holds(d.system)), ({"userdata"}, NEW_SIZE, "B"))
        self.assertIsNone(d.read("metadata/npay-ota/mixed"))

    def test_whole_image_when_the_table_is_not_the_expected_one(self):
        d = self.device()
        tools = Path(self.enterContext(tempfile.TemporaryDirectory())) / "tools"
        shutil.copytree(self.world.tools, tools)
        text = (tools / "gsi_tool").read_text()
        self.assertIn('b"system_gsi"', text)
        (tools / "gsi_tool").write_text(text.replace('b"system_gsi"', 'b"other_gsi" if left < 13 << 20 else b"system_gsi"'))
        d.tools = tools
        self.assertEqual((d.install(), d.state()), (0, "restart"))
        self.assertIn("unexpected lp_metadata", d.error)
        self.assertEqual((d.power_on(), d.devices, d.holds(d.system)), (("B", True), {"userdata"}, "B"))

    def test_a_build_that_does_not_run_gives_way_to_the_old_one(self):
        hangs, no_app = self.device(), self.device()
        for d in (hangs, no_app):
            self.assertEqual(d.install(), 0)
        self.assertEqual(hangs.power_on(hangs=True), ("B", True))
        no_app.apps.write_text("android 1000 0\n")  # 업데이트 앱이 없는 빌드는 다음 업데이트를 받지 못하므로 받아들이지 않는다
        waited = time.monotonic() + 2
        no_app.power_on(cut=lambda: time.monotonic() > waited)
        for d in (hangs, no_app):
            self.assertEqual((d.status(), d.holds(d.system), d.power_on()), ("disabled", "A", ("A", False)))
            self.assertEqual((d.settled(), d.last()), (True, ["returned", "202612220900", "202612231030"]))

    def test_service_that_starts_again_waits_for_the_restart(self):
        d = self.device()
        d.install()
        d.worker("boot")
        self.assertEqual((d.status(), d.state()), ("0", "restart"))

    def test_first_stage_that_ignores_the_image(self):
        d = self.device()
        d.install()
        shutil.rmtree(d.root / "props")
        d.worker("boot")
        self.assertEqual((d.settled(), d.state()), (True, "failed not_started"))

    def test_refused_before_anything_is_written(self):
        def flip(path, at=100):
            data = bytearray(path.read_bytes())
            data[at] ^= 1
            path.write_bytes(data)

        def reheader(d):  # 압축 머리말만 바꾼다. 풀면 같은 내용이라 이미지 전체 해시로는 알 수 없다
            found = ota_format.read_plan(plan(d).read_bytes())
            part, at = next(op[3:5] for op in found["ops"] if op[-1] == "zlib")
            path = d.box / f"{found['parts'][part][1]}.bin"
            data = path.read_bytes()
            self.assertEqual(data[at:at + 2], b"\x78\x9c")
            path.write_bytes(data[:at + 1] + b"\xda" + data[at + 2:])

        def relist(d, old, new):
            path = d.box / "update.txt"
            path.write_bytes(path.read_bytes().replace(old, new))
            d.seen = hashlib.sha256(path.read_bytes()).hexdigest()

        def plan(d):
            return next(p for p in d.box.glob("*.txt") if p.name != "update.txt")

        cases = {
            "바뀐 목록": ("signature", lambda d: relist(d, b"version=202612231030", b"version=202612231031")),
            "이미지에 키가 없음": ("signature", lambda d: shutil.rmtree(d.root / "system/etc/npay-ota/keys")),
            "사용자가 본 것과 다른 목록": ("changed", lambda d: setattr(d, "seen", "0" * 64)),
            "바뀐 조각": ("damaged", lambda d: flip(max(d.box.glob("*.bin"), key=lambda p: p.stat().st_size))),
            "잘린 조각": ("damaged", lambda d: os.truncate(max(d.box.glob("*.bin"), key=lambda p: p.stat().st_size), 1000)),
            "풀면 같지만 바뀐 조각": ("damaged", reheader),
            "바뀐 계획": ("damaged", lambda d: flip(plan(d))),
            "계획이 없음": ("fetch_full", lambda d: plan(d).unlink()),
            "다른 펌웨어로 만든 빌드": ("needs_pc", lambda d: d.release("A", base="CZL1")),
            "다른 단말": ("needs_pc", lambda d: d.release("A", device="other")),
            "더 새 버전이 설치돼 있음": ("not_newer", lambda d: d.release("A", version=202612240000)),
            "system_a가 작음": ("needs_pc", lambda d: os.truncate(d.system, NEW_SIZE - 4096)),
            "/data에 자리가 없음": ("no_space", lambda d: setattr(d, "spare", 1 << 60)),
        }

        def run(case):
            name, (code, change) = case
            d = devices[name]
            change(d)
            return name, code, d.install(), d.state(), d.status(), d.note()

        devices = {name: self.device() for name in cases}
        with ThreadPoolExecutor(4) as pool:
            for name, code, *found in pool.map(run, cases.items()):
                with self.subTest(name):
                    self.assertEqual(found, [1, "failed " + code, None, None])

    def test_image_that_is_not_the_promised_one_is_never_armed(self):
        """서명은 맞지만 결과가 약속과 다른 꾸러미(읽다가 저장장치가 틀린 때도 같다). 다 쓴 뒤에도 다음 부팅에 걸면 안 된다."""
        d = self.device()
        plan = next(p for p in d.box.glob("*.txt") if p.name != "update.txt")
        text, wrong = plan.read_bytes().replace(self.world.sums["B"].encode(), b"0" * 64), b"0" * 64
        name = hashlib.sha256(text).hexdigest()
        plan.with_name(name + ".txt").write_bytes(text)
        signed, _ = ota_format.split_index((d.box / "update.txt").read_bytes())
        signed = signed.replace(plan.stem.encode(), name.encode()).replace(b"system_sha256=" + self.world.sums["B"].encode(), b"system_sha256=" + wrong)
        (d.box / "update.txt").write_bytes(signed + f"signature.{self.world.key_id}={ota_keys.sign(self.world.key, signed)}\n".encode())
        d.seen = hashlib.sha256((d.box / "update.txt").read_bytes()).hexdigest()
        self.assertEqual((d.install(), d.state(), d.status(), d.note()), (1, "failed damaged", None, None))
        self.assertFalse((d.root / "armed").exists())

    def test_power_cut_at_any_moment(self):
        def after(event, seconds):
            """event가 참이 되고 seconds초 뒤에 참이 되는 함수."""
            since = []

            def due():
                if not since and event():
                    since.append(time.monotonic())
                return bool(since) and time.monotonic() >= since[0] + seconds
            return due

        def run(case):
            phase, seconds, again = case
            d = devices[case]
            if phase == "staging":
                d.install(cut=after(lambda: d.note() is not None, seconds))
            else:
                d.install()
                d.power_on(cut=after(lambda: phase == "trial" or d.status() == "ok", seconds))
            seen = [(phase, d.status(), d.holds(d.system), (d.note() or "-").split()[0])]
            if again:  # 다음에 켜지는 동안 한 번 더 끊긴다
                seen.append(d.power_on(cut=after(lambda: True, again)))
            for _ in range(5):
                seen.append(d.power_on())
                if seen[-1][0] == "MIXED" or d.settled() and not seen[-1][1]:
                    break
            return d.settled() and not seen[-1][1], seen

        moment = random.Random(CUTS)
        cases = [(phase, longest * moment.random(), moment.random() * i % 2) for i in range(CUTS)
                 for phase, longest in (("staging", .4), ("trial", .6), ("copying", .15))]
        devices = {case: self.device("full" if i // 3 % 4 == 3 else "delta") for i, case in enumerate(cases)}
        with ThreadPoolExecutor(4) as pool:
            for (good, seen), case in zip(pool.map(run, cases), cases):
                with self.subTest(case=case, seen=seen):
                    self.assertTrue(good)
                if CUTS > 9:
                    print(case[0], *seen, sep=" → ")


@unittest.skipIf(os.name == "nt", "단말의 셸 스크립트다")
class ScriptTest(unittest.TestCase):
    """초 단위로 줄인 npay-ota-guard와 npay-ota. 기다리는 시간이 대부분이라 경우마다 폴더를 따로 두고 함께 돌린다."""

    def start(self, script, changes, files, *args):
        """단말의 파일 {경로: 내용, 또는 가리킬 곳(Path)}을 두고 스크립트를 띄운다. (폴더, 프로세스)를 돌려준다."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tools = {f"tools/{name}": "#!/bin/sh\n" + TOOLS[name] + "\n" for name in ("getprop", "log", "logcat", "setprop", "reboot", "svc", "timeout")}
        tools |= {path: text for path, text in files.items() if path.startswith("tools/")}
        text = (OTA / script).read_text(encoding="utf-8").replace("/sys/power/", f"{root}/power/").replace("/data/local/tmp/", f"{root}/")
        (root / "power").mkdir()
        for old, new in changes:
            self.assertRegex(text, old)
            text = re.sub(old, new.replace("ROOT", str(root)), text)
        for path, content in {**files, **tools, script: text}.items():
            (root / path).parent.mkdir(exist_ok=True)
            if isinstance(content, Path):
                (root / path).symlink_to(root / content)
            else:
                (root / path).write_text(content)
        for path in (*tools, script):
            (root / path).chmod(0o755)
        return root, subprocess.Popen(["sh", root / script, *(a.replace("ROOT", str(root)) for a in args)],
                                      env={"PATH": f"{root}/tools:/usr/bin:/bin", "NPAY_OTA_ROOT": str(root)})

    def done(self, root):
        return (root / "reboots").read_text().split("\n")[:-1] if (root / "reboots").exists() else []

    def finished(self, root, process):
        self.assertEqual(process.wait(10), 0)
        return self.done(root)

    def test_guard_ends_only_a_trial(self):
        changes = [("(?m)^DSU=.*", "DSU=ROOT/dsu"), ("900", "8"), ("sleep 5", "sleep .3"), (r"\+ 5", "+ 1"), ("sleep 60", "sleep .3"),
                   ("/proc/sysrq-trigger", "ROOT/sysrq")]
        running = []
        stuck = "#!/bin/sh\n" + TOOLS["reboot"] + '; while [ -d "$NPAY_OTA_ROOT" ]; do sleep .1; done\n'  # 단말의 reboot은 돌아오지 않는다
        for name, booted, status, completed, later, restarts in (
                ("다시 켜기를 기다리거나 돌아온 이미지", False, "disabled", True, None, 0),
                ("시험이 부팅을 끝내지 못함", True, "disabled", False, None, 1),
                ("시험이 켜졌지만 받아들여지지 않음", True, "disabled", True, None, 1),
                ("받아들여진 시험", True, "disabled", True, "ok", 0),
                ("system_a를 쓰는 중", True, "ok", False, None, 0),
                ("system_a가 완성됨", True, "wipe", False, None, 0)):
            files = {"tools/reboot": stuck, "dsu/install_status": status, **({"dsu/booted": ""} if booted else {}), **({"props/sys.boot_completed": "1"} if completed else {})}
            running.append((name, later, restarts, *self.start("npay-ota-guard", changes, files)))
        time.sleep(.4)
        for _, later, _, root, _ in running:
            if later:
                (root / "dsu/install_status").write_text(later)
        for name, _, restarts, root, process in running:
            with self.subTest(name):
                self.assertEqual(self.finished(root, process), ["reboot"] * restarts)
                self.assertEqual((root / "sysrq").exists(), bool(restarts))  # init이 멈춰서 reboot이 듣지 않아도 다시 켠다

    def test_requests_from_the_app(self):
        changes = [("(?m)^BOX=.*", "BOX=ROOT/box"), ("sleep 60", ":"),
                   (r"CLASSPATH=\S+ /system/bin/app_process /system/bin kr\.npay\.connect\.ota\.Ota \"\$@\"", 'echo "worker $*" >> ROOT/reboots')]
        good = "a" * 64
        for name, action, index, file, state, expected in (
                ("설치", "install", good, "request", "idle", [f"worker install {good}"]),
                ("다시 시작을 기다리는데 또 설치", "install", good, "request", "restart", []),
                ("실패한 뒤 다시 설치", "install", good, "request", "failed io 1 0", [f"worker install {good}"]),
                ("다시 시작", "restart", "", "request", "restart", ["svc power reboot", "reboot"]),
                ("업데이트가 끝난 뒤 다시 시작", "restart", "", "request", "idle", ["svc power reboot", "reboot"]),
                ("쓰는 중에 다시 시작", "restart", "", "request", "finishing 41", []),
                ("아는 말이 아님", "install;reboot", good, "request", "idle", []),
                ("목록 이름이 해시가 아님", "install", "$(reboot)", "request", "idle", ["worker install "]),
                ("다른 파일", "install", good, "part.bin", "idle", []),
                ("이름을 바꾸기 전의 파일", "install", good, "request.tmp", "idle", []),
                ("파일이 아니라 링크", "install", good, "link", "idle", [])):
            with self.subTest(name):
                text = f"npay-update-request 1\naction={action}\nindex={index}\n"
                files = {"box/other": text, "box/request": Path("box/other") if file == "link" else text, "props/npay.update.state": state}
                root, process = self.start("npay-ota", changes, files, "y", "ROOT/box", "request" if file == "link" else file)
                self.assertEqual(self.finished(root, process), expected)

    def test_request_that_nobody_watched(self):
        """켜진 직후나 앱의 폴더가 새로 생긴 직후에는 아직 inotifyd가 보지 않는다. 그때 온 부탁도 받지만, 전원이 끊기기 전의 것은 버린다."""
        text = "npay-update-request 1\naction=install\nindex=%s\n"
        worker = f'echo "worker $*" >> ROOT/reboots; [ "$1" != boot ] || printf "{text % ("b" * 64)}" > ROOT/box/request'
        changes = [("(?m)^BOX=.*", "BOX=ROOT/box"), ("/system/bin/npay-ota y", "sh ROOT/npay-ota y"),
                   (r"CLASSPATH=\S+ /system/bin/app_process /system/bin kr\.npay\.connect\.ota\.Ota \"\$@\" \|\|", worker.replace("\n", r"\\n") + " ||")]
        root, process = self.start("npay-ota", changes, {
            "box/request": text % ("a" * 64), "props/npay.update.state": "idle",
            "tools/inotifyd": '#!/bin/sh\necho watching >> "$NPAY_OTA_ROOT/reboots"; while [ -d "$NPAY_OTA_ROOT" ]; do sleep .1; done\n'})
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        until = time.monotonic() + 5
        while "watching" not in self.done(root) and time.monotonic() < until:
            time.sleep(.05)
        self.assertEqual(self.done(root), ["worker boot", "worker install " + "b" * 64, "watching"])

    def test_device_stays_awake_during_the_work(self):
        """화면이 꺼지면 커널이 잠들 수 있다. 실패해도 잠금은 푼다."""
        worker = r"CLASSPATH=\S+ /system/bin/app_process /system/bin kr\.npay\.connect\.ota\.Ota \"\$@\""
        look = "{ cat ROOT/power/wake_lock; ls ROOT/power; false; } >> ROOT/reboots"
        files = {"box/request": "action=install\nindex=" + "a" * 64 + "\n"}
        root, process = self.start("npay-ota", [("(?m)^BOX=.*", "BOX=ROOT/box"), (worker, look)], files, "y", "ROOT/box", "request")
        self.assertEqual(self.finished(root, process), ["npay-ota", "wake_lock"])
        self.assertEqual((root / "power/wake_unlock").read_text(), "npay-ota\n")

    def test_reason_for_a_failure_is_logged(self):
        """init은 서비스가 쓴 글을 버린다. logcat에 남기고, 프로그램이 까닭을 정하지 못하고 죽었을 때만 상태를 대신 적는다."""
        worker = r"CLASSPATH=\S+ /system/bin/app_process /system/bin kr\.npay\.connect\.ota\.Ota \"\$@\""
        for name, state, expected in (("죽음", "", "failed io"), ("까닭을 정함", "failed no_space 1 5", "failed no_space 1 5")):
            with self.subTest(name):
                fails = f'{{ echo out; echo "java.io.IOException: why" >&2; [ -z "{state}" ] || setprop npay.update.state "{state}"; false; }}'
                root, process = self.start("npay-ota", [("(?m)^BOX=.*", "BOX=ROOT/box"), (worker, fails)],
                                           {"box/request": "action=install\nindex=" + "a" * 64 + "\n"}, "y", "ROOT/box", "request")
                self.finished(root, process)
                self.assertEqual((root / "log").read_text().splitlines(), ["-t npay-ota out", "-t npay-ota java.io.IOException: why"])
                self.assertTrue((root / "props/npay.update.state").read_text().startswith(expected))

    def test_reason_outlives_a_restart(self):
        """logcat은 다시 켜면 사라지고, 시험에 실패한 단말은 guard가 다시 켠다. 실패했을 때만 까닭을 adb가 읽을 수 있는 파일로 남긴다.
        그 폴더에는 셸도 쓸 수 있어서, 누가 둔 링크는 지운 바로 뒤에 다시 끼워 넣은 것이라도 따라가지 않는다."""
        worker = r"CLASSPATH=\S+ /system/bin/app_process /system/bin kr\.npay\.connect\.ota\.Ota \"\$@\""
        lines = ["logcat -d -v threadtime -s npay-ota gsid", "-t npay-ota java.io.IOException: why"]
        for name, state, files, expected in (
                ("실패", "failed damaged 1 0", {}, lines),
                ("지난번 것이 남아 있음", "failed damaged 1 0", {"npay-ota.txt": "old"}, lines),
                ("성공", "restart", {}, None),
                ("누가 둔 링크", "failed damaged 1 0", {"npay-ota.txt": Path("box/other")}, lines),
                ("지운 뒤에 끼워 넣은 링크", "failed damaged 1 0", {"npay-ota.txt": Path("box/other"), "tools/rm": "#!/bin/sh\n"}, None)):
            with self.subTest(name):
                tells = f'{{ echo "java.io.IOException: why" >&2; setprop npay.update.state "{state}"; }}'
                files = {"box/request": "action=install\nindex=" + "a" * 64 + "\n", "box/other": "keep", **files}
                root, process = self.start("npay-ota", [("(?m)^BOX=.*", "umask 077; BOX=ROOT/box"), (worker, tells)], files, "y", "ROOT/box", "request")
                self.finished(root, process)
                why = root / "npay-ota.txt"
                self.assertEqual((root / "box/other").read_text(), "keep")
                self.assertEqual(why.read_text().splitlines() if why.is_file() and not why.is_symlink() else None, expected)
                self.assertEqual((root / "power/wake_unlock").read_text(), "npay-ota\n")
                if expected:
                    self.assertEqual(why.stat().st_mode & 0o777, 0o644)  # init이 띄운 서비스의 파일은 원래 root만 읽는다


if __name__ == "__main__":
    unittest.main()
