"""scripts/import_firmware.py의 호스트 테스트. 지어낸 파일로 작은 펌웨어 zip을 만들어 베이스 이미지가 될 때까지 돌린다.

이미지를 만드는 함수와 SELinux 정책은 다른 테스트의 것을 가져다 쓴다. 넣고 뺄 앱 목록과 대조할 값만 이 펌웨어에 맞게
바꾸고 나머지는 모듈의 것을 그대로 쓴다. 끝까지 돌리는 테스트는 도구가 lz4를 설치하지 않은 Python에서는 건너뛴다.
"""
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent / "app" / "scripts")]
import ext4img  # noqa: E402
import import_firmware as imp  # noqa: E402
import test_ext4_writer as ext4  # noqa: E402
import test_oneui_policy as policy  # noqa: E402
from build_rom import Base  # noqa: E402
from odin import FirmwareError  # noqa: E402
from test_erofs import CAPABILITY, file, folder, link, make_erofs  # noqa: E402
from test_f2fs import f2fs_image  # noqa: E402
from test_odin import lz4, noise, sparse_image, super_image, tar_archive, zip_file  # noqa: E402

AP, CSC = "AP_X133DXU5CZK3_TEST.tar.md5", "CSC_KOO_X133KOO5CZK3_TEST.tar.md5"
SYSTEM_FILE, TOOL_EXEC, PRISM_FILE = (f"u:object_r:{t}:s0\0".encode() for t in ("system_file", "tool_exec", "prism"))
TOOL, BROWSER, WORDS, DOLBY = noise(9000), noise(20000, 1), noise(5000, 2), noise(7000, 3)
ALLOWED = '<config>\n    <allowed-system-preload package="com.example.clock"/>\n%s</config>\n'
SEAPP = "user=vendor_brew domain=brewer type=tea_file\n"
# 옮기지 않을 줄을 섞는다. 같은 이름이 두 번 나오면 init처럼 나중 값을 쓴다
VENDOR_PROPS = """\
ro.lmk.low=1
# ro.lmk.medium=2
ro.product.vendor.model=test
dalvik.vm.heapsize=3m
ro.config.ringtone=a=b.ogg
ro.carrier.name=test
ro.carrier=none
ro.config.alarm_alert=\x85.ogg
ro.lmk.broken
ro.lmk.low=4
"""


def selinux(place, name, rules, contexts, mapping):
    """파티션 하나의 정책 파일 셋. place는 etc가 있는 폴더다."""
    at = f"{place}/etc/selinux/"
    return {f"{at}{name}_sepolicy.cil": rules, f"{at}{name}_file_contexts": contexts, f"{at}mapping/34.0.cil": mapping}


# {경로: 내용이나 항목}. 순정처럼 다른 파티션을 마운트할 자리는 빈 폴더이고, /system에는 그리로 가는 링크가 있다
PARTITIONS = {
    "system": {
        "/init": link(b"/system/bin/init"), "/prism": folder({}), "/optics": folder({}), "/product": folder({}),
        "/system_ext": folder({}), "/system/product": link(b"/product"), "/system/system_ext": link(b"/system_ext"),
        "/system/bin/tool": file(TOOL, 0o750, gid=2000, xattrs={"selinux": TOOL_EXEC, **CAPABILITY}),
        "/system/build.prop": file(b"ro.system=1\n", 0o600), imp.ALLOWED_APPS: ALLOWED % "",
        "/system/app/Kept/Kept.apk": "kept", "/system/app/Gone/Gone.apk": "gone", "/system/app/More/More.apk": "more",
        "/system/framework/oat/arm64/kept.odex": "kept", **dict.fromkeys(imp.STALE_CODE, "stale"),
        # APEX의 system_server jar도 services.jar 뒤에 열려서, 고친 services.jar와 맞지 않는다
        "/system/framework/oat/arm64/apex@com.android.wifi@javalib@service-wifi.jar@classes.odex": "stale",
        **selinux("/system", "plat", policy.SYSTEM, "", policy.MAPPING)},
    "product": {
        "/app/Gone/Gone.apk": "gone", "/etc/build.prop": "ro.product=1",
        **selinux("", "product", policy.PRODUCT, "", policy.MAPPING_PRODUCT)},
    "system_ext": {
        "/etc/selinux/system_ext_seapp_contexts": SEAPP,
        **selinux("", "system_ext", policy.SYSTEM_EXT, policy.PLATFORM_LABELS, policy.MAPPING_EXT)},
    "vendor": {
        "/build.prop": file(VENDOR_PROPS.encode("latin-1")), "/etc/passwd": policy.PASSWD, "/etc/selinux/plat_sepolicy_vers.txt": "34.0\n",
        "/etc/dolby/dax-default.xml": file(DOLBY, 0o600, gid=2000, xattrs={"selinux": b"u:object_r:vendor_configs_file:s0\0"}),
        "/etc/selinux/vendor_sepolicy.cil": policy.VENDOR + policy.RULES,
        "/etc/selinux/vendor_file_contexts": policy.VENDOR_LABELS}}
OWNER = 1000, 1001, {"selinux": PRISM_FILE}
WORD_FILES = ext4.folder({b"ko": ext4.file(WORDS, 0o640, *OWNER), b"ja": ext4.file(b"ja")})
CSC_IMAGES = {"prism": ext4.folder({b"words": WORD_FILES, b"lost+found": ext4.folder({})}, 0o751, *OWNER),
              "optics": ext4.folder({b"config": ext4.file(b"optics")})}
PRELOADS = {"pdp_ramload": {"Browser/Browser.apk": BROWSER}, "apps_apks": {"Clock/Clock.apk": b"clock", "X/X.apk": b""}}
APPS = {"drop": [{"paths": ["/system/app/Gone"]}, {"paths": ["/system/product/app/Gone"]}],
        "userdata_apps": [{"name": "Browser", "package": "com.example.browser"}, {"name": "Clock", "package": "com.example.clock"}]}


def expected():
    """이미지에 있어야 하는 것 전부. 링크는 "-> 대상", 빈 폴더는 None이다."""
    added, note = policy.added(policy.RULES, seapp=SEAPP), "# from this firmware's vendor/build.prop\n"
    files = {
        "/init": "-> /system/bin/init", "/product": "-> /system/product", "/system_ext": "-> /system/system_ext",
        "/optics/config": "optics", "/prism/words/ko": WORDS, "/prism/words/ja": "ja", "/system/bin/tool": TOOL, "/system/product/app": None,
        "/system/app/Kept/Kept.apk": "kept", "/system/app/Browser/Browser.apk": BROWSER,
        "/system/app/More/More.apk": "more", "/system/app/Clock/Clock.apk": "clock",
        "/system/framework/oat/arm64/kept.odex": "kept", "/system/etc/dolby/dax-default.xml": DOLBY,
        imp.ALLOWED_APPS: ALLOWED % '\t<allowed-system-preload package="com.example.browser"/>\n',
        "/system/build.prop": f"ro.system=1\n{note}ro.lmk.low=4\ndalvik.vm.heapsize=3m\n",
        "/system/product/etc/build.prop":
            f"ro.product=1\n{note}ro.config.ringtone=a=b.ogg\nro.carrier=none\nro.config.alarm_alert=\x85.ogg\n".encode("latin-1"),
        **selinux("/system", "plat", policy.SYSTEM, "", policy.MAPPING),
        **selinux("/system/product", "product", policy.PRODUCT, "", policy.MAPPING_PRODUCT),
        **selinux("/system/system_ext", "system_ext", policy.SYSTEM_EXT + added.policy,
                  policy.PLATFORM_LABELS + added.file_contexts, policy.MAPPING_EXT),
        "/system/system_ext/etc/selinux/system_ext_seapp_contexts": SEAPP + added.seapp_contexts}
    return {path: item.encode() if isinstance(item, str) else item for path, item in files.items()}


def listing(fs, path=""):
    """이미지에 든 것. expected와 같은 모양이다."""
    found = {}
    for name in fs.listdir(path or "/"):
        here = f"{path}/{name}"
        inode = fs.inode(fs.lookup(here))
        if inode.kind == ext4img.S_IFDIR:
            found.update(listing(fs, here) or {here: None})
        else:
            found[here] = b"-> " * (inode.kind == ext4img.S_IFLNK) + ext4.contents(fs, inode)
    return found


def partition(files):
    """files가 든 EROFS 이미지. 폴더는 경로를 보고 만든다."""
    root = folder({})
    for path, item in files.items():
        *parents, name = path.encode().split(b"/")[1:]
        node = root
        for part in parents:
            node = node.data.setdefault(part, folder({}))
        node.data[name] = file(item.encode()) if isinstance(item, str) else item
    return make_erofs(root)


def firmware():
    """펌웨어 zip의 내용. 묶음마다 앞에 쓰지 않는 이미지가 있고, 그 내용은 LZ4가 아니다."""
    preloads = {f"/pdp_bkup/{name}.zip": zip_file(apps).getvalue() for name, apps in PRELOADS.items()}
    images = {"super": super_image({name: [partition(files)] for name, files in PARTITIONS.items()}),
              "userdata": f2fs_image(preloads)}
    with tempfile.TemporaryDirectory() as tmp:
        for name, root in CSC_IMAGES.items():
            imp.write_image(root, Path(tmp) / name, 1 << 16)
            images[name] = (Path(tmp) / name).read_bytes()
    packed = {name: (f"{name}.img.lz4", lz4.frame.compress(sparse_image(image))) for name, image in images.items()}
    unused = "unused.img.lz4", noise(5000)
    return zip_file({"BL_TEST.tar.md5": b"", AP: tar_archive([unused, packed["super"], packed["userdata"]]),
                     CSC: tar_archive([unused, packed["optics"], packed["prism"]])}).getvalue()


class ImportCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.zip = self.folder / "firmware.zip"

    def run_main(self, out, reference=Base(mock.ANY, mock.ANY, "")):
        """main()을 돌리고 --out의 경로를 돌려준다. 도중에 멈춰도 연 파일은 모두 닫혀 있어야 한다(Windows는 열린 파일이
        있는 폴더를 지우지 못한다). 큰 파일은 --out의 폴더에만 쓴다(설치 도우미가 그 디스크의 빈 공간만 확인한다)."""
        out, files, real_open = self.folder / out, [], open
        argv = ["import_firmware.py", str(self.zip), "--out", str(out)]
        with mock.patch.object(sys, "argv", argv), mock.patch("sys.stdout"), mock.patch.object(imp, "APPS", APPS), \
                mock.patch.object(imp, "BASE", reference), \
                mock.patch("builtins.open", lambda *args, **more: files.append(real_open(*args, **more)) or files[-1]):
            try:
                imp.main()
            finally:
                self.assertEqual([f.name for f in files if not f.closed or out.parent not in Path(f.name).parents], [])
        return out


@unittest.skipIf(lz4 is None, "lz4 없음")
class ImportTest(ImportCase):
    @classmethod
    def setUpClass(cls):
        cls.firmware = firmware()

    def setUp(self):
        super().setUp()
        self.zip.write_bytes(self.firmware)

    def test_image(self):
        """든 것이 하나라도 달라지면 build_rom.BASE의 값도 다시 구해야 한다. 이미 허용된 앱은 목록에 다시 적지 않는다."""
        out = self.run_main("new folder/base.img")
        self.assertEqual(os.listdir(out.parent), ["base.img"])
        with ext4img.Ext4Image(out) as fs:
            fs.check()
            self.assertEqual(listing(fs), expected())
            self.assertGreaterEqual(fs.sb_free_blocks() * fs.block_size, imp.FREE_BYTES)  # 빌드가 파일을 더할 자리

    def test_leftovers_of_a_stopped_run(self):
        """Windows에서는 취소하면 프로세스가 바로 끝나 임시 폴더가 남는다. 다시 만들 때 지운다."""
        (self.folder / "base.img.tmp").mkdir()
        (self.folder / "base.img.tmp" / "super.data").write_bytes(b"old")
        self.run_main("base.img")
        self.assertEqual(sorted(os.listdir(self.folder)), ["base.img", "firmware.zip"])

    def test_owners_modes_and_attributes(self):
        """펌웨어에서 온 것은 내용을 고쳐도 제 값을 지키고, 새로 넣은 것은 root의 system_file이다."""
        ours = 0, 0, SYSTEM_FILE
        want = {"/system/bin/tool": (0o750, 0, 2000, TOOL_EXEC), "/system/build.prop": (0o600, *ours),
                "/prism": (0o751, 1000, 1001, PRISM_FILE), "/prism/words/ko": (0o640, 1000, 1001, PRISM_FILE),
                "/product": (0o777, *ours), "/system/app/Browser": (0o755, *ours),
                "/system/app/Browser/Browser.apk": (0o644, *ours), "/system/etc/dolby": (0o755, *ours),
                "/system/etc/dolby/dax-default.xml": (0o644, *ours)}
        with ext4img.Ext4Image(self.run_main("base.img")) as fs:
            stats = {path: fs.stat(path) for path in want}
            attributes = {name: value for _, name, value in fs.inode(fs.lookup("/system/bin/tool")).xattrs()}
        self.assertEqual({path: (st["mode"], st["uid"], st["gid"], st["context"]) for path, st in stats.items()}, want)
        self.assertEqual(attributes[b"capability"], CAPABILITY["capability"])

    def test_only_the_known_image_is_kept(self):
        """같은 펌웨어면 바이트까지 같은 이미지가 나온다. 크기나 SHA-256이 아는 값과 다르면 아무것도 남기지 않는다."""
        first = self.run_main("first.img").read_bytes()
        known = Base(len(first), hashlib.sha256(first).hexdigest(), "")
        self.assertTrue(self.run_main("second.img", reference=known).read_bytes() == first)
        for other in (replace(known, size=known.size + 4096), replace(known, sha256="0" * 64)):
            with self.subTest(other), self.assertRaisesRegex(FirmwareError, known.sha256):
                self.run_main("third.img", reference=other)
        self.assertEqual(sorted(os.listdir(self.folder)), ["firmware.zip", "first.img", "second.img"])

    def test_unexpected_contents_are_refused(self):
        """이미지가 깨졌거나, 이미지·뺄 것·넣을 앱·속성이 펌웨어에 없으면 무엇 때문인지 알려 주고 아무것도 남기지 않는다."""
        for table, change, part in (
            (imp.ARCHIVES, {"AP_X133DXU5CZK3_": ("unused",)}, "LZ4"),
            (imp.ARCHIVES, {"AP_X133DXU5CZK3_": ("super", "none", "userdata")}, "none.img.lz4"),
            (APPS, {"drop": [{"paths": ["/system/app/None"]}]}, "/system/app/None"),
            (APPS, {"userdata_apps": [{"name": "None", "package": "com.example.none"}]}, "None/None.apk"),
            (imp.VENDOR_PROPS, {"/system/build.prop": "ro.none="}, "/system/build.prop"),
            (imp.VENDOR_FILES, {"/system/etc/dolby/none.xml": "/etc/dolby/none.xml"}, "/etc/dolby/none.xml"),
        ):
            with self.subTest(part), mock.patch.dict(table, change), self.assertRaisesRegex(FirmwareError, part):
                self.run_main("base.img")
            self.assertEqual(os.listdir(self.folder), ["firmware.zip"])


@unittest.skipIf(lz4 is None, "lz4 없음")
class LabelTest(ImportCase):
    def test_file_without_a_label(self):
        """prism·optics의 파일에 SELinux 이름이 없으면 어느 파일인지 알려 준다."""
        bare = ext4.folder({b"words": ext4.file(b"x", xattrs={})})
        with mock.patch.dict(CSC_IMAGES, {"optics": bare}):
            self.zip.write_bytes(firmware())
        with self.assertRaisesRegex(FirmwareError, "/words"):
            self.run_main("base.img")
        self.assertEqual(os.listdir(self.folder), ["firmware.zip"])


class RefusalTest(ImportCase):
    def test_other_firmware(self):
        """묶음 하나라도 모델, 지역, 판이 다르거나 모자라거나 남으면, 풀기 전에 멈추고 필요한 판을 알려 준다."""
        for names in ((AP,), (AP, CSC, AP.replace("TEST", "2")),
                      (AP.replace("X133", "X999"), CSC), (AP.replace("CZK3", "CZK4"), CSC),
                      (AP, CSC.replace("KOO", "EUX")), (AP, CSC.replace("CZK3", "CZK4"))):
            self.zip.write_bytes(zip_file(dict.fromkeys(names, b"")).getvalue())
            with self.subTest(names), self.assertRaisesRegex(FirmwareError, "X133DXU5CZK3"):
                self.run_main("base.img")
            self.assertEqual(os.listdir(self.folder), ["firmware.zip"])

    def test_errors_end_in_one_line(self):
        """--out에 이미 파일이 있거나 읽을 수 없는 zip이면, 따로 실행한 스크립트는 까닭 한 줄만 쓰고 끝난다."""
        packed = zip_file({AP: bytes(5000), CSC: b""}).getvalue()
        local, central = packed.index(b"PK\3\4"), packed.index(b"PK\1\2")

        def changed(*edits):
            data = bytearray(packed)
            for at, value in edits:
                data[at:at + len(value)] = value
            return bytes(data)

        (self.folder / "mine.img").write_bytes(b"mine")
        for name, reason, data in (
            ("mine.img", "mine.img", packed),
            ("new.img", "zip", packed[:100]),  # 받다 만 파일
            ("new.img", "invalid", changed((local + 30 + len(AP), b"\xff" * 8))),  # 압축된 내용이 깨짐
            ("new.img", "encrypted", changed((local + 6, b"\1"), (central + 8, b"\1"))),  # 암호를 건 zip
            ("new.img", "compression", changed((local + 8, b"\x09"), (central + 10, b"\x09"))),  # Deflate64
        ):
            self.zip.write_bytes(data)
            run = subprocess.run([sys.executable, imp.__file__, self.zip, "--out", self.folder / name], text=True,
                                 errors="replace", capture_output=True, env={**os.environ, "NPAY_LANG": "en"})
            with self.subTest(reason):
                self.assertEqual((run.returncode, len(run.stderr.splitlines())), (1, 1), run.stderr)
                self.assertIn(reason, run.stderr)
        self.assertEqual((self.folder / "mine.img").read_bytes(), b"mine")
        self.assertEqual(sorted(os.listdir(self.folder)), ["firmware.zip", "mine.img"])


class AppListTest(unittest.TestCase):
    def test_groups_and_paths(self):
        """목록이 틀리면 6GB가 넘는 펌웨어를 다 푼 뒤에야 멈추므로 여기서 먼저 본다."""
        for group in imp.APPS["drop"]:
            self.assertTrue(group["reason"].strip() and group["paths"], group)
        paths = imp.dropped()
        self.assertEqual(sorted(paths), sorted(set(paths)))
        self.assertEqual([path for path in paths if path.startswith(tuple(f"{other}/" for other in paths))], [])
        for path in paths:  # 합친 뒤의 경로다. /product와 /system_ext는 링크라 그 아래에서는 찾지 못한다
            self.assertRegex(path, r"^/(system|prism|optics)(/\w[^/]*)+$")

    def test_partners_of_kept_apps_stay(self):
        """남긴 앱이 이름이나 경로로 부르는 것. 빼면 메뉴는 보이는데 동작하지 않는다(퀵 셰어가 그랬다)."""
        for path in ("/system/app/AllShareAware", "/system/app/AllshareMediaShare", "/system/app/BGMProvider", "/system/app/DAAgent",
                     "/system/cameradata", "/system/saiv", "/system/priv-app/SCPMAgent",
                     "/system/product/app/GoogleCalendarSyncAdapter"):
            self.assertNotIn(path, imp.dropped())


if __name__ == "__main__":
    unittest.main()
