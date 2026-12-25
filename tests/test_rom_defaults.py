"""templates/boot/의 npay-adb.j2·npay-defaults.j2를 빌드 옵션으로 렌더링해 호스트 sh에서 돌려 본다.

settings·cmd·pm 등 기기 명령은 가짜 함수로 바꾸고, settings 값은 임시 폴더의 파일로 둔다.
기기 셸(mksh)과 같은 POSIX 문법만 쓰는지도 함께 본다. sh가 없는 Windows에서는 건너뛴다.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
try:
    import jinja2  # noqa: F401
    import build_rom
except ImportError:  # Jinja2가 없는 Python
    build_rom = None
SH = shutil.which("sh")
# 테스트가 넘기지 않은 옵션의 값
DEFAULTS = {"NPAY_BUILD": "", "NPAY_ADB": "off"}

FAKES = r'''
settings() {
    f="$STORE/$2.$3"
    case "$1" in
        get) [ -f "$f" ] && cat "$f" || echo null ;;
        put) printf '%s' "$4" > "$f" ;;
        delete) rm -f "$f" ;;
    esac
}
cmd() { :; }
pm() { echo "pm $*" >> "$STORE/log"; }
setprop() { echo "setprop $*" >> "$STORE/log"; }
getprop() {
    case "$1" in
        init.svc.adbd) echo running ;;
        sys.usb.config) cat "$STORE/prop.sys.usb.config" 2>/dev/null ;;
    esac
}
sleep() { :; }
restorecon() { :; }
chown() { :; }
chcon() { :; }
'''


@unittest.skipIf(SH is None or build_rom is None, "sh 또는 Jinja2 없음")
class RomDefaultsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = self.dir / "settings"
        self.store.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def boot(self, **options):
        o = {**DEFAULTS, **options}
        self.scripts = build_rom.defaults_scripts(o["NPAY_BUILD"], o["NPAY_ADB"])
        for name in ("npay-adb", "npay-defaults"):  # init의 순서
            self.run_script(name)
        self.usb_follows()

    def run_script(self, name):
        script = self.scripts[f"/system/bin/{name}"].decode()
        script = script.replace("/sys/class/xcusb_class/usbsel_device", str(self.dir / "usbsel"))
        script = script.replace("/metadata/npay-log", str(self.dir / "npay-log"))
        script = script.replace("/system/bin/npay-bootlog", str(self.dir / "npay-bootlog"))
        subprocess.run([SH, "-c", FAKES + script], check=True, env={"STORE": str(self.store), "PATH": "/usr/bin:/bin"})

    def usb_follows(self):
        """Android가 USB 디버깅에 맞춰 sys.usb.config를 바꾸면 init이 npay-usb를 띄운다."""
        config = "adb" if self.get("global", "adb_enabled") == "1" else "none"
        (self.store / "prop.sys.usb.config").write_text(config)
        self.run_script("npay-usb")

    def toggle_usb_debugging(self, on):
        """사용자가 설정에서 USB 디버깅을 켜거나 끈다."""
        (self.store / "global.adb_enabled").write_text("1" if on else "0")
        self.usb_follows()

    def get(self, ns, key):
        f = self.store / f"{ns}.{key}"
        return f.read_text() if f.exists() else None

    def usb(self):
        """스위치의 지금 모드. 실제 노드는 "1:usb device 0:host mode,cur:N"을 돌려주고, 쓰면 N만 쓴다."""
        return (self.dir / "usbsel").read_text().strip().rsplit("cur:", 1)[-1]

    def log(self):
        f = self.store / "log"
        return f.read_text() if f.exists() else ""

    def test_usb_switch_follows_usb_debugging(self):
        """USB-C 스위치는 USB 디버깅을 따라간다: 켜지면 장치 모드(1), 꺼지면 순정의 호스트 모드(0). 무선 5555는 늘 닫는다."""
        (self.dir / "usbsel").write_text("0")
        self.boot(NPAY_BUILD="b1", NPAY_ADB="off")
        self.assertEqual(self.usb(), "0")
        self.toggle_usb_debugging(True)  # 설정에서 켜면 재부팅 없이 장치 모드
        self.assertEqual(self.usb(), "1")
        self.toggle_usb_debugging(False)
        self.assertEqual(self.usb(), "0")
        self.boot(NPAY_BUILD="b2", NPAY_ADB="off")
        self.assertEqual(self.usb(), "0")
        self.toggle_usb_debugging(True)
        self.boot(NPAY_BUILD="b2", NPAY_ADB="off")  # off 빌드에서 켠 USB 디버깅은 재부팅해도 유지된다
        self.assertEqual((self.get("global", "adb_enabled"), self.usb()), ("1", "1"))
        self.assertIn("setprop service.adb.tcp.port 0", self.log())
        self.assertIn("setprop ctl.restart adbd", self.log())
        self.assertNotIn("setprop service.adb.tcp.port 5555", self.log())

    def test_added_apps_get_their_permissions_once_per_build(self):
        """데이터를 두고 업데이트하면 새로 넣은 시스템 앱이 권한 없이 시작할 수 있어 빌드마다 한 번 허용한다."""
        self.boot(NPAY_BUILD="b1")
        granted = [line.split()[2:] for line in self.log().splitlines() if line.startswith("pm grant ")]
        self.assertIn(["com.samsung.android.aware.service", "android.permission.ACCESS_BACKGROUND_LOCATION"], granted)
        self.assertIn(["com.samsung.android.allshare.service.mediashare", "android.permission.NEARBY_WIFI_DEVICES"], granted)
        self.boot(NPAY_BUILD="b1")
        self.assertEqual(self.log().count("pm grant "), len(granted))
        self.boot(NPAY_BUILD="b2")
        self.assertEqual(self.log().count("pm grant "), 2 * len(granted))

    def test_boot_log_keeps_two_boots(self):
        """진단용 빌드의 로그는 지금 부팅과 바로 앞 부팅 것만 남긴다. /metadata가 마운트되지 않으면 그만둔다. logcat은 돌아가며
        덮어써서 앞부분이 사라지므로 처음 것은 따로 남긴다."""
        script = (build_rom.TEMPLATES / "boot/npay-bootlog").read_text(encoding="utf-8")
        mounts, metadata, shared = self.dir / "mounts", self.dir / "metadata", self.dir / "tmp" / "npay-log"
        script = script.replace("/proc/mounts", str(mounts)).replace("LOG=/metadata/", f"LOG={metadata}/")
        script = script.replace("SHARED=/data/local/tmp/npay-log", f"SHARED={shared}").replace("/sys/fs/pstore", str(self.dir / "pstore"))
        fakes = ('dmesg() { echo "kernel $BOOT"; }\nps() { :; }\nsync() { wait; }\nseq() { echo 1; }\nchown() { :; }\n'
                 'logcat() { case "$*" in *" -f "*) echo "log $BOOT" > logcat.txt; echo "$*" > "$STORE/logcat" ;; *) echo "first $BOOT" ;; esac; }\n'
                 'df() { [ "$FREE" ] || return 1; echo Filesystem 1K-blocks Used Available Use% Mounted on; echo /dev/x 99999 1 "$FREE" 1% /metadata; }\n'
                 'head() { echo "$2" >> "$STORE/head"; cat; }\n')

        def boot(name, free=20000):
            (self.store / "head").unlink(missing_ok=True)
            subprocess.run([SH, "-c", FAKES + fakes + script], check=True, stderr=subprocess.DEVNULL,
                           env={"STORE": str(self.store), "PATH": "/usr/bin:/bin", "BOOT": name, "FREE": str(free)})
            if not (self.store / "head").exists():
                return None
            logcat = (self.store / "logcat").read_text().split()
            size, old_files = (int(logcat[logcat.index(option) + 1]) for option in ("-r", "-n"))
            return sum(int(limit) // 1024 for limit in (self.store / "head").read_text().split()) + (old_files + 1) * size

        mounts.write_text("/dev/root / ext4 ro 0 0\n")
        boot("none")
        self.assertFalse(metadata.exists())
        mounts.write_text("/dev/block/by-name/metadata /metadata ext4 rw 0 0\n")
        boot("one")
        shared.parent.mkdir()  # /data가 열린 뒤에는 adb로 받을 사본도 둔다
        boot("two")
        (self.dir / "pstore").mkdir()  # 커널이 멈춰서 다시 켜졌으면 RAM에 남은 마지막 말도 담는다. 작은 파티션이라 끝부분만
        (self.dir / "pstore" / "console-ramoops-0").write_bytes(b"x" * 500_000 + b"Kernel panic")
        boot("three")
        last = (metadata / "npay-log" / "current" / "last-console-ramoops-0").read_bytes()
        self.assertTrue(last.endswith(b"xxKernel panic") and len(last) < 400_000)
        self.assertEqual([p.name for p in (metadata / "npay-log").glob("*/last-*")], ["last-console-ramoops-0"])
        logs = {p.name: "".join((p / name).read_text() for name in ("dmesg.txt", "logcat-first.txt", "logcat.txt"))
                for p in (metadata / "npay-log").iterdir()}
        self.assertEqual(logs, {"current": "kernel three\nfirst three\nlog three\n", "previous": "kernel two\nfirst two\nlog two\n"})
        self.assertEqual({p.name for p in shared.iterdir()}, {"current", "previous"})
        # 압축 메모리가 LZ4인지, 메모리와 eMMC가 얼마나 바쁜지는 셸에서 읽지 못하는 값이라 여기에 남긴다
        memory = (shared / "current" / "memory.txt").read_text()
        for path in ("/sys/block/zram0/comp_algorithm", "/proc/swaps", "/sys/block/mmcblk0/queue/scheduler"):
            self.assertIn(f"== {path}\n", memory)
        self.assertEqual((shared / "previous" / "logcat.txt").read_text(), "log two\n")
        # vold의 키가 있는 작은 파티션이라, 남은 공간의 절반까지만(최대 6MB) 쓴다. 자리가 거의 없으면 남기지 않는다
        self.assertEqual(boot("roomy", 20000), 6144)
        self.assertLessEqual(boot("small", 3000), 1500)
        self.assertEqual(boot("unknown", ""), 2048 // 3 + 2048 // 6 * 4)  # 남은 공간을 모르면 약 2MB만 쓴다
        shutil.rmtree(metadata)
        boot("full", 500)
        self.assertFalse((metadata / "npay-log" / "current" / "dmesg.txt").exists())

    def test_normal_build_clears_boot_logs(self):
        """진단용이 아닌 빌드는 앞선 진단용 빌드가 metadata에 남긴 기록을 지운다."""
        logs, program = self.dir / "npay-log", self.dir / "npay-bootlog"
        for diagnostic in (True, False):
            logs.mkdir(exist_ok=True)
            program.touch() if diagnostic else program.unlink()
            self.boot(NPAY_BUILD="b1", NPAY_ADB="off")
            self.assertEqual(logs.exists(), diagnostic)

    def test_usb_switch_reads_the_function_list(self):
        """mtp,adb처럼 여러 기능이어도 adb가 있으면 장치 모드다. 같은 값이면 다시 쓰지 않는다."""
        (self.dir / "usbsel").write_text("1:usb device 0:host mode,cur:0")
        self.scripts = build_rom.defaults_scripts("b1")
        for config, expected in (("mtp,adb", "1"), ("mtp", "0"), ("none", "0"), ("adb", "1")):
            (self.store / "prop.sys.usb.config").write_text(config)
            self.run_script("npay-usb")
            self.assertEqual(self.usb(), expected, config)
            (self.dir / "usbsel").write_text(f"1:usb device 0:host mode,cur:{expected}")
        before = (self.dir / "usbsel").stat().st_mtime_ns
        self.run_script("npay-usb")
        self.assertEqual((self.dir / "usbsel").stat().st_mtime_ns, before)

    def test_always_and_off(self):
        self.boot(NPAY_BUILD="b1", NPAY_ADB="always")
        (self.store / "global.adb_enabled").write_text("0")  # always: 사용자가 꺼도 다음 부팅에 다시 켠다
        self.boot(NPAY_BUILD="b1", NPAY_ADB="always")
        self.assertEqual(self.get("global", "adb_enabled"), "1")
        self.boot(NPAY_BUILD="b2", NPAY_ADB="off")  # off 빌드의 첫 부팅: 한 번 끈다
        self.assertEqual(self.get("global", "adb_enabled"), "0")
        (self.store / "global.adb_enabled").write_text("1")  # 사용자가 설정에서 USB 디버깅을 켰다
        self.boot(NPAY_BUILD="b2", NPAY_ADB="off")
        self.boot(NPAY_BUILD="b2", NPAY_ADB="off")
        self.assertEqual(self.get("global", "adb_enabled"), "1")  # 재부팅해도 유지
        self.boot(NPAY_BUILD="b3", NPAY_ADB="off")  # off 빌드를 새로 올리면 다시 한 번 끈다
        self.assertEqual(self.get("global", "adb_enabled"), "0")

    def test_screen_timeout_is_set_once(self):
        """처음 한 번만 화면이 꺼지지 않게 하고, 사용자가 바꾼 값은 새 빌드에서도 그대로 둔다."""
        self.boot(NPAY_BUILD="b1")
        self.assertEqual(self.get("system", "screen_off_timeout"), "2147483647")
        (self.store / "system.screen_off_timeout").write_text("300000")
        for build in ("b1", "b2"):
            self.boot(NPAY_BUILD=build)
            self.assertEqual(self.get("system", "screen_off_timeout"), "300000")

    def test_test_app_is_installed_once_a_build(self):
        """지운 점검 앱은 새 빌드가 올 때까지 다시 깔지 않는다."""
        for build in ("b1", "b1", "b2"):
            self.boot(NPAY_BUILD=build)
        self.assertEqual(self.log().count("pm install -r -g /system/etc/npay-hwtest/NpayHwTest.apk"), 2)


if __name__ == "__main__":
    unittest.main()
