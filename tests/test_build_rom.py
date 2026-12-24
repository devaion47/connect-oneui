"""app/scripts/build_rom.py, compile_ours.py, make_release.py의 호스트 테스트."""
import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "scripts"))
sys.path.insert(0, str(ROOT))
import build_rom  # noqa: E402
import compile_ours  # noqa: E402
import make_release  # noqa: E402
import oneui  # noqa: E402
from ext4_writer import Node, write_image  # noqa: E402
from ext4img import Ext4Image  # noqa: E402
from app.i18n import set_language  # noqa: E402

class TemplateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        set_language("en")

    def test_windows_line_endings_stop_the_build(self):
        """git이 줄바꿈을 CRLF로 바꾼 셸 스크립트는 단말에서 돌지 않는다. 이미지를 만들기 전에 멈춘다."""
        with tempfile.TemporaryDirectory() as folder, patch.object(build_rom, "TEMPLATES", Path(folder)):
            (Path(folder) / "npay-ota").write_bytes(b"#!/system/bin/sh\n")
            (Path(folder) / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0")
            self.assertEqual(list(build_rom.template_digests()), ["icon.png", "npay-ota"])
            (Path(folder) / "npay-ota").write_bytes(b"#!/system/bin/sh\r\n")
            with self.assertRaisesRegex(ValueError, "npay-ota"):
                build_rom.template_digests()

    def test_defaults_scripts(self):
        """스크립트마다 쓰는 값만 들어가고, sh에서 따옴표 없이 읽힌다."""
        scripts = build_rom.defaults_scripts("abc123")
        self.assertEqual(sorted(scripts), ["/system/bin/npay-adb", "/system/bin/npay-defaults", "/system/bin/npay-usb"])
        for path, data in scripts.items():
            text = data.decode()
            self.assertNotRegex(text, r"\{\{|\{%")
            values = dict(line.split("=", 1) for line in text.splitlines() if line.startswith("NPAY_"))
            wanted = {"NPAY_BUILD": "abc123", "NPAY_ADB": "off", "NPAY_SCREEN_TIMEOUT": "2147483647"} if path.endswith("npay-defaults") else {}
            self.assertEqual(values, wanted, path)
        # 점검 앱은 빌드마다 한 번 일반 앱으로 설치해, 사용자가 지울 수 있다.
        self.assertIn(f"pm install -r -g {build_rom.HWTEST_APK}", scripts["/system/bin/npay-defaults"].decode())
        self.assertTrue(build_rom.HWTEST_APK.startswith("/system/etc/"))

    def test_missing_value_is_an_error(self):
        from jinja2 import UndefinedError
        with self.assertRaises(UndefinedError):
            build_rom.render("boot/npay-defaults.j2", adb="always")

    def test_policy_and_its_hash(self):
        """우리 규칙을 플랫폼 정책 끝에 더하고 해시를 맞춘다. 부팅 기록이 읽는 것의 규칙은 진단용 빌드에만 더한다."""
        at = build_rom.SELINUX
        mapping, bootlog = b"(mapping)\n", (build_rom.TEMPLATES / "boot/npay-bootlog.cil").read_bytes()
        update = (build_rom.TEMPLATES / "ota/npay-ota.cil").read_bytes()
        for debug in (False, True):
            files = {at + "plat_sepolicy.cil": b"(base)", at + f"mapping/{build_rom.BASE.mapping}.cil": mapping, at + "plat_file_contexts": b"/a x\n",
                     at + "plat_sepolicy_and_mapping.sha256": hashlib.sha256(b"(base)" + mapping).hexdigest().encode() + b"\n"}
            # 새로 쓰지(put) 않고 내용만 바꾼다(rewrite). 정책 파일에는 저마다 다른 라벨이 있다
            writer = argparse.Namespace(fs=argparse.Namespace(read=files.__getitem__),
                                        rewrite=lambda path, data, files=files: files.update({path: data}))
            build_rom.add_selinux_policy(writer, debug)
            policy = files[at + "plat_sepolicy.cil"]
            self.assertTrue(policy.startswith(b"(base)\n") and b"(type npay_boot)" in policy)
            self.assertEqual(bootlog in policy, debug)
            for ours in (update, (build_rom.TEMPLATES / "oneui/npay-quiet.cil").read_bytes()):
                self.assertIn(ours, policy)
            for name in ("light", "display"):
                self.assertIn((build_rom.TEMPLATES / name / f"npay-{name}.cil").read_bytes(), policy)
                self.assertIn((build_rom.TEMPLATES / name / "file_contexts").read_bytes(), files[at + "plat_file_contexts"])
            self.assertEqual(files[at + "plat_sepolicy_and_mapping.sha256"].decode(), hashlib.sha256(policy + mapping).hexdigest() + "\n")
        for line in bootlog.decode().splitlines():  # 읽기만 허용한다
            self.assertRegex(line, r"^(;.*|\(allow npay_boot (property_type|domain) \((file|dir|lnk_file) \((getattr|open|read|map|search| )+\)\)\))$")

    def test_quiet_rules_cannot_stop_the_boot(self):
        """거부 기록을 정리하는 규칙은 하나씩 optional에 든다. vendor의 정책에 없는 이름이 밖에 있으면 init이 정책을 만들지 못한다.
        허용은 우리 도메인의 것과 읽기 하나뿐이고, 나머지는 막아 둔 채 기록만 남기지 않는다."""
        lines = [line for line in (build_rom.TEMPLATES / "oneui/npay-quiet.cil").read_text(encoding="utf-8").splitlines() if line[0] != ";"]
        rules = [re.fullmatch(r"\(optional (npay_\w+) \((allow|dontaudit) (\w+) (\w+) \((\w+) \(([\w ]+)\)\)\)\)", line) for line in lines]
        self.assertTrue(all(rules))
        self.assertEqual(len({rule[1] for rule in rules}), len(rules))
        others = [rule.group(3, 4, 5, 6) for rule in rules if rule[2] == "allow" and rule[3] != "npay_boot"]
        self.assertEqual(others, [("system_suspend", "sysfs", "file", "getattr open read"), ("servicemanager", "npay_boot", "binder", "call transfer")])

    def test_root_boot_scripts_use_own_domain(self):
        """root로 도는 부팅 스크립트는 전용 npay_boot 도메인으로 돈다."""
        rc = (build_rom.TEMPLATES / "boot/npay-defaults.rc").read_text(encoding="utf-8")
        services = {}
        for block in ("\n" + rc).split("\nservice ")[1:]:
            name = block.split()[0]
            services[name] = [line.strip() for line in block.splitlines()[1:] if line.startswith("    ")]
        self.assertIn("seclabel u:r:npay_boot:s0", services["npay-adb"])
        self.assertIn("seclabel u:r:npay_boot:s0", services["npay-usb"])
        self.assertIn("on property:sys.usb.config=*\n    start npay-usb\n", rc)  # USB-C 스위치가 USB 디버깅을 따라간다
        self.assertIn("seclabel u:r:shell:s0", services["npay-defaults"])
        bootlog = (build_rom.TEMPLATES / "boot/npay-bootlog.rc").read_text(encoding="utf-8")
        self.assertIn("    seclabel u:r:npay_boot:s0\n", bootlog)
        self.assertIn("on init\n    start npay-bootlog\n", bootlog)  # /data가 열리기 전부터
        # 메모리 회수 방식(MGLRU)을 새 이미지 없이 켜고 꺼 견준다: adb shell setprop debug.npay.mglru 7
        self.assertIn("on property:debug.npay.mglru=*\n    write /sys/kernel/mm/lru_gen/enabled ${debug.npay.mglru}\n", bootlog)
        # 빠른 코어로 그리기: 맨 앞 앱의 묶음과, 알림창(SystemUI)이 드는 묶음을 따로 견준다
        for name, group in (("uclamp", "top-app"), ("uclamp.fg", "foreground")):
            self.assertIn(f"on property:debug.npay.{name}=*\n    write /dev/cpuctl/{group}/cpu.uclamp.min ${{debug.npay.{name}}}\n", bootlog)
        self.assertNotIn("u:r:su:s0", rc)
        cil = (build_rom.TEMPLATES / "boot/npay-boot.cil").read_text(encoding="utf-8")
        self.assertIn("(type npay_boot)", cil)
        self.assertIn("(typepermissive npay_boot)", cil)  # 1단계. 2단계에서 거부 기록으로 규칙을 만들고 뺀다.
        self.assertIn("(allow init npay_boot (process (transition siginh rlimitinh)))", cil)
        self.assertIn("(allow npay_boot shell_exec (file (getattr open read execute map entrypoint)))", cil)
        self.assertNotIn("(typepermissive su)", cil)  # su를 넓히지 않는다
        # settings는 결과를 적을 파이프와 끝났다고 알릴 바인더를 system_server에 넘긴다. 막히면 스크립트가 끝나지 않는다
        self.assertIn("(allow system_server npay_boot (fd (use)))", cil)
        self.assertIn("(allow system_server npay_boot (fifo_file (getattr read write append ioctl)))", cil)
        self.assertIn("(allow system_server npay_boot (binder (call transfer)))", cil)
        # init을 기다리게 하지 않는다. 기다리는 동안에는 sys.usb.config가 적용되지 않아 USB가 켜지지 않는다. 앞 스크립트가 끝나면 다음을 시작한다.
        self.assertFalse([line for line in rc.splitlines() if "exec_start" in line and not line.startswith("#")])
        self.assertIn("on property:sys.boot_completed=1\n    start npay-adb\n", rc)
        self.assertIn("on property:sys.boot_completed=1 && property:init.svc.npay-adb=stopped\n    start npay-defaults", rc)
    def test_led_templates(self):
        rc = build_rom.render("reader/npay-reader.rc.j2", leds=build_rom.LEDS)
        cil = build_rom.render("reader/reader.cil.j2", leds=build_rom.LEDS)
        self.assertEqual(len(build_rom.LEDS), 6)
        for led in build_rom.LEDS:
            self.assertIn(f"    chmod 0640 /sys{led['path']}brightness\n", rc)
            self.assertIn(f"(genfscon sysfs {led['path']}max_brightness (u object_r npay_led_limit ((s0) (s0))))", cil)
        # SDK를 쓰는 앱은 모두 리더를 부를 수 있다. SDK 샌드박스와 격리 프로세스는 플랫폼 neverallow 때문에 뺀다.
        self.assertIn("    socket npay-reader stream 0666 system shell\n", rc)
        self.assertIn("(typeattributeset npay_reader_client (and (appdomain) (not (sdk_sandbox_all isolated_app_all))))", cil)
        self.assertIn("(allow npay_reader_client npay_reader (unix_stream_socket (connectto)))", cil)
        self.assertNotIn("(allow appdomain", cil)
        self.assertIn("(typeattributeset mlstrustedsubject (npay_reader))", cil)  # 카테고리가 붙은 앱도 연결
        # 권한 줄은 서비스 시작보다 앞에 온다.
        self.assertLess(rc.index("chmod 0640"), rc.index("    start npay-reader"))
        self.assertNotIn("{%", rc + cil)

    def test_ir_templates(self):
        rc = build_rom.render("ir/npay-ir.rc.j2", led=build_rom.IR_LED)
        cil = build_rom.render("ir/ir.cil.j2", led=build_rom.IR_LED)
        node = f"/sys{build_rom.IR_LED}brightness"
        self.assertIn(f"    chown system system {node}\n", rc)
        self.assertIn(f"    chmod 0600 {node}\n", rc)
        self.assertLess(rc.index("chmod 0600"), rc.index("    start npay-ir"))
        # 부팅이 끝난 뒤에 띄운다(on boot에서는 카메라 NDK가 가상 장치 관리자를 기다리다 멈췄다)
        self.assertIn("on property:sys.boot_completed=1\n    start npay-ir\n", rc)
        self.assertEqual(rc.count("start npay-ir"), 1)
        self.assertIn("service npay-ir /system/bin/npay-ir\n", rc)
        self.assertIn("    user system\n", rc)
        self.assertIn(f"(genfscon sysfs {build_rom.IR_LED}brightness (u object_r npay_ir_led ((s0) (s0))))", cil)
        # LED 노드는 npay_ir만 쓴다. 리더 LED 라벨과 섞지 않는다
        self.assertIn("(allow npay_ir npay_ir_led (file (getattr open read write)))", cil)
        self.assertNotIn("npay_led ", cil)
        self.assertIn("(allow npay_ir cameraserver_service (service_manager (find)))", cil)
        # 카메라 NDK는 목록을 받기 전에 가상 장치 관리자를 찾는다(2026-12-20 실기기에서 막혀 멈췄다)
        self.assertIn("(allow npay_ir virtual_device_native_service (service_manager (find)))", cil)
        self.assertTrue(build_rom.IR_LED.startswith("/devices/") and build_rom.IR_LED.endswith("/IRled/"))
        self.assertNotIn("{%", rc + cil)
        self.assertNotIn("{{", rc + cil)
        contexts = (build_rom.TEMPLATES / "ir/file_contexts").read_text(encoding="utf-8")
        self.assertIn("/system/bin/npay-ir ", contexts)
        self.assertIn("u:object_r:npay_ir_exec:s0", contexts)

    @unittest.skipUnless(shutil.which("c++"), "c++가 없어요")
    def test_ir_rule(self):
        """IR LED를 켤지 정하는 규칙(templates/ir/ir.hpp)을 호스트에서 컴파일해 tests/ir_test.cpp로 확인한다."""
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "ir_test"
            build = subprocess.run([shutil.which("c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-g",
                                    str(Path(__file__).with_name("ir_test.cpp")), "-o", str(binary)],
                                   capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(binary)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)



class HwTestTest(unittest.TestCase):
    """우리 앱의 컴파일과 서명(compile_ours.py), 빌드의 임시 폴더."""

    @classmethod
    def setUpClass(cls):
        set_language("ko")

    def test_stopped_build_is_cleaned_up(self):
        """멈춘 빌드가 남긴 임시 폴더는 같은 이름으로 다시 만들 때 지우고, 실패해도 남기지 않는다."""
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve() / "builds" / "npay"
            left = build_rom.work_folder(out)
            self.assertTrue(left.name.startswith("."))  # 사용자가 고르는 빌드 이름과 겹치지 않는다
            (left / "release").mkdir(parents=True)
            (left / "release" / "system.img").write_bytes(b"old")

            def build(args, stage):
                self.assertEqual((os.listdir(stage), stage.parent), ([], left))
                (stage / "manifest.json").write_text("{}")

            with patch.object(sys, "argv", ["build_rom.py", "--base", "b.img", "--out", str(out)]), patch("builtins.print"):
                with patch.object(build_rom, "build", side_effect=ValueError("빌드 실패")), self.assertRaisesRegex(ValueError, "빌드 실패"):
                    build_rom.main()
                self.assertEqual(os.listdir(out.parent), [])
                (left / "release").mkdir(parents=True)
                with patch.object(build_rom, "build", build):
                    build_rom.main()
            self.assertEqual((os.listdir(out.parent), os.listdir(out)), (["npay"], ["manifest.json"]))

    def test_partner_files_on_exfat_are_left_out(self):
        """exFAT 디스크에서는 macOS가 새 파일마다 ._ 파일을 만든다. 묶는 클래스나 컴파일하는 소스에 섞이면 빌드가 멈춘다."""
        made, sources = {}, []

        def run(argv, **kw):
            argv = [str(a) for a in argv]
            if "compile" in argv:  # Windows의 aapt2는 --dir의 한글 경로를 열지 못한다
                self.assertEqual(argv[argv.index("--dir") + 1], "res")
                self.assertIn(kw["cwd"], (compile_ours.ota_image.TEMPLATES / "app", compile_ours.LOOK))
            for option, name in (("--java", "R.java"), ("-d", f"C{len(sources)}.class")):
                if option in argv:
                    for partner in ("", "._"):
                        path = Path(argv[argv.index(option) + 1]) / "kr" / (partner + name)
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(name)
            if "-d" in argv:
                sources.append([Path(a).name for a in argv if a.endswith(".java")])

        def dex(args, dest, jar):
            with zipfile.ZipFile(jar) as z:
                made[Path(dest).name] = z.namelist()

        with tempfile.TemporaryDirectory() as tmp, patch.object(compile_ours.subprocess, "run", run), patch.object(compile_ours, "dex", dex), \
                patch.object(compile_ours, "put_dexes"), patch.object(compile_ours, "align_and_sign"), patch.object(compile_ours, "jdk_tool", str):
            compile_ours.build_ota(Path(tmp), argparse.Namespace(d8=Path("d8"), android_jar="android.jar"), Path(tmp))
        self.assertEqual(made, {"npay-ota.jar": ["kr/C0.class"], "update-dex": ["kr/C1.class"]})
        self.assertIn("R.java", sources[1])
        self.assertFalse([name for one in sources for name in one if name.startswith("._")])

    def test_keystore_is_created_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "keys" / "k.p12"
            calls = []

            def keytool(argv, check):
                calls.append(argv)
                Path(argv[argv.index("-keystore") + 1]).write_bytes(b"p12")
            with patch.object(compile_ours.subprocess, "run", side_effect=keytool), \
                    patch.object(compile_ours.shutil, "which", return_value="keytool"):
                password = compile_ours.ensure_keystore(key)
                self.assertEqual(compile_ours.ensure_keystore(key), password)
            self.assertEqual(len(calls), 1)  # 두 번째는 있는 키를 쓴다
            self.assertEqual(password, Path(str(key) + ".pass"))
            self.assertGreater(len(password.read_text()), 30)
            if os.name != "nt":  # Windows는 권한 비트를 쓰지 않는다
                self.assertEqual(password.stat().st_mode & 0o777, 0o600)
            self.assertIn("-storepass:file", calls[0])
            password.unlink()
            with self.assertRaises(ValueError):  # 키만 있고 암호가 없으면 멈춘다
                compile_ours.ensure_keystore(key)

    def test_apk_steps(self):
        """kotlinc → d8 → aapt2 link → dex 넣기 → zipalign → apksigner sign·verify 순서."""
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "stage").mkdir()
            (tmp / "work").mkdir()
            steps = []

            def fake(argv, check=True, **kw):
                tool = Path(str(argv[0])).stem  # Windows에서는 aapt2.exe, apksigner.bat이다
                steps.append(tool if tool != "apksigner" else f"apksigner {argv[1]}")
                if tool == "d8":
                    out = Path(argv[argv.index("--output") + 1])
                    (out / "classes.dex").write_bytes(b"dex")
                elif tool == "aapt2" and argv[1] == "link":
                    with zipfile.ZipFile(argv[argv.index("-o") + 1], "w") as z:
                        z.writestr("AndroidManifest.xml", b"axml")
                elif tool == "zipalign":
                    Path(argv[-1]).write_bytes(Path(argv[-2]).read_bytes())
                elif tool == "apksigner" and argv[1] == "sign":
                    Path(argv[argv.index("--out") + 1]).write_bytes(Path(argv[-1]).read_bytes())
            args = argparse.Namespace(kotlinc="kotlinc", android_jar="android.jar", d8=str(tmp / "bt" / "d8"),
                                      hw_test_keystore=tmp / "k.p12")
            with patch.object(compile_ours.subprocess, "run", side_effect=fake), \
                    patch.object(compile_ours, "ensure_keystore", return_value=tmp / "k.p12.pass"):
                apk = compile_ours.build_hwtest(tmp / "stage", args, tmp / "work")
            self.assertEqual(steps, ["kotlinc", "d8", "aapt2", "aapt2", "zipalign", "apksigner sign", "apksigner verify"])
            with zipfile.ZipFile(apk) as z:
                self.assertEqual(z.read("classes.dex"), b"dex")
                self.assertEqual(z.getinfo("classes.dex").date_time, (1980, 1, 1, 0, 0, 0))
            self.assertEqual(compile_ours.version_code("1.2.3"), 10203)



def kotlin_argfile(text):
    """kotlinc 2.1.21의 인자 파일 해석(preprocessCommandLineArguments.kt의 parseNextArgument)을 옮긴 것."""
    args, i = [], 0
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        arg = ""
        while i < len(text) and not text[i].isspace():
            if text[i] in "\"'":
                quote, i = text[i], i + 1
                while i < len(text) and text[i] != quote:
                    if text[i] == "\\":
                        i += 1
                    arg += text[i]
                    i += 1
                i += 1
                break
            arg += text[i]
            i += 1
        args.append(arg)
    return args


class ClasspathArgTest(unittest.TestCase):
    def test_windows_classpath_survives_argfile(self):
        """Windows의 kotlinc.bat은 따옴표 없는 ;에서 인자를 쪼갰다. 인자 파일로 넘기면 경로 목록이 그대로 간다."""
        with tempfile.TemporaryDirectory() as tmp:
            jar = r"C:\Users\eunsol lee\AppData\Local\Temp\npay-connect\android.jar"
            sdk = r'C:\builds\tmp "x"\npay-hardware-sdk.jar'
            with patch.object(compile_ours.os, "pathsep", ";"):
                arg = compile_ours.classpath_arg(Path(tmp), "diag", jar, sdk)
            self.assertTrue(arg.startswith("@"))
            self.assertNotIn(";", arg)  # .bat에 넘기는 인자에는 ;가 없다
            text = Path(arg[1:]).read_text(encoding="utf-8")
            self.assertEqual(kotlin_argfile(text), ["-classpath", f"{jar};{sdk}"])


class BuildPropTest(unittest.TestCase):
    """build.prop: 기본 언어를 바꾸고 단말에 맞는 속성을 더한다."""

    PROP = f"ro.build.type=user\nro.product.locale=en-GB\nro.build.PDA={build_rom.BASE.version}\n"
    BUILD_ID = "0123456789abcdef"

    def test_props_replace_the_same_name(self):
        out = build_rom.with_props("a=1\nab=2\n# c=3\n", {"a": "9", "c": "4"})
        self.assertEqual(out, "ab=2\n# c=3\n# Npay Connect\na=9\nc=4\n")

    def system_props(self, prop=PROP, **options):
        """작은 가짜 이미지에 patch_system_props를 돌린다. {경로: 내용}"""
        product = "ro.a=1\nro.product.locale=en-GB\npersist.sys.usb.config=sec_charging\nro.product.build.fingerprint=f\n"
        product += "".join(f"ro.product.product.{name}=SM-T1\n" for name in oneui.NAMES)
        files = {"/system/build.prop": prop, build_rom.PRODUCT_PROP: product}

        class Writer:
            fs = argparse.Namespace(read=lambda path: files[path].encode())

            def put(self, path, data, *_, **__):
                files[path] = data.decode()
            rewrite = put

        with patch.object(oneui, "csc", return_value={"ro.csc.sales_code": "KOO"}):
            build_rom.patch_system_props(Writer(), options, self.BUILD_ID)
        return files

    def test_locale_in_both_files(self):
        """product의 build.prop이 나중에 읽혀 앞선다. 함께 바꾸지 않으면 기본 언어가 바뀌지 않는다."""
        for text in self.system_props().values():
            self.assertIn("ro.product.locale=ko-KR\n", text)
            self.assertNotIn("en-GB", text)

    def test_props(self):
        normal = self.system_props()[build_rom.PRODUCT_PROP].splitlines()
        self.assertEqual([line for line in normal if "usb.config" in line], ["persist.sys.usb.config=adb"])
        self.assertIn("ro.control_privapp_permissions=log", normal)
        self.assertIn("ro.product.model=SM-T1", normal)  # 삼성 계정과 스토어가 단말 이름이 아니라 펌웨어의 모델로 본다
        self.assertIn("ro.csc.sales_code=KOO", normal)
        self.assertIn("ro.carrier.build.fingerprint=" + self.BUILD_ID, normal)
        self.assertIn("ro.boot.debug_level=0x4f4c", normal)  # 없으면 앱이 죽을 때마다 전체 진단 기록을 저장장치에 쓴다
        self.assertTrue({"apexd.config.use_fiemap=false", "ro.virtual_ab.enabled=false"} <= set(normal))  # 무선 업데이트
        self.assertFalse([line for line in normal if line.startswith("ro.adb.secure")])  # 승인 없는 ADB는 진단용 빌드에만
        debug = self.system_props(boot_debug="log")[build_rom.PRODUCT_PROP].splitlines()
        self.assertEqual(sorted(set(debug) - set(normal)), ["ro.adb.secure=0"])

    def test_other_firmware_is_refused(self):
        for prop in (self.PROP.replace(build_rom.BASE.version, "X133XXU1AAA1"), self.PROP.replace("ro.product.locale=en-GB\n", "")):
            with self.subTest(prop), self.assertRaises(ValueError):
                self.system_props(prop)


class LightTest(unittest.TestCase):
    """설정의 LED 조명과 화면 색 메뉴를 One UI 이미지에 넣는 부분. 서비스와 앱은 test_light.py, test_light_app.py, test_display.py가 본다."""

    def test_services_are_compiled(self):
        made = []
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), patch.object(compile_ours, "ndk_clang", str), \
                patch.object(compile_ours, "compile_sdk"), patch.object(compile_ours, "compile_with_runtime"), patch.object(compile_ours, "dex"), \
                patch.object(compile_ours.subprocess, "run", lambda argv, check: made.append((Path(argv[-1]).name, argv))):
            compile_ours.compile_hardware(Path(tmp), argparse.Namespace(ndk="ndk", kotlinc="k", android_jar="a"), Path(tmp))
        self.assertEqual([name for name, _ in made], ["npay-reader", "npay-ir", "npay-light", "npay-tap", "npay-display"])
        for (_, argv), folder in zip(made[2:], ("light", "tap", "display")):
            self.assertIn(build_rom.TEMPLATES / folder / "service.cpp", argv)

    def test_files_in_the_image(self):
        """파일을 넣은 자리와 라벨이 init, SELinux, 삼성의 앱 목록에 적힌 것과 같다."""
        tmp, label = Path(self.enterContext(tempfile.TemporaryDirectory())), {"selinux": b"u:object_r:system_file:s0\0"}
        root = Node(0o040755, 0, 0, label)
        for path in ("system/bin", "system/etc/init", "system/etc/sysconfig", "system/priv-app"):
            node = root
            for part in path.encode().split(b"/"):
                node = node.children.setdefault(part, Node(0o040755, 0, 0, label))
        write_image(root, tmp / "system.img", 1 << 20)
        for name in ("npay-light", "npay-light.apk", "npay-display", "npay-display.apk"):
            (tmp / name).write_text(name)
        for name, app, add in (("npay-light", "NpayLight", build_rom.add_light), ("npay-display", "NpayDisplay", build_rom.add_display)):
            with self.subTest(name), Ext4Image(tmp / "system.img") as fs:
                w = build_rom.ImageWriter(fs)
                add(w, tmp)
                fs.check()
                files, stats = {path: fs.read(path) for path in w.embedded}, {path: fs.stat(path) for path in w.embedded}
                folder = build_rom.TEMPLATES / name.removeprefix("npay-")
                service, apk = f"/system/bin/{name}", f"/system/priv-app/{app}/{app}.apk"  # priv-app이라야 서비스에 말을 걸 수 있다
                self.assertEqual((files[service], files[apk]), (name.encode(), f"{name}.apk".encode()))
                self.assertEqual(files[f"/system/etc/init/{name}.rc"], (folder / f"{name}.rc").read_bytes())
                self.assertIn(f"\nservice {name} {service}\n", files[f"/system/etc/init/{name}.rc"].decode())
                self.assertEqual({path for path, st in stats.items() if st["mode"] == 0o755}, {service})
                self.assertIn(stats[service]["context"].rstrip(b"\0").decode(), dict(line.split() for line in (folder / "file_contexts").read_text().splitlines())[service])
                package = ElementTree.parse(folder / "app/AndroidManifest.xml").getroot().get("package")
                self.assertIn(f'<allowed-system-preload package="{package}" />', files[f"/system/etc/sysconfig/{name}.xml"].decode())
                self.assertEqual(len(files), 4)


class PrebuiltTest(unittest.TestCase):
    """배포본에 든 우리 파일을 확인하고, 만든 이미지를 배포한 것과 견준다."""

    @classmethod
    def setUpClass(cls):
        set_language("en")

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder, self.stage = self.tmp / "prebuilt", self.tmp / "stage"
        self.folder.mkdir()
        self.stage.mkdir()
        for name in build_rom.PREBUILT_FILES:
            (self.folder / name).write_text(name)
        self.made = {"ota": {"version": 7}, "files": {name: build_rom.digest(self.folder / name) for name in build_rom.PREBUILT_FILES}}
        self.save()

    def save(self, **more):
        (self.folder / "prebuilt.json").write_text(json.dumps(self.made | more))

    def test_changed_or_missing_files(self):
        self.assertEqual(build_rom.read_prebuilt(self.folder), self.made)
        with self.assertRaisesRegex(ValueError, "not the source code"):  # 저장소를 그대로 받은 사람
            build_rom.read_prebuilt(self.tmp / "none")
        (self.folder / "npay-ir").write_text("other")
        with self.assertRaisesRegex(ValueError, "npay-ir"):
            build_rom.read_prebuilt(self.folder)
        (self.folder / "npay-ir").unlink()
        with self.assertRaisesRegex(ValueError, "npay-ir"):
            build_rom.read_prebuilt(self.folder)
        del self.made["files"]["npay-ir"]
        self.save()
        with self.assertRaisesRegex(ValueError, "prebuilt.json"):
            build_rom.read_prebuilt(self.folder)

    def build(self, *more):
        args = build_rom.arg_parser().parse_args(["--base", "b.img", "--out", "out", "--prebuilt", str(self.folder), *more])
        said = io.StringIO()
        with patch.object(build_rom, "copy_base"), patch.object(build_rom, "edit_image", return_value={}), patch.object(build_rom, "check_filesystem"), \
                patch.object(build_rom.ota_format, "fingerprint", return_value=(5, "ab" * 32, b"")), contextlib.redirect_stdout(said):
            build_rom.build(args, self.stage)
        return json.loads((self.stage / "manifest.json").read_text()), "cannot get updates" in said.getvalue()

    def test_same_image_as_the_release(self):
        """다르면 멈춘다. 고쳐 쓰는 사람은 --modified로 만들 수 있고, 무선 업데이트를 받지 못한다고 알린다."""
        self.assertFalse(self.build()[1])  # 배포본을 만드는 중에는 아직 견줄 값이 없다
        self.save(system_sha256="ab" * 32)
        manifest, warned = self.build()
        self.assertEqual((manifest["system_sha256"], manifest["ota"], warned), ("ab" * 32, {"version": 7}, False))
        self.save(system_sha256="cd" * 32)
        with self.assertRaisesRegex(ValueError, "--modified"):
            self.build()
        self.assertTrue(self.build("--modified")[1])
        manifest, warned = self.build("--boot-debug", "log")  # 진단용 빌드는 원래 다르다
        self.assertEqual((manifest["options"]["adb"], manifest["options"]["boot_debug"], warned), ("always", "log", True))

    def test_build_id(self):
        """단말은 이 값으로 새 빌드를 알아본다. 버전이나 파일, 옵션만 바뀌어도 달라야 하고, 배포한 이미지의 값에는 매이지 않는다."""
        first = build_rom.compute_build_id(self.made, {"adb": "off"})
        self.assertEqual(first, build_rom.compute_build_id(self.made | {"system_sha256": "x"}, {"adb": "off"}))
        others = [build_rom.compute_build_id(self.made | {"ota": {"version": 8}}, {"adb": "off"}), build_rom.compute_build_id(self.made, {"adb": "always"}),
                  build_rom.compute_build_id(self.made | {"files": self.made["files"] | {"npay-ir": "x"}}, {"adb": "off"})]
        self.assertEqual(len({first, *others}), 4)


class ReleaseTest(unittest.TestCase):
    """릴리즈에 올릴 묶음(make_release.py)."""

    def test_archives(self):
        """두 묶음에 같은 것이 들어가고, 만든 사람의 이름이나 키, 숨은 파일은 들어가지 않는다."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root, prebuilt, out = tmp / "root", tmp / "prebuilt", tmp / "out"
        for name in (*make_release.TOP, *(f"{folder}/a.txt" for folder in make_release.CODE), "app/.DS_Store", "app/__pycache__/a.pyc", "work/keys/ota.pem"):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(name)
        for folder in (prebuilt, out):
            folder.mkdir()
        exe = tmp / "NpayConnect.exe"
        exe.write_bytes(b"MZ")
        (prebuilt / "ota.der").write_bytes(b"public")
        make_release.pack(prebuilt, out, exe, root)
        wanted = sorted(f"connect-oneui/{name}" for name in (*make_release.TOP, exe.name, *(f"{folder}/a.txt" for folder in make_release.CODE), "prebuilt/ota.der"))
        with tarfile.open(out / "connect-oneui.tar.gz") as tar, zipfile.ZipFile(out / "connect-oneui.zip") as z:
            self.assertEqual((sorted(tar.getnames()), sorted(z.namelist())), (wanted, wanted))
            self.assertEqual({(info.uid, info.gid, info.uname, info.gname) for info in tar}, {(0, 0, "", "")})
        self.assertTrue(all((out / f"NpayConnect.{kind}").is_file() for kind in ("sh", "ps1", "exe")))
        (root / "app" / "ota.pem").write_text("secret")
        with self.assertRaisesRegex(ValueError, "app/ota.pem"):
            make_release.pack(prebuilt, out, exe, root)

    def test_every_address_is_the_same(self):
        """실행기가 새 버전을 받는 곳과 단말이 업데이트를 받는 곳이 다르면 배포본을 만들지 않는다."""
        text = (ROOT / "NpayConnect.sh").read_text(encoding="utf-8")
        address = re.search(r"https://github.com/[^/]+/connect-oneui/releases/latest/download/", text)[0]
        make_release.check_address(address)
        with self.assertRaisesRegex(ValueError, "NpayConnect.sh"):
            make_release.check_address("https://example.com/")


if __name__ == "__main__":
    unittest.main()
