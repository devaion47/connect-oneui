"""scripts/ota_patch.py의 호스트 테스트. 작은 ext4 이미지로 공개용 업데이트를 만들고, 삼성 파일의 내용이 섞이지 않는지, 단말
쪽 프로그램(templates/ota)이 그것을 폴더 없는 서버에서 받아 설치하는지 본다."""
import io
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT)]
from ext4_writer import Node, write_image  # noqa: E402
import ota_format  # noqa: E402
import ota_keys  # noqa: E402
import ota_patch  # noqa: E402
from tests import test_ota_app  # noqa: E402
from tests.test_ota_device import Device, jdk  # noqa: E402

LABEL = b"u:object_r:system_file:s0\0"
NOISE = random.Random(3)
APK, TEXT, OURS = NOISE.randbytes(700_000), b"".join(b"(allow a%d b (file (read)))\n" % i for i in range(9000)), NOISE.randbytes(50_000)


def edited(data, at, new):
    return data[:at] + new + data[at + len(new):]


BASE = {"/system/app/Samsung.apk": APK, "/system/etc/policy.cil": TEXT, "/system/etc/same.txt": b"same"}
A = BASE | {"/system/app/Samsung.apk": edited(APK, 300_000, b"FIRST"), "/system/bin/npay-tool": OURS}
B = A | {"/system/app/Samsung.apk": edited(APK, 500_001, b"SECOND"),  # 앞에서 고친 곳은 원래대로 돌린다
         "/system/etc/policy.cil": TEXT[:100_000] + b"(allow npay_boot c (file (read)))\n" + TEXT[100_000:],  # 뒤가 모두 밀린다
         "/system/bin/npay-tool": OURS[:20_000] + b"new code" + OURS[20_000:], "/system/etc/npay-more.txt": b"more\n" * 300}


class PatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.pem = Path(folder.name) / "ota.pem"
        cls.key = ota_keys.create(cls.pem, bits=2048)

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def image(self, name, files):
        root = Node(0o040755, 0, 0, {"selinux": LABEL})
        for path, data in files.items():
            node = root
            *folders, last = path.encode().strip(b"/").split(b"/")
            for part in folders:
                node = node.children.setdefault(part, Node(0o040755, 0, 0, {"selinux": LABEL}))
            node.children[last] = Node(0o100644, 0, 0, {"selinux": LABEL}, data, len(data))
        path = self.tmp / name / "system.img"
        path.parent.mkdir()
        write_image(root, path, 1 << 20)
        return path

    def build(self, name, files, version, **changed):
        size, sha, _ = ota_format.fingerprint(self.image(name, files))
        info = {"version": version, "device": "npay", "rom": "oneui-9", "base": "CZK3", "key": ota_keys.key_id(ota_keys.public_der(self.key)),
                "server": "https://example.com/latest/"} | changed
        (self.tmp / name / "manifest.json").write_text(json.dumps({
            "variant": "oneui-9-full", "system_bytes": size, "system_sha256": sha, "build_id": name, "options": {}, "ota": info}))
        return self.tmp / name

    def publish(self, new=None, old=None):
        """A에서 B로 가는 업데이트를 만든다. (보고, 폴더, 목록)"""
        base = self.image("base", BASE)
        old, new, out = old or self.build("A", A, 202612220900), new or self.build("B", B, 202612231030), self.tmp / "out"
        report = ota_patch.publish(new, [old], base, out, self.pem, "바뀐 점")
        return report, out, ota_format.read_index(ota_format.split_index((out / "update.txt").read_bytes())[0])

    def test_only_new_bytes_are_published(self):
        report, out, index = self.publish()
        (size, literal), = report.values()
        self.assertLess(size, 4000)
        self.assertEqual(set(literal), {"/system/app/Samsung.apk", "/system/etc/policy.cil", "/system/bin/npay-tool", "/system/etc/npay-more.txt"})
        self.assertLess(literal["/system/app/Samsung.apk"], 20)
        self.assertLess(literal["/system/etc/policy.cil"], 60)
        self.assertNotIn("full", index)
        delta, = (value.split() for name, value in index.items() if name.startswith("delta."))
        plan = ota_format.read_plan((out / f"{delta[0]}.txt").read_bytes())
        self.assertEqual({p.name for p in out.iterdir()}, {"update.txt", f"{delta[0]}.txt"} | {f"{name}.bin" for _, name in plan["parts"]})
        inside = b"".join(ota_format.zlib.decompress((out / f"{plan['parts'][op[3]][1]}.bin").read_bytes()[op[4]:op[4] + op[5]])
                          for op in plan["ops"] if op[0] == "data")
        for original in (APK, TEXT):  # 원본의 64바이트 토막은 하나도 없다
            self.assertFalse([i for i in range(0, len(original) - 64, 64) if original[i:i + 64] in inside])

    def test_samsung_content_stops_it(self):
        """우리 이름이 아닌 새 파일, 다른 펌웨어의 것으로 바꾼 파일, 뺐던 것을 되살린 파일."""
        gone = {path: data for path, data in A.items() if path != "/system/etc/policy.cil"}
        for name, old, new in (("unknown", A, B | {"/system/app/Other.apk": NOISE.randbytes(9000)}),
                               ("replaced", A, B | {"/system/app/Samsung.apk": NOISE.randbytes(700_000)}), ("back", gone, B)):
            with self.subTest(name):
                self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
                with self.assertRaises(ota_format.OtaError):
                    self.publish(self.build("B", new, 202612231030), self.build("A", old, 202612220900))
                self.assertFalse((self.tmp / "out").exists())

    def test_builds_that_cannot_get_it(self):
        for changed in ({"base": "CZK4"}, {"key": "0" * 16}, {"rom": "other"}, {"version": 202612240000}):
            with self.subTest(changed):
                self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
                with self.assertRaises(ota_format.OtaError):
                    self.publish(old=self.build("A", A, **{"version": 202612220900} | changed))

    def test_first_release_has_only_the_list(self):
        base, new, out = self.image("base", BASE), self.build("B", B, 202612231030), self.tmp / "out"
        self.assertEqual(ota_patch.publish(new, [], base, out, self.pem), {})
        self.assertEqual([p.name for p in out.iterdir()], ["update.txt"])
        with self.assertRaises(ota_format.OtaError):  # 이미 든 것이 있는 폴더에는 쓰지 않는다
            ota_patch.publish(new, [], base, out, self.pem)

    def test_match(self):
        old = NOISE.randbytes(5000)
        for new in (old, b"", old[1000:] + old[:1000], old[:77] + b"x" + old[77:], b"y" * 40 + old[3:4000] + b"z", NOISE.randbytes(300)):
            rows, at = ota_patch.match(old, new), 0
            for size, place in rows:
                self.assertTrue(place is None or old[place:place + size] == new[at:at + size])
                at += size
            self.assertEqual(at, len(new))
        self.assertEqual(ota_patch.match(old, old), [(5000, 0)])

    def test_damaged_commands(self):
        old = io.BytesIO(bytes(range(256)) * 32)
        good = ota_patch.encode([(3, None), (4093, 5)], b"abc" + bytes(4093))
        self.assertEqual(ota_format.patched(good, 4096, old)[:5], b"abc\x05\x06")
        for bad in (good[:-1], good + b"\0", b"", b"\0\0\0", b"\xff" * 12, ota_patch.encode([(3, None), (4093, 5000)], b"abc" + bytes(4093)),
                    ota_patch.encode([(3, None), (4094, 5)], b"abc" + bytes(4094))):
            with self.subTest(bad[:12]), self.assertRaises(ota_format.OtaError):
                ota_format.patched(bad, 4096, old)

    @unittest.skipIf(os.name == "nt" or not jdk("javac") or not jdk("java"), "JDK나 단말의 셸이 없다")
    def test_device_downloads_and_installs_it(self):
        test_ota_app.AppTest.setUpClass()
        self.addCleanup(test_ota_app.AppTest.doClassCleanups)
        world = test_ota_app.AppTest.world
        self.pem, self.key = self.tmp / "ota.pem", world.key
        self.pem.write_bytes(world.key.export_key())
        _, out, index = self.publish()
        world.images = {name: (self.tmp / name / "system.img").read_bytes() for name in "AB"}
        world.sums = {name: json.loads((self.tmp / name / "manifest.json").read_text())["system_sha256"] for name in "AB"}
        world.site, world.index = out, index
        server = test_ota_app.Server(out)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        world.server = server.url

        def device(**changed):
            with mock.patch.object(Device, "fetch"), mock.patch("tests.test_ota_device.SIZE", len(world.images["A"])):
                made = Device(world, Path(self.enterContext(tempfile.TemporaryDirectory())))
            made.release("A", flat="yes", **changed)
            for path in made.box.iterdir():
                path.unlink()
            return made

        d = device()
        app = self.app(d)
        app("check")
        self.assertEqual(app("download"), ("READY", ""))
        self.assertFalse([path for path, *_ in server.asked if "/" in path])
        self.assertEqual(d.install(), 0, d.error)
        self.assertEqual((d.power_on(), d.holds(d.system)), (("B", True), "B"))
        changed = device()  # 손으로 고친 system에는 맞는 것이 없다
        for path in d.box.iterdir():
            shutil.copy(path, changed.box)
        with open(changed.system, "r+b") as f:
            f.seek(900_000)
            f.write(b"changed by hand")
        self.assertEqual((changed.install(), changed.state()), (1, "failed needs_pc"))
        unknown = self.app(device(version=202612010000))  # 목록에 없는 버전
        unknown("check")
        self.assertEqual(unknown("download")[1], "needs_pc")

    def app(self, device):
        self.classes = test_ota_app.AppTest.classes
        return test_ota_app.App(self, device)


if __name__ == "__main__":
    unittest.main()
