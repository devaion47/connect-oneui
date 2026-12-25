"""scripts/oneui.py의 호스트 테스트. 삼성 파일 대신 같은 모양의 작은 파일(dex, jar, 프로필, 정책)을 만들어 고쳐 본다."""
import hashlib
import io
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT)]
import build_rom  # noqa: E402
import import_firmware  # noqa: E402
import ogg_lead  # noqa: E402
import oneui  # noqa: E402
from ext4_writer import Node, write_image  # noqa: E402
from ext4img import Ext4Error, Ext4Image  # noqa: E402

LABEL = b"u:object_r:system_file:s0\0"
SH = shutil.which("sh")


def make_dex(*bodies):
    """dex 여러 개를 이은 v41 컨테이너. 확인 값은 0으로 비워 둔다."""
    return b"".join(b"dex\n041\0" + bytes(24) + struct.pack("<II", 120 + len(body), 120) + bytes(80) + body for body in bodies)


def checks_match(dex):
    """각 dex에 적힌 체크섬과 서명이 내용과 맞는가."""
    start, good = 0, []
    while start < len(dex):
        size, = struct.unpack_from("<I", dex, start + 32)
        one = dex[start:start + size]
        good.append(struct.unpack_from("<I", one, 8)[0] == zlib.adler32(one[12:]) and one[12:32] == hashlib.sha1(one[32:]).digest())
        start += size
    return good


def make_jar(dex, **others):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("classes.dex", dex)
        for name, data in others.items():
            z.writestr(name, data, zipfile.ZIP_DEFLATED)
    return out.getvalue()


class NotSeekable(io.RawIOBase):
    """앞으로 돌아가 고쳐 쓰지 못하는 파일. zipfile은 이때 CRC를 데이터 뒤에 적는다."""

    def __init__(self, out):
        self.out = out

    def writable(self):
        return True

    def write(self, data):
        return self.out.write(data)


def make_profile(*crcs, name=b"services.jar!classes2.dex"):
    """컴파일 프로필. 첫 구간(dex 목록)은 압축하지 않는다."""
    rows = b"".join(struct.pack("<IIIH", crc, 0, 0, len(name)) + name for crc in crcs)
    return b"pro\x00015\0" + struct.pack("<IIIII", 1, 0, 28, len(rows) + 2, 0) + struct.pack("<H", len(crcs)) + rows


class DexTest(unittest.TestCase):
    def test_every_dex_is_sealed(self):
        dex = bytearray(make_dex(b"first" * 9, b"second" * 7))
        self.assertEqual(checks_match(dex), [False, False])
        oneui.seal_dex(dex)
        self.assertEqual(checks_match(dex), [True, True])

    def test_zip_member_finds_both_kinds(self):
        """APK에는 압축한 파일도 있고, 그중 일부는 CRC를 데이터 뒤에 적는다."""
        text = b"rounded corner " * 40
        plain = make_jar(make_dex(b"code"), **{"res/a.xml": text})
        streamed = io.BytesIO()
        with zipfile.ZipFile(NotSeekable(streamed), "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("res/a.xml", text)
        for jar, name, data, method in ((plain, b"classes.dex", make_dex(b"code"), 0), (plain, b"res/a.xml", text, 8),
                                        (streamed.getvalue(), b"res/a.xml", text, 8)):
            with self.subTest(name=name, method=method):
                at, size, found, places = oneui.zip_member(jar, name)
                stored = jar[at:at + size]
                self.assertEqual((found, stored if method == 0 else zlib.decompress(stored, -15)), (method, data))
                self.assertEqual([jar[place:place + 4] for place in places], [struct.pack("<I", zlib.crc32(data))] * 2)
        with self.assertRaises(oneui.OneUiError):
            oneui.zip_member(plain, b"classes2.dex")

    def test_bits_are_replaced_in_place(self):
        """deflate 자료는 비트로 이어져 있다. 길이가 달라지면 뒤가 밀리고, 남는 자리를 넘으면 멈춘다."""
        def bits(data):
            return "".join(f"{byte:08b}"[::-1] for byte in data)  # 바이트마다 낮은 비트가 먼저다

        data = bytearray((0b0001_0110_1101_1010).to_bytes(2, "little"))
        self.assertEqual(bits(data), "0101101101101000")
        oneui.replace_bits(data, 3, "1101", "00110", "x")
        self.assertEqual(bits(data), "010" + "00110" + "10110100")  # 뒤가 한 비트 밀리고 마지막의 0 하나가 빠진다
        with self.assertRaises(oneui.OneUiError):
            oneui.replace_bits(data, 3, "1111", "0000", "x")
        with self.assertRaises((oneui.OneUiError, OverflowError)):
            oneui.replace_bits(bytearray(b"\xff\xff"), 0, "1", "11", "x")

    def test_changes_list_only_different_bytes(self):
        self.assertEqual(oneui.changes(b"abcdef", b"abXYeZ"), [(2, b"cd", b"XY"), (5, b"f", b"Z")])
        self.assertEqual(oneui.changes(b"\0same", b"\0same"), [])


class TextTest(unittest.TestCase):
    def test_mapping_declares_what_it_expands(self):
        text = "(typeattribute kept_202404)\n(expandtypeattribute (one_202404) true)\n(expandtypeattribute (two_202404) false)\n"
        self.assertEqual(oneui.complete_mapping(text), text + "(typeattribute one_202404)\n")

    def test_bootchecker_services_are_removed(self):
        text = ("on early-init\n    readahead /system\n\nservice bootchecker /system/bin/bootchecker\n    oneshot\n\n"
                "on property:init.svc.zygote=restarting\n    write /dev/x 1\n    restart bootchecker\n\n"
                "service bootchecker-bootc /system/bin/bootchecker --writebootc\n    oneshot\n\n"
                "on property:dev.bootcomplete=1\n    setprop dev.done 1\n    start bootchecker-bootc\n")
        out = oneui.without_bootchecker(text)
        self.assertNotIn("bootchecker", out)
        for kept in ("on early-init\n    readahead /system\n", "restarting\n    write /dev/x 1\n", "=1\n    setprop dev.done 1\n"):
            self.assertIn(kept, out)

    def test_skip_mount_covers_both_partitions(self):
        """이 파일이 없으면 init이 단말의 product_a·system_ext_a를 이미지 안의 폴더 위에 마운트한다."""
        rows = [line for line in (oneui.TEMPLATES / "skip_mount.cfg").read_text().splitlines() if not line.startswith("#")]
        self.assertTrue({"/product", "/system_ext", "/product/*", "/system_ext/*"} <= set(rows))
        self.assertTrue(all(line.startswith("/") for line in rows))

    def test_unavailable_features(self):
        """단말 vendor가 있다고 해도 이 펌웨어가 다루지 못하는 기능이다. 형식이 깨지면 SystemConfig가 파일을 통째로 무시한다."""
        tree = ElementTree.parse(oneui.TEMPLATES / "unavailable-features.xml").getroot()
        self.assertEqual((tree.tag, {node.tag for node in tree}), ("permissions", {"unavailable-feature"}))
        names = [node.get("name") for node in tree]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue({f"android.hardware.{name}" for name in ("telephony", "nfc", "nfc.any", "fingerprint", "uwb")} <= set(names))

    def test_omr_wait_is_removed(self):
        text = "on fs\n    wait /dev/block/by-name/omr\n    mount ext4 /dev/block/by-name/omr /omr\non property:a=1\n    start scs\non property:b=*\n"
        self.assertEqual(oneui.without_omr(text), "on property:a=1\n    start scs\non property:b=*\n")
        with self.assertRaises(oneui.OneUiError):
            oneui.without_omr("on boot\n    x\non property:a=1\n")

    def test_patch_tables(self):
        """고치는 바이트는 길이가 같고 서로 겹치지 않는다. 명령은 4바이트에 맞는다."""
        code = {id(rows) for rows in (oneui.VIBRATOR, oneui.KEYSTORE)} | {id(oneui.NATIVE[path]) for path in oneui.ABSENT}
        tables = [(rows, 4 if id(rows) in code else 1) for rows in oneui.NATIVE.values()]
        for rows, unit in (*tables, (oneui.PERMISSIVE, 4), (oneui.HEALTH, 2), (oneui.P2P_MAC, 2), (oneui.ON_IMAGE, 1), (oneui.CORNER, 1)):
            end = 0
            for offset, old, new in sorted(oneui.byte_edits(rows)):
                self.assertEqual((len(old) % unit, offset % unit, len(old)), (0, 0, len(new)))
                self.assertGreaterEqual(offset, end)
                self.assertNotEqual(old, new)
                end = offset + len(old)

    def test_ram_plus_texts(self):
        """메뉴의 글을 덧씌우는 오버레이: 두 언어에 같은 이름이 있고, 폰과 태블릿의 글이 같고, 고를 수 있는 크기와 맞는다."""
        folder = oneui.TEMPLATES / "ramplus"
        manifest = ET.parse(folder / "AndroidManifest.xml").getroot()
        android = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual([(o.get(android + "targetPackage"), o.get(android + "isStatic")) for o in manifest.findall("overlay")],
                         [("com.samsung.android.lool", "true")])  # 켜 주는 사람이 없어도 처음부터 켜져 있어야 한다
        words = [{node.get("name"): node.text for node in ET.parse(folder / f"res/{values}/strings.xml").getroot()} for values in ("values", "values-ko")]
        self.assertEqual(list(words[0]), list(words[1]))
        for texts in words:
            for name in ("restart_dialog_message", "turn_off_dialog_message", "turn_on_dialog_message", "selection_change_description_phone"):
                self.assertEqual(texts[f"ram_plus_{name}"], texts[f"ram_plus_{name.removesuffix('_phone')}_tablet"])
            self.assertRegex(texts["ram_plus_selection_change_description_tablet"], r"4 ?GB.*2 ?GB")

    def test_zygote_may_keep_the_merged_jars_open(self):
        """system_ext는 이미지 안의 폴더라, 열어 둔 jar의 진짜 경로가 /system/system_ext/framework/에서 시작한다. zygote는 허용
        목록에 없는 파일이 열려 있으면 멈춘다. 비교하는 길이는 코드에 박혀 있어 새 글자도 길이가 같아야 한다."""
        for path, rows in (("lib64", oneui.ZYGOTE64), ("lib", oneui.ZYGOTE32)):
            self.assertIs(oneui.NATIVE[f"/system/{path}/libandroid_runtime.so"], rows)
            (_, old, new), = oneui.byte_edits(rows)
            self.assertEqual(old, b"/system_ext/framework/\0")
            self.assertTrue(new.endswith(b"\0") and b"/system/system_ext/framework/any.jar".startswith(new[:-1]))
            self.assertFalse(b"/system/system_ext/app/any.jar".startswith(new[:-1]))

    def test_waits_for_missing_services_are_skipped(self):
        """단말 vendor에 없는 삼성 보안 서비스를 부르는 함수는 기다리지 않고 "없음"(0)을 돌려준다."""
        self.assertEqual({Path(path).name for path in oneui.ABSENT}, {"libvkmanager.so", "lib.engmode.samsung.so", "librtts_client.so"})
        for path in oneui.ABSENT:
            (_, _old, new), = oneui.byte_edits(oneui.NATIVE[path])
            self.assertEqual(struct.unpack("<II", new), (0xAA1F03E0, 0xD65F03C0))  # mov x0, xzr; ret

    def test_keystore_does_not_look_for_samsung_keymint(self):
        """단말에 없는 삼성 KeyMint 확장을 5초 기다리던 호출(bl)을 지운다. 결과가 든 자리를 비워 "없으면"의 길로 가게 한다."""
        new = {at: struct.unpack("<I", new[:4])[0] for at, _old, new in oneui.byte_edits(oneui.KEYSTORE)}
        self.assertEqual(new[0x1627FC], 0xF90017FF)  # str xzr, [sp, #0x28]

    def test_the_service_without_its_other_side_does_not_start(self):
        """PC 명령 서비스(SatsService)를 만드는 부분을 건너뛴다. 이 서비스는 우리가 끈 ddexe를 5초마다 끝없이 찾는다."""
        skip = {at: new for at, _old, new in oneui.byte_edits(oneui.HEALTH)}[0x239A50]
        self.assertEqual(struct.unpack("<HhH", skip), (0x0029, 0x1D, 0))  # goto/16 +0x1d(서비스 다음 줄); nop
        self.assertTrue(any("DR-daemon" in old and "disabled" in new for _path, old, new in oneui.TEXTS))

    def test_quick_share_reads_the_real_address(self):
        """퀵 셰어가 알리는 주소는 p2p0의 진짜 주소다. 새 코드의 갈림길은 모두 함수 안의 명령에 닿는다."""
        rows = {at: (old, new) for at, old, new in oneui.byte_edits(oneui.P2P_MAC)}
        code = struct.unpack("<24H", rows[0x26B038][1])
        branches = {at + struct.unpack("<h", struct.pack("<H", code[at + 1]))[0] for at in (0x06, 0x0C, 0x10)}
        self.assertEqual((branches, code[0x17]), ({0x17}, 0x000E))  # return-void
        self.assertEqual((code[0x14] & 0xFF, 0x14 + (code[0x14] >> 8)), (0x28, 0x48))  # goto 저장하는 자리(MacAddress.fromBytes)
        for at in (0x269F32, 0x26AA5A):  # 예전 값을 돌려주는 갈림길과, 예외를 받는 곳이 없는 부팅 때의 호출
            self.assertEqual(rows[at][1], bytes(len(rows[at][0])))

    def test_audio_mixes_as_much_as_the_hal_takes(self):
        """한 번에 섞는 양을 HAL이 받는 양(48kHz에서 256프레임)으로 맞춘다. 섞는 양은 HAL 양의 배수 중 이 시간을 넘는 가장 작은 것이다."""
        least = int(oneui.PROPS["persist.audio.normal_playback_period_ms"]) * 48000 // 1000
        self.assertTrue(0 < least <= 256)

    def test_radio_has_the_standard_name(self):
        """오디오 HAL의 FM 라디오 장치에는 연결 이름이 없다. 32·64비트의 세 라이브러리가 같은 표를 하나씩 갖고 있다."""
        paths = [path for path in oneui.NATIVE if "audio" in path]
        self.assertEqual(len(paths), 6)
        self.assertEqual({path.rsplit("/", 1)[1] for path in paths if "/lib64/" in path}, {path.rsplit("/", 1)[1] for path in paths if "/lib/" in path})
        for path in paths:
            self.assertEqual([(old, new) for _, old, new in oneui.byte_edits(oneui.NATIVE[path])], [(b"fm\0", b"\0\0\0")])

    def test_dolby_reads_the_file_from_the_firmware(self):
        """돌비 라이브러리에는 순정 vendor의 경로가 박혀 있다. 그 자리를 import_firmware.py가 넣는 파일의 경로로 바꾼다."""
        for lib in ("lib64", "lib"):
            (_, old, new), = oneui.byte_edits(oneui.NATIVE[f"/system/{lib}/libprofileparamstorage.so"])
            self.assertEqual(old, b"/vendor/etc/dolby/dax-default.xml\0")
            self.assertEqual("/vendor" + import_firmware.VENDOR_FILES[new[:-1].decode()], old[:-1].decode())

    def test_texts(self):
        """뺀 앱이 선언하던 신호를 받는 앱(퀵 셰어 등)이 멈추지 않게 하고, 없는 센서의 자동 밝기와 쓸모없는 통신 서비스를 끈다."""
        texts = {Path(path).name: (old, new) for path, old, new in oneui.TEXTS}
        self.assertEqual(len(texts), len(oneui.TEXTS))
        old, new = texts["services-platform-compat-config.xml"]
        self.assertEqual({**ElementTree.fromstring(old).attrib, "disabled": "true"}, ElementTree.fromstring(new).attrib)
        old, new = texts["floating_feature.xml"]
        self.assertEqual((old.replace("TRUE", "FALSE"), "AUTO_BRIGTNESS" in old), (new, True))
        old, new = texts["init.rilwificommon.rc"]
        self.assertEqual(new, old + "    disabled\n")
        old, new = texts["plat_property_contexts"]
        rows = dict(line.split() for line in new.split("\n") if line)
        self.assertEqual((new.startswith(old), rows["vendor.dolby."]), (True, "u:object_r:exported_default_prop:s0"))


class IdentityTest(unittest.TestCase):
    PROP = ("ro.product.product.brand=samsung\nro.product.product.device=tab\nro.product.product.manufacturer=samsung\n"
            "ro.product.product.model=SM-T1\n# ro.product.product.name=old\nro.product.product.name=tabxx\n"
            "ro.product.build.fingerprint=samsung/tabxx/tab:17/A=1/B:user/release-keys\n")

    def test_names_come_from_the_firmware(self):
        """순정은 vendor의 이름을 먼저 보므로, 단말의 vendor와 함께 켜면 단말 이름이 나온다. product의 값을 직접 정해 막는다."""
        self.assertEqual(oneui.identity(self.PROP), {
            "ro.product.brand": "samsung", "ro.product.device": "tab", "ro.product.manufacturer": "samsung",
            "ro.product.model": "SM-T1", "ro.product.name": "tabxx",
            "ro.build.fingerprint": "samsung/tabxx/tab:17/A=1/B:user/release-keys"})

    def test_missing_name_is_refused(self):
        for line in self.PROP.splitlines():
            if not line.startswith("#"):
                with self.subTest(line), self.assertRaises(oneui.OneUiError):
                    oneui.identity(self.PROP.replace(line + "\n", ""))


class CscTest(unittest.TestCase):
    CUSTOMER = ("<?xml version='1.0' encoding='UTF-8'?>\n<CustomerData><GeneralInfo><Country>KOREA</Country>"
                "<CountryISO>KR</CountryISO><SalesCode>{}</SalesCode></GeneralInfo></CustomerData>")

    def csc(self, code="KOO", customer=None):
        files = {"/prism/etc/sales_code.dat": f"{code}\n",
                 "/optics/configs/carriers/KOO/conf/customer.xml": self.CUSTOMER.format("KOO") if customer is None else customer}
        return oneui.csc(mock.Mock(read=lambda path: files[path].encode()))

    def test_values_come_from_the_firmware(self):
        """삼성의 scs가 부팅 때 정하는 값과 같아야 한다. 다르면 scs가 첫 단계에서 멈춰 나머지 지역 설정을 하지 않는다."""
        self.assertEqual(self.csc(), {"ro.csc.sales_code": "KOO", "ro.csc.country_code": "KOREA", "ro.csc.countryiso_code": "KR"})

    def test_mismatch_is_refused(self):
        for case in ({"code": ""}, {"code": "../KOO"}, {"customer": self.CUSTOMER.format("XYZ")},
                     {"customer": self.CUSTOMER.format("KOO").replace("<CountryISO>KR</CountryISO>", "")}):
            with self.subTest(case), self.assertRaises(oneui.OneUiError):
                self.csc(**case)


def run_sh(script, fakes, **env):
    return subprocess.run([SH, "-c", fakes + script], capture_output=True, text=True, timeout=20,
                          env={"PATH": "/usr/bin:/bin", **env})


@unittest.skipIf(SH is None, "sh 없음")
class PowerTest(unittest.TestCase):
    """templates/oneui/npay-power: 화면에 보이는 앱을 빠른 코어로 그리게 한다."""

    TABLE = """<PowerCmdTable>
    <CMD name="PERF_RES_SCHED_UCLAMP_MIN_FG" id="0x01408100">
        <Entry path="/dev/cpuctl/foreground/cpu.uclamp.min"></Entry>
        <DefaultValue>0</DefaultValue>
    </CMD>
    <CMD name="PERF_RES_SCHED_UCLAMP_MIN_TA" id="0x01408300">
        <Entry path="/dev/cpuctl/top-app/cpu.uclamp.min"></Entry>
        <MinValue>0</MinValue>
        <DefaultValue>0</DefaultValue>
    </CMD>
    <CMD name="PERF_RES_SCHED_UCLAMP_MIN_RT" id="0x01408400">
        <DefaultValue>0</DefaultValue>
    </CMD>
</PowerCmdTable>
"""
    FAKES = "".join(f'{name}() {{ echo "{name} $*" >> "$D/log"; }}\n' for name in ("chcon", "mount", "umount"))

    def run_step(self, table, step="", fakes=""):
        """(남긴 명령들, 고친 표나 None)"""
        with tempfile.TemporaryDirectory() as tmp:
            stock, copy, log = Path(tmp) / "table.xml", Path(tmp) / "copy.xml", Path(tmp) / "log"
            stock.write_text(table)
            if step:
                copy.write_text(table)
            script = (oneui.TEMPLATES / "npay-power").read_text(encoding="utf-8")
            for path, real in (("/vendor/etc/powercontable.xml", stock), ("/dev/npay-power.xml", copy)):
                self.assertEqual(script.count(path), 1)
                script = script.replace(path, str(real))
            result = run_sh(f"set -- {step}\n" + script, self.FAKES + fakes, D=tmp)
            self.assertEqual((result.returncode, result.stderr, stock.read_text()), (0, "", table))
            commands = log.read_text().replace(str(stock), "TABLE").replace(str(copy), "COPY").splitlines() if log.exists() else []
            return commands, copy.read_text() if copy.exists() else None

    def test_only_the_app_on_the_screen(self):
        """화면에 보이는 앱(top-app)의 값만 바꾼다. 순정 속도 서비스가 앱을 열 때마다 이 값으로 되돌리고, 켜질 때도 한 번 쓴다."""
        commands, copy = self.run_step(self.TABLE)
        self.assertEqual(commands, ["chcon u:object_r:vendor_configs_file:s0 COPY", "mount -o bind COPY TABLE"])
        before, after = (ElementTree.fromstring(text).findall("CMD") for text in (self.TABLE, copy))
        self.assertEqual([[(node.tag, node.text) for node in cmd if node.tag != "Entry"] for cmd in after],
                         [[("DefaultValue", "0")], [("MinValue", "0"), ("DefaultValue", "60"), ("InitWrite", "1")], [("DefaultValue", "0")]])
        self.assertEqual([cmd.attrib for cmd in after], [cmd.attrib for cmd in before])

    def test_other_tables_are_left_alone(self):
        """표의 모양이 다르거나 vendor가 이미 다른 값을 정했으면 손대지 않는다."""
        for table in (self.TABLE.replace("MIN_TA", "MIN_XX"), self.TABLE.replace("<DefaultValue>0<", "<DefaultValue>25<")):
            with self.subTest(table[-300:]):
                self.assertEqual(self.run_step(table)[0], [])

    def test_a_broken_copy_does_not_cover(self):
        """표를 끝까지 고치지 못했으면 덮지 않는다. 잘린 표를 덮으면 순정 속도 서비스가 아무 값도 읽지 못한다."""
        self.assertEqual(self.run_step(self.TABLE, fakes='sed() { echo "<PowerCmdTable>"; return 1; }\n')[0], [])

    def test_the_cover_goes_away_after_the_boot(self):
        """서비스가 표를 읽은 뒤에는 덮은 것을 걷는다. 남겨 두면 앱에게 고친 시스템으로 보인다."""
        self.assertEqual(self.run_step(self.TABLE, "done"), (["umount TABLE"], None))

    def test_order(self):
        """속도 서비스는 boot 때 class hal로 켜지므로 그 전에 끝나야 한다. exec는 끝날 때까지 init이 기다린다."""
        rc = (oneui.TEMPLATES / "npay-power.rc").read_text()
        script = "u:r:npay_boot:s0 root root -- /system/bin/sh /system/bin/npay-power"
        self.assertIn(f"on early-boot\n    exec {script}\n", rc)
        self.assertIn(f"on property:sys.boot_completed=1\n    exec_background {script} done\n", rc)


@unittest.skipIf(SH is None, "sh 없음")
class RamPlusTest(unittest.TestCase):
    """templates/oneui/npay-ramplus: 삼성의 램플러스 메뉴로 압축 메모리(zram)의 크기를 정한다."""

    FAKES = """
settings() {
    case "$1" in
        get) cat "$D/$3" 2>/dev/null || echo null ;;
        put) echo "$4" > "$D/$3" ;;
    esac
}
getprop() { cat "$D/prop.$1" 2>/dev/null; }
setprop() { echo "$2" > "$D/prop.$1"; }
swapoff() { echo "swapoff $1" >> "$D/log"; [ ! -e "$D/busy" ]; }
mkswap() { echo "mkswap $1 $(cat "$D/zram/disksize")" >> "$D/log"; [ "$(cat "$D/zram/disksize")" != "$BAD" ]; }
swapon() { echo "swapon $1" >> "$D/log"; }
"""
    GB2, GB4 = "2147483648", "4294967296"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "zram").mkdir()
        self.write("zram/disksize", self.GB4)  # init이 먼저 켜 둔 크기
        self.write("prop." + self.PROP, "4096")

    PROP = "persist.sys.zram.npay_total_size"

    def write(self, name, value):
        (self.dir / name).write_text(value + "\n")

    def read(self, name):
        path = self.dir / name
        return path.read_text().strip() if path.exists() else None

    def run_step(self, step, bad=""):
        """step을 돌리고 그사이에 한 스왑 명령들을 돌려준다."""
        (self.dir / "log").unlink(missing_ok=True)
        script = (oneui.TEMPLATES / "npay-ramplus").read_text(encoding="utf-8").replace("/sys/block/zram0", str(self.dir / "zram"))
        result = run_sh(f"set -- {step}\n" + script, self.FAKES, D=str(self.dir), BAD=bad)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return (self.read("log") or "").splitlines()

    def resized(self, size):
        return ["swapoff /dev/block/zram0", f"mkswap /dev/block/zram0 {size}", "swapon /dev/block/zram0"]

    def test_first_boot_uses_the_default(self):
        """설정에 아직 아무것도 없는 첫 부팅: init이 만든 4GB를 그대로 쓰고, 메뉴에 고를 크기를 채운다."""
        self.assertEqual(self.run_step("early"), [])
        self.assertEqual(self.run_step("menu"), [])
        self.assertEqual((self.read("ram_expand_size_list"), self.read("ram_expand_size")), ("2,4", "4096"))

    def test_choice_is_used_after_the_restart(self):
        """메뉴는 고르자마자 단말을 다시 켠다. 꺼지기 전에 값을 적어 두면 다음 부팅에서 앱이 뜨기 전에 그 크기로 바꾼다."""
        self.run_step("early"), self.run_step("menu")
        self.write("ram_expand_size", "2048")
        self.assertEqual(self.run_step("save"), [])
        self.assertEqual(self.read("prop." + self.PROP), "2048")
        self.assertEqual(self.run_step("early"), self.resized(self.GB2))  # 다시 켜졌다
        self.assertEqual((self.read("zram/reset"), self.read("zram/comp_algorithm"), self.read("zram/disksize")), ("1", "lz4", self.GB2))
        self.assertEqual(self.run_step("menu"), [])
        self.assertEqual(self.read("ram_expand_size"), "2048")

    def test_choice_that_was_not_saved_is_used_after_boot(self):
        """꺼지면서 값을 적지 못했으면(전원이 갑자기 끊김) 부팅이 끝난 뒤에 맞춘다."""
        self.run_step("early"), self.run_step("menu")
        self.write("ram_expand_size", "2048")
        self.assertEqual(self.run_step("menu"), self.resized(self.GB2))
        self.assertEqual(self.read("prop." + self.PROP), "2048")

    def test_off_means_about_the_stock_size(self):
        """끄면 순정(메모리의 55%)과 비슷한 2GB다. 메뉴에는 끈 것으로 남는다."""
        self.run_step("early"), self.run_step("menu")
        self.write("ram_expand_size", "0")
        self.assertEqual(self.run_step("save"), [])
        self.assertEqual(self.read("prop." + self.PROP), "2048")
        self.assertEqual(self.run_step("early"), self.resized(self.GB2))
        self.assertEqual(self.run_step("menu"), [])
        self.assertEqual(self.read("ram_expand_size"), "0")

    def test_swap_survives_a_failure(self):
        """크기를 바꾸지 못하면 쓰던 크기로 다시 켠다. 스왑이 꺼진 채로 남으면 앱이 계속 닫힌다."""
        self.write("prop." + self.PROP, "2048")
        self.assertEqual(self.run_step("early", bad=self.GB2), self.resized(self.GB2)[:2] + self.resized(self.GB4)[1:])
        self.assertEqual(self.read("zram/disksize"), self.GB4)
        self.write("busy", "")  # 메모리가 모자라 비울 수 없으면 켜진 그대로 둔다
        (self.dir / "zram/reset").unlink()
        self.assertEqual(self.run_step("early"), ["swapoff /dev/block/zram0"])
        self.assertEqual((self.read("zram/reset"), self.read("zram/disksize")), (None, self.GB4))

    def test_choices_of_an_older_version_become_4_gb(self):
        """6GB와 8GB를 고를 수 있던 버전에서 올라오면, 켜질 때는 init이 만든 4GB를 그대로 쓰고 메뉴의 값도 4GB로 바꾼다."""
        for size in ("6144", "8192"):
            with self.subTest(size):
                self.write("prop." + self.PROP, size)
                self.write("ram_expand_size", size)
                self.assertEqual(self.run_step("early"), [])
                self.assertEqual(self.run_step("menu"), [])
                self.assertEqual((self.read("ram_expand_size"), self.read("prop." + self.PROP)), ("4096", "4096"))

    def test_strange_values_are_ignored(self):
        self.run_step("early"), self.run_step("menu")
        for value in ("null", "", "1000", "3072", "16384", "cmd: Failure calling service settings"):
            with self.subTest(value):
                self.write("ram_expand_size", value)
                self.assertEqual(self.run_step("save"), [])
                self.assertEqual(self.read("prop." + self.PROP), "4096")

    def test_menu_values_are_what_lmkd_reads(self):
        """lmkd는 같은 속성으로 앱을 닫을 때를 정한다. 스크립트, 기본값, lmkd의 글자가 같은 이름이어야 한다."""
        script = (oneui.TEMPLATES / "npay-ramplus").read_text(encoding="utf-8")
        self.assertIn(f"\nPROP={self.PROP} ", script)
        self.assertEqual(oneui.PROPS[self.PROP], "4096")
        (_, old, new), = oneui.byte_edits(oneui.NATIVE["/system/bin/lmkd"])
        self.assertEqual(b"persist.sys.zram." + new, self.PROP.encode())
        self.assertEqual(old, b"ram_expand_size")
        self.assertNotIn("persist.sys.zram.ram_expand_size", oneui.PROPS)

    def test_init_starts_with_the_default_size(self):
        """init은 zram을 4096MB에 이 속성의 값을 더한 크기로 만든다. 메뉴가 고치는 속성이 아니라 늘 0인 속성을 읽게 한다."""
        (_, old, new), = oneui.byte_edits(oneui.NATIVE["/system/bin/init"])
        self.assertEqual(old, b"ram_expand_size")
        self.assertEqual(oneui.PROPS["persist.sys.zram." + new.decode()], "0")
        self.assertNotIn(new.decode(), (oneui.TEMPLATES / "npay-ramplus").read_text(encoding="utf-8"))


@unittest.skipIf(SH is None, "sh 없음")
class DexoptTest(unittest.TestCase):
    """templates/oneui/npay-dexopt: 한 시간 넘게 아무도 쓰지 않을 때만 자주 쓰는 앱을 컴파일하고, 쓰기 시작하면 멈춘다."""

    # 그 순간의 (마지막으로 만진 때, 소리나 영상의 상태). power와 media_session이 알린다
    IDLE, TOUCHED, PLAYING = "50 PAUSED(2)", "90 PAUSED(2)", "50 PLAYING(3)"
    # sleep 한 번에 tick 파일이 하나씩 지나간다. 컴파일은 LENGTH번 지나면 끝난다. 진짜로 기다리는 자리는 env sleep이다
    FAKES = """
sleep() {
    if [ "$!" != "$SEEN" ]; then while [ ! -e "$D/job" ]; do env sleep 0.01; done; SEEN=$!; fi
    N=$(($(cat "$D/n") + 1))
    [ "$N" -le "$LAST" ] || { touch "$D/over"; exit 0; }
    read -r UP REST < "$D/tick.$N"
    echo "$UP.50 1.00" > "$D/uptime"
    echo "$N" > "$D/n.new"; mv "$D/n.new" "$D/n"
    [ ! -e "$D/job" ] || [ "$N" -lt "$(cat "$D/job")" ] || ended
}
ended() { while [ -e "$D/job" ]; do env sleep 0.01; done; env sleep 0.05; }
dumpsys() {
    read -r UP TOUCH MEDIA < "$D/tick.$(cat "$D/n")"
    case $1 in
        power) [ "$TOUCH" = none ] || echo " mLastUserActivityTime(excludingAttention)=$TOUCH"; echo " mLastWakeTime=$UP ($UP ms ago)" ;;
        media_session) echo "      state=PlaybackState {state=$MEDIA, position=$UP, buffered position=0}" ;;
    esac
}
cmd() {
    case "$*" in
        "package bg-dexopt-job --cancel") touch "$D/cancel"; ended ;;
        "package bg-dexopt-job")
            N=$(cat "$D/n"); read -r UP REST < "$D/tick.$N"; WHY=finished
            echo $((N + LENGTH)) > "$D/job.new"; mv "$D/job.new" "$D/job"
            while [ ! -e "$D/over" ] && [ "$(cat "$D/n")" -lt $((N + LENGTH)) ]; do
                if [ -e "$D/cancel" ]; then WHY=cancelled; break; fi
                env sleep 0.01
            done
            echo "$UP $WHY" >> "$D/runs"
            rm -f "$D/cancel" "$D/job" ;;
    esac
}
"""

    def runs(self, *clock, length=2):
        """clock은 (켜진 뒤 지난 초, 그 순간의 상태)들. 컴파일을 시작한 때와 끝난 까닭들을 돌려준다."""
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for i, (second, state) in enumerate(clock, 1):
                (folder / f"tick.{i}").write_text(f"{second} {state}\n")
            (folder / "n").write_text("0\n")
            script = (oneui.TEMPLATES / "npay-dexopt").read_text(encoding="utf-8").replace("/proc/uptime", str(folder / "uptime"))
            result = run_sh(script, self.FAKES, D=name, LENGTH=str(length), LAST=str(len(clock)))
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            runs = folder / "runs"
            return [(int(second), why) for second, why in map(str.split, runs.read_text().splitlines())] if runs.exists() else []

    def test_only_after_an_hour_without_anybody(self):
        """화면이 켜져 있어도 된다. 벽에 걸어 둔 앱은 화면을 끄지 않는다."""
        clock = [(100, self.TOUCHED), (200, self.IDLE), (2000, self.IDLE), (3790, self.IDLE), (3810, self.IDLE), (3812, self.IDLE),
                 (3814, self.IDLE), (3816, self.IDLE)]
        self.assertEqual(self.runs(*clock), [(3810, "finished")])
        self.assertEqual(self.runs(*clock[:4]), [])

    def test_a_touch_starts_the_hour_again(self):
        self.assertEqual(self.runs((100, self.IDLE), (3000, self.IDLE), (3100, self.TOUCHED), (3900, self.TOUCHED)), [])

    def test_it_stops_when_somebody_comes_back(self):
        """한 번만 만져도 멈추고, 다시 한 시간을 쉬어야 이어서 한다."""
        clock = [(0, self.IDLE), (3600, self.IDLE), (3602, self.IDLE), (3604, self.TOUCHED), (3620, self.TOUCHED),
                 (7200, self.TOUCHED), (7230, self.TOUCHED), (7232, self.TOUCHED), (7234, self.TOUCHED)]
        self.assertEqual(self.runs(*clock, length=9), [(3600, "cancelled"), (7230, "finished")])

    def test_not_while_something_plays(self):
        """영상은 만지지 않고 본다. 끝난 뒤부터 한 시간을 세고, 컴파일하는 동안 틀어도 멈춘다."""
        watching = [(0, self.PLAYING), (3600, self.PLAYING), (7000, self.PLAYING), (7100, self.IDLE), (10600, self.IDLE)]
        self.assertEqual(self.runs(*watching), [])
        self.assertEqual(self.runs(*watching, (10710, self.IDLE), (10712, self.IDLE), (10714, self.PLAYING), (10716, self.PLAYING), length=9),
                         [(10710, "cancelled")])

    def test_not_when_the_last_touch_is_unknown(self):
        self.assertEqual(self.runs(*((second, "none PAUSED(2)") for second in (0, 3700, 7400))), [])

    def test_once_a_day_while_nobody_comes(self):
        rest = [(3602, self.IDLE), (3604, self.IDLE), (3606, self.IDLE)]
        self.assertEqual(self.runs((0, self.IDLE), (3600, self.IDLE), *rest, (80000, self.IDLE)), [(3600, "finished")])
        self.assertEqual(self.runs((0, self.IDLE), (3600, self.IDLE), *rest, (90010, self.IDLE), (90012, self.IDLE), (90014, self.IDLE)),
                         [(3600, "finished"), (90010, "finished")])


class RcTest(unittest.TestCase):
    """templates/oneui/*.rc: init이 띄우는 것이 이미지에 있고, 이름이 서로 맞는가."""

    def test_services(self):
        started, services = set(), {}
        for path, name in oneui.FILES.items():
            if not name.endswith(".rc"):
                continue
            self.assertEqual(path, f"/system/etc/init/{name}")
            for line in (oneui.TEMPLATES / name).read_text(encoding="utf-8").splitlines():
                words = line.split()
                if words[:1] == ["service"]:
                    services[words[1]] = words[2:]
                elif words[:1] == ["start"]:
                    started.add(words[1])
                if "/system/bin/sh" in words:
                    script = words[words.index("/system/bin/sh") + 1]
                    self.assertIn(script, oneui.FILES)
                    self.assertTrue((oneui.TEMPLATES / oneui.FILES[script]).read_bytes().startswith(b"#!/system/bin/sh\n"))
        self.assertEqual(started, set(services))

    def test_the_overlay_is_allowed(self):
        """허용 목록에 없는 시스템 앱은 삼성의 패키지 관리자가 건너뛴다(2026-12-24 단말의 부팅 기록). 오버레이도 마찬가지다."""
        package = re.search(r'package="([^"]+)"', (oneui.TEMPLATES / "ramplus/AndroidManifest.xml").read_text(encoding="utf-8"))[1]
        listed = (oneui.TEMPLATES / oneui.FILES["/system/etc/sysconfig/npay-ramplus.xml"]).read_text(encoding="utf-8")
        self.assertIn(f'<allowed-system-preload package="{package}" />', listed)

    def test_size_is_set_before_apps_start(self):
        """zram은 비어 있을 때만 크기를 바꿀 수 있다. 순정 vendor가 post-fs-data에서 켠 바로 뒤, 아직 비어 있을 때 한다."""
        text = (oneui.TEMPLATES / "npay-ramplus.rc").read_text(encoding="utf-8")
        self.assertIn("on post-fs-data\n    exec u:r:npay_boot:s0 root root -- /system/bin/sh /system/bin/npay-ramplus early\n", text)
        self.assertIn("on property:sys.shutdown.requested=*\n    start npay-ramplus-save\n", text)


def make_ogg(first=b"\0", modes=(0, 1)):
    """짧은 블록 256, 긴 블록 2048인 48kHz 2채널 파일의 뼈대. 소리의 내용은 풀 수 없지만 페이지와 머리말은 진짜와 같다."""
    head = b"\x01vorbis" + struct.pack("<IBIiiiBB", 0, 2, 48000, 0, 0, 0, 0xB8, 1)
    bits = len(modes) - 1 | sum(mode << 6 + 41 * i for i, mode in enumerate(modes)) | 1 << 6 + 41 * len(modes)
    setup = b"\x03vorbis" + b"\x05vorbis" + (bits << 3 | 5).to_bytes(12, "little")
    out = b""
    for i, (flag, end, packets) in enumerate(((2, 0, [head]), (0, 0, [setup]), (0, 128, [first, b"\4one"]), (4, 700, [b"\6two"]))):
        page = bytearray(b"OggS\0" + struct.pack("<BqIIIB", flag, end, 7, i, 0, len(packets)) + bytes(map(len, packets)) + b"".join(packets))
        page[22:26] = struct.pack("<I", ogg_lead.checksum(page))
        out += page
    return out


class LeadTest(unittest.TestCase):
    """짧은 소리 앞의 무음."""

    def test_silence_comes_first_and_the_sound_stays(self):
        before, after = (list(ogg_lead.pages(data)) for data in (make_ogg(), ogg_lead.lead(make_ogg(), 45)))
        self.assertEqual(after[:2], before[:2])
        added = 17  # 48kHz에서 조각 하나는 128개(2.7ms)다. 45ms보다 짧지 않은 가장 적은 수
        self.assertEqual(after[2][3:], (b"\1" * added + before[2][3], bytes(added) + before[2][4]))
        self.assertEqual(after[3][3:], before[3][3:])
        self.assertEqual([page[1] for page in after], [0, 0, 128 + added * 128, 700 + added * 128])

    def test_refuses_what_would_not_fit(self):
        broken = bytearray(make_ogg())
        broken[-1] ^= 1
        for name, data in (("소리 파일이 아님", b"RIFF" + bytes(60)), ("깨진 파일", bytes(broken)), ("긴 블록으로 시작함", make_ogg(first=b"\6")),
                           ("블록이 한 가지뿐임", make_ogg(modes=(1,)))):
            with self.subTest(name), self.assertRaises(ValueError):
                ogg_lead.lead(data, 45)


class AdaptTest(unittest.TestCase):
    """작은 이미지에 adapt를 통째로 돌린다."""

    MAPPING = "(typeattribute base_{0})\n(expandtypeattribute (extra_{0}) true)\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.image = Path(self.tmp.name) / "system.img"
        dex = bytearray(make_dex(b"health code", b"other code"))
        oneui.seal_dex(dex)
        self.jar = make_jar(bytes(dex))
        self.at = self.jar.index(b"health code")
        crc = zlib.crc32(dex)
        apk = io.BytesIO()
        with zipfile.ZipFile(apk, "w") as z:
            z.writestr("resources.arsc", b"corner=off")
            z.writestr("res/corner.xml", b"r=8dp", zipfile.ZIP_DEFLATED)  # 짧은 글은 글자마다 8비트인 고정 부호로 압축된다
        self.files = {
            "/system/etc/audio_effects.xml": b"<effects/>",
            **{path: make_ogg() for path in oneui.SOUNDS},
            "/system/etc/init/bootchecker.rc": b"service bootchecker /system/bin/bootchecker\n    oneshot\n\non boot\n    setprop a 1\n",
            oneui.PRISM: b"on fs\n    wait /dev/block/by-name/omr\non property:a=1\n    start scs\n",
            "/system/system_ext/etc/selinux/mapping/202404.cil": self.MAPPING.format("202404").encode(),
            "/system/system_ext/etc/selinux/mapping/202404.compat.cil": b";; empty\n",
            "/system/system_ext/etc/selinux/mapping/202604.cil": self.MAPPING.format("202604").encode(),
            "/system/bin/native": b"\0" * 5000 + b"OLD!" + b"\0" * 5000,
            "/system/bin/init": b"init enforcing size",
            oneui.KNOXGUARD: b"apk",
            oneui.SYSTEMUI: apk.getvalue(),
            **{path: f"<before/>{old}<after/>".encode() for path, old, _new in oneui.TEXTS},
            oneui.SERVICES: self.jar,
            oneui.SERVICES + ".prof": make_profile(crc, crc),
            oneui.SEMWIFI: self.jar,
            oneui.SEMWIFI + ".prof": make_profile(crc),
        }
        for name, value in {"NATIVE": {"/system/bin/native": [(5000, b"OLD!".hex(), b"NEW!".hex())],
                                       "/system/bin/init": [(15, b"size".hex(), b"SIZE".hex())]},
                            "PERMISSIVE": [(5, b"enforcing".hex(), b"logs only".hex())], "ON_IMAGE": [(0, b"init".hex(), b"INIT".hex())],
                            "HEALTH": [(self.at, b"health".hex(), b"HEALTH".hex())],
                            "P2P_MAC": [(self.at, b"health".hex(), b"wifi11".hex())],
                            "CORNER": [(apk.getvalue().index(b"off"), b"off".hex(), b"on!".hex())],
                            "CORNER_IMAGES": (b"res/corner.xml",), "CORNER_SIZE": (3 + 2 * 8, "01101000", "01101001")}.items():
            patcher = mock.patch.object(oneui, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self):
        root = Node(0o040755, 0, 0, {"selinux": LABEL})
        for path, data in self.files.items():
            node = root
            *folders, name = path.encode().strip(b"/").split(b"/")
            for part in folders:
                node = node.children.setdefault(part, Node(0o040755, 0, 0, {"selinux": LABEL}))
            node.children[name] = Node(0o100755 if b"bin" in folders else 0o100644, 0, 2000 if b"bin" in folders else 0,
                                       {"selinux": b"u:object_r:some_exec:s0\0"}, data, len(data))
        for *folders, name in (("system", "system_ext", "etc", "init"), ("system", "etc", "permissions"),
                               ("system", "etc", "sysconfig")):  # 비어 있는 폴더
            node = root
            for part in folders:
                node = node.children[part.encode()]
            node.children[name.encode()] = Node(0o040755, 0, 0, {"selinux": LABEL})
        write_image(root, self.image, 1 << 20)

    def adapt(self, **options):
        with Ext4Image(self.image) as fs:
            w = build_rom.ImageWriter(fs)
            oneui.adapt(w, **options)
            fs.check()
            return w.embedded, {path: fs.read(path) for path in w.embedded}, {path: fs.stat(path) for path in w.embedded}

    def test_adapt(self):
        self.write()
        embedded, files, stats = self.adapt()
        self.assertEqual({path: hashlib.sha256(data).hexdigest() for path, data in files.items()}, embedded)
        self.assertEqual(files["/system/etc/audio_effects_sec.xml"], b"<effects/>")
        self.assertEqual({files[path] for path in oneui.SOUNDS}, {ogg_lead.lead(make_ogg(), oneui.AMP_START)})
        for path, source in oneui.FILES.items():
            self.assertEqual(files[path], (oneui.TEMPLATES / source).read_bytes())
            self.assertEqual(stats[path]["mode"], 0o755 if path.startswith("/system/bin/") else 0o644)
        for path, _old, new in oneui.TEXTS:
            self.assertEqual(files[path].decode(), f"<before/>{new}<after/>")
        with zipfile.ZipFile(io.BytesIO(files[oneui.SYSTEMUI])) as z:  # CRC도 여기서 확인된다
            self.assertEqual((z.read("resources.arsc"), z.read("res/corner.xml")), (b"corner=on!", b"r=9dp"))
        self.assertEqual(len(files[oneui.SYSTEMUI]), len(self.files[oneui.SYSTEMUI]))
        self.assertEqual(files[oneui.PRISM], b"on property:a=1\n    start scs\n")
        self.assertIn(b"(typeattribute extra_202404)\n", files["/system/system_ext/etc/selinux/mapping/202404.cil"])
        self.assertEqual([p for p in files if "202604" in p or p.endswith(".compat.cil")], [])  # 고치지 않는다
        self.assertEqual(files["/system/bin/init"], b"init enforcing SIZE")
        self.assertEqual(files["/system/bin/native"], b"\0" * 5000 + b"NEW!" + b"\0" * 5000)
        self.assertEqual((stats["/system/bin/native"]["mode"], stats["/system/bin/native"]["gid"],
                          stats["/system/bin/native"]["context"]), (0o755, 2000, b"u:object_r:some_exec:s0\0"))
        self.assertNotIn(b"bootchecker", files[oneui.BOOTCHECKER])
        for path, code, count in ((oneui.SERVICES, b"HEALTH code", 2), (oneui.SEMWIFI, b"wifi11 code", 1)):
            with zipfile.ZipFile(io.BytesIO(files[path])) as z:
                dex = z.read("classes.dex")  # zip의 CRC도 여기서 확인된다
            self.assertIn(code, dex)
            self.assertEqual(checks_match(dex), [True, True])
            self.assertEqual(files[path + ".prof"], make_profile(*[zlib.crc32(dex)] * count))

    def test_init_has_extra_changes_only_when_asked(self):
        """늘 고치는 것에 진단용과 무선 업데이트용을 더할 수 있다. 함께 켜면 모두 들어가야 한다."""
        for permissive, ota, expected in ((True, False, b"init logs only SIZE"), (False, True, b"INIT enforcing SIZE"), (True, True, b"INIT logs only SIZE")):
            with self.subTest(expected):
                self.image.unlink(missing_ok=True)
                self.write()
                self.assertEqual(self.adapt(permissive=permissive, ota=ota)[1]["/system/bin/init"], expected)

    def test_other_firmware_is_refused(self):
        """바이트, 정책, 프로필이 아는 것과 다르면 멈춘다."""
        for path, data in (("/system/bin/native", b"\0" * 9000), *((path, make_jar(make_dex(b"another version"))) for path in (oneui.SERVICES, oneui.SEMWIFI)),
                           (oneui.SERVICES + ".prof", make_profile(1)), (oneui.BOOTCHECKER, b"on boot\n    setprop a 1\n"),
                           (oneui.SYSTEMUI, self.files[oneui.SYSTEMUI].replace(b"off", b"yes")),
                           *((path, b"<before/><after/>") for path, _old, _new in oneui.TEXTS),
                           *((path, (old * 2).encode()) for path, old, _new in oneui.TEXTS),
                           ("/system/system_ext/etc/selinux/mapping/202404.cil", b"(typeattribute base_202404)\n")):
            with self.subTest(path=path), mock.patch.dict(self.files, {path: data}):
                self.image.unlink(missing_ok=True)
                self.write()
                with self.assertRaises((oneui.OneUiError, Ext4Error)):
                    self.adapt()

    def test_knoxguard_is_required(self):
        """이 앱이 없으면 system_server가 부팅마다 암호를 넣을 곳도 없는 잠금 화면을 띄운다."""
        del self.files[oneui.KNOXGUARD]
        self.write()
        with self.assertRaisesRegex(Ext4Error, "KnoxGuard"):
            self.adapt()


if __name__ == "__main__":
    unittest.main()
