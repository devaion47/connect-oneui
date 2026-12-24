"""scripts/ota_image.py와 build_rom.py의 무선 업데이트 부분 호스트 테스트: 인자, 서명 키, 컴파일, 이미지에 넣는 파일."""
import argparse
import contextlib
import io
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT), str(ROOT / "tests")]
from app.i18n import set_language  # noqa: E402
import build_rom  # noqa: E402
import compile_ours  # noqa: E402
from ext4_writer import Node, write_image  # noqa: E402
from ext4img import Ext4Image  # noqa: E402
import oneui  # noqa: E402
import ota_image  # noqa: E402
import ota_keys  # noqa: E402
from test_ota_device import jdk  # noqa: E402

INFO = {"version": 202612220900, "device": "npay", "rom": "oneui-9", "base": "CZK3", "key": "0011223344556677", "server": "https://example.com/u/f/", "flat": "yes"}


class ArgumentTest(unittest.TestCase):
    def setUp(self):
        set_language("ko")
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def args(self, *more):
        parser = argparse.ArgumentParser()
        compile_ours.add_arguments(parser)
        return parser.parse_args(["--ota-url", "https://example.com/", *more])

    def test_address(self):
        for given, used in ((" https://example.com ", "https://example.com/"), ("https://a.b:8443/x/y//", "https://a.b:8443/x/y/"), ("", "")):
            self.assertEqual(self.args("--ota-url", given).ota_url, used)
        for bad in ("http://example.com/", "example.com", "https://", "https://me:pw@example.com/", "https://example.com/?a=1", "https://example.com/#a",
                    "https://example.com/a b", "https://example.com/\nrom=other", "https://예시.kr/"):
            with self.subTest(bad), self.assertRaises(argparse.ArgumentTypeError):
                ota_image.url(bad)

    def test_version(self):
        self.assertEqual(self.args("--ota-version", "7").ota_version, 7)
        for bad in ("0", "-1", "1.2", "01", "1" * 17, "v1"):  # Java의 Index.parse가 읽지 못하는 모양
            with self.subTest(bad), self.assertRaises(argparse.ArgumentTypeError):
                ota_image.version(bad)

    def test_what_the_build_remembers(self):
        """키가 없으면 만들지 않고 멈춘다. 다른 키로 만든 빌드는 이미 설치한 단말이 무선으로 받지 못한다."""
        pem = self.tmp / "keys" / "ota.pem"
        args = self.args("--ota-url", "https://example.com/u", "--ota-key", str(pem))
        with self.assertRaisesRegex(ValueError, "ota_keys.py"):
            ota_image.prepare(args, "npay", "oneui-9", "CZK3")
        self.assertFalse(pem.parent.exists())
        ota_keys.create(pem, bits=2048)
        (first, der), (second, _) = (ota_image.prepare(args, "npay", "oneui-9", "CZK3") for _ in range(2))
        self.assertRegex(str(first.pop("version")), r"^20\d{10}$")  # UTC 연월일시분. 나중에 만든 빌드가 늘 더 크다
        second.pop("version")
        self.assertEqual(first, second)
        self.assertEqual(first, {"device": "npay", "rom": "oneui-9", "base": "CZK3", "key": ota_keys.key_id(der),
                                 "server": "https://example.com/u/", "flat": "yes"})
        args.ota_version = 5
        self.assertEqual(ota_image.prepare(args, "npay", "oneui-9", "CZK3")[0]["version"], 5)


class CompileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("stage", "work"):
            (self.tmp / name).mkdir()

    def test_steps(self):
        steps, sources, app = [], [], ["aapt2 compile", "aapt2 compile", "aapt2 link", "javac", "d8", "zipalign", "apksigner sign", "apksigner verify"]

        def fake(argv, check=True, **kw):
            tool = Path(str(argv[0])).stem
            steps.append(f"{tool} {argv[1]}" if tool in ("aapt2", "apksigner") else tool)
            if tool == "javac":
                Path(argv[argv.index("-d") + 1]).mkdir()
                sources.append({Path(a).name for a in argv if str(a).endswith(".java")})
            elif tool == "d8":
                out = Path(argv[argv.index("--output") + 1])
                (out / "classes.dex" if out.is_dir() else out).write_bytes(b"dex")
            elif argv[1] == "link":
                with zipfile.ZipFile(argv[argv.index("-o") + 1], "w") as z:
                    z.writestr("AndroidManifest.xml", b"axml")
            elif tool == "zipalign":
                shutil.copy(argv[-2], argv[-1])
            elif argv[1] == "sign":
                shutil.copy(argv[-1], argv[argv.index("--out") + 1])
        args = argparse.Namespace(android_jar="android.jar", d8=str(self.tmp / "bt/d8"), hw_test_keystore=self.tmp / "k.p12")
        with mock.patch.object(compile_ours.subprocess, "run", side_effect=fake), mock.patch.object(compile_ours.shutil, "which", side_effect=lambda name: name), \
                mock.patch.object(compile_ours, "ensure_keystore", return_value=self.tmp / "k.p12.pass"), contextlib.redirect_stdout(io.StringIO()):
            apks = [build(self.tmp / "stage", args, self.tmp / "work") for build in (compile_ours.build_ota, compile_ours.build_light, compile_ours.build_display)]
        self.assertEqual(steps, ["javac", "d8", *app, *app, *app])
        self.assertTrue(all("Page.java" in one for one in sources[1:]))  # 세 메뉴가 같은 모양을 쓴다
        self.assertTrue({"Index.java", "Release.java"} <= sources[0] & sources[1])  # 업데이트의 두 프로그램이 함께 쓴다
        self.assertIn("LightActivity.java", sources[2])
        self.assertEqual(([apk.name for apk in apks], (self.tmp / "stage/npay-ota.jar").read_bytes()), (["npay-update.apk", "npay-light.apk", "npay-display.apk"], b"dex"))
        for apk in apks:
            with zipfile.ZipFile(apk) as z:
                self.assertEqual(z.namelist(), ["AndroidManifest.xml", "classes.dex"])

    def test_real_tools(self):
        """Android SDK와 JDK가 있으면 실제로 만들어 본다. 같은 소스면 같은 파일이 나온다."""
        sdk = Path(os.environ.get("ANDROID_HOME") or "/none")
        jars, d8s = sorted(sdk.glob("platforms/android-*/android.jar")), sorted(sdk.glob("build-tools/*/d8*"))
        if not jars or not d8s or not jdk("javac") or not jdk("keytool"):
            self.skipTest("Android SDK나 JDK가 없다")
        args = argparse.Namespace(android_jar=jars[-1], d8=str(d8s[-1]), hw_test_keystore=self.tmp / "k.p12")
        made = []
        for name in ("one", "two"):
            stage, work = self.tmp / name, self.tmp / (name + "-work")
            stage.mkdir()
            work.mkdir()
            with contextlib.redirect_stdout(io.StringIO()):
                compile_ours.build_ota(stage, args, work)
                compile_ours.build_light(stage, args, work)
                compile_ours.build_display(stage, args, work)
            made.append({path.name: path.read_bytes() for path in stage.iterdir()})
        self.assertEqual(made[0], made[1])
        with zipfile.ZipFile(io.BytesIO(made[0]["npay-ota.jar"])) as z:
            self.assertIn(b"Lkr/npay/connect/ota/Ota;", z.read("classes.dex"))
        with zipfile.ZipFile(io.BytesIO(made[0]["npay-update.apk"])) as z:
            self.assertIn(b"Lkr/npay/connect/update/UpdateActivity;", z.read("classes.dex"))
        with zipfile.ZipFile(io.BytesIO(made[0]["npay-display.apk"])) as z:
            self.assertIn(b"Lkr/npay/connect/display/DisplayActivity;", z.read("classes.dex"))
        with zipfile.ZipFile(io.BytesIO(made[0]["npay-light.apk"])) as z:
            self.assertIn(b"Lkr/npay/connect/light/LightTile;", z.read("classes.dex"))


class ImageTest(unittest.TestCase):
    def test_files_in_the_image(self):
        tmp, label = Path(self.enterContext(tempfile.TemporaryDirectory())), {"selinux": b"u:object_r:system_file:s0\0"}
        (tmp / "jar").write_bytes(b"jar")
        (tmp / "apk").write_bytes(b"apk")
        root = Node(0o040755, 0, 0, label)
        for path in ("system/bin", "system/etc/init", "system/etc/sysconfig", "system/etc/default-permissions", "system/framework", "system/priv-app"):
            node = root
            for part in path.encode().split(b"/"):
                node = node.children.setdefault(part, Node(0o040755, 0, 0, label))
        write_image(root, tmp / "system.img", 1 << 20)
        with Ext4Image(tmp / "system.img") as fs:
            w = build_rom.ImageWriter(fs)
            ota_image.add(w, INFO, b"der", tmp / "jar", tmp / "apk")
            fs.check()
            files, modes = {path: fs.read(path) for path in w.embedded}, {path: fs.stat(path)["mode"] for path in w.embedded}
        self.assertEqual(files["/system/etc/npay-ota/release.txt"].decode(),
                         "version=202612220900\ndevice=npay\nrom=oneui-9\nbase=CZK3\nserver=https://example.com/u/f/\nflat=yes\n")
        self.assertEqual((files["/system/etc/npay-ota/keys/0011223344556677.der"], files["/system/framework/npay-ota.jar"],
                          files["/system/priv-app/NpayUpdate/NpayUpdate.apk"]), (b"der", b"jar", b"apk"))
        self.assertEqual({path for path, mode in modes.items() if mode == 0o755}, {"/system/bin/npay-ota", "/system/bin/npay-ota-guard"})
        self.assertEqual(len(files), len(ota_image.FILES) + 4)

    def test_both_sides_use_the_same_names(self):
        """앱, root 쪽 프로그램, 스크립트, init이 서로 다른 파일에 같은 이름을 적는다."""
        texts = {path.name: path.read_text(encoding="utf-8") for path in ota_image.TEMPLATES.rglob("*") if path.is_file()}
        (_, before, after), = oneui.byte_edits(oneui.ON_IMAGE)
        self.assertIn(f'"{"ro.gsid.image_running".replace(before.decode(), after.decode())}"', texts["Root.java"])
        for name, places in (("npay.update.state", ("Root.java", "Ota.java", "npay-ota")), ("persist.npay.update.last", ("Root.java", "Ota.java")),
                             ("kr.npay.connect.update", ("Ota.java", "npay-ota", "AndroidManifest.xml", "npay-update-sysconfig.xml", "npay-update-permissions.xml")),
                             ("files/outbox", ("Ota.java", "npay-ota")), (ota_image.ETC, ("Ota.java", "Updater.java")),
                             ("/system/framework/npay-ota.jar", ("npay-ota",))):
            for place in places:
                self.assertIn(name, texts[place])

    def test_only_the_first_user_gets_the_app(self):
        """root 쪽은 첫 사용자의 앱 폴더만 본다. 다른 사용자에게도 앱이 있으면 받기만 하고 설치하지 못한다."""
        config = ET.parse(ota_image.TEMPLATES / "npay-update-sysconfig.xml").getroot()
        types = config.find("install-in-user-type[@package='kr.npay.connect.update']")
        self.assertEqual([(node.tag, node.get("user-type")) for node in types], [("install-in", "SYSTEM")])

    def test_every_reason_has_a_text(self):
        """root 쪽과 공용 클래스가 적는 까닭마다 화면의 문구가 있다. 없으면 '설치하지 못했어요'로만 보인다."""
        sources = {path.name: path.read_text(encoding="utf-8") for path in ota_image.TEMPLATES.rglob("*.java")}
        codes = {code for name, text in sources.items() for code in re.findall(r'(?:new Refused|problem\(e, )\("?([a-z_]+)"', text)}
        self.assertTrue({"signature", "damaged", "no_space", "fetch_full", "needs_pc", "changed", "not_started"} <= codes, codes)
        known = set(re.findall(r'case "([a-z_]+)": return', sources["Screen.java"]))
        self.assertEqual(codes - known, {"io", "not_newer"})
        names = [set(re.findall(r'<string name="(\w+)">', (ota_image.TEMPLATES / f"app/res/{folder}/strings.xml").read_text(encoding="utf-8")))
                 for folder in ("values", "values-ko")]
        self.assertEqual(names[0], names[1])


if __name__ == "__main__":
    unittest.main()
