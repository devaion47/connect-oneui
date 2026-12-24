"""scripts/ota_format.py와 ota_keys.py의 호스트 테스트. 작은 이미지를 꾸러미로 만들고 옛 이미지에서 다시 만들어 본다."""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT)]
import ota_format as ota  # noqa: E402
import ota_keys  # noqa: E402

BLOCK = ota.BLOCK
ZERO = bytes(BLOCK)


def noise(n):
    """n마다 다르고 압축되지 않는 블록."""
    return hashlib.shake_256(b"block %d" % n).digest(BLOCK)


def words(n):
    """n마다 다르고 잘 압축되는 블록."""
    return (b"line %d\n" % n * BLOCK)[:BLOCK]


OLD = [noise(n) for n in range(100)] + [words(n) for n in range(100)]
# 그대로 둔 것, 자리를 옮긴 것, 0, 새 것, 짧은 0, 짧게 옮긴 것, 끝의 그대로 둔 것
NEW = (OLD[:50] + OLD[100:120] + [ZERO] * 20 + [words(n) for n in range(500, 530)] + [ZERO] * 2 + OLD[60:65]
       + [noise(n) for n in range(700, 710)] + OLD[137:200])


class PackageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def image(self, name, blocks):
        path = self.tmp / name
        path.write_bytes(b"".join(blocks))
        return path, *ota.fingerprint(path)

    def package(self, old, new, folder="site", **kw):
        """old에서 new로 가는 꾸러미를 만들고 (계획, 폴더, write_plan의 값)을 돌려준다. old가 None이면 전체 꾸러미다."""
        image, size, sha, table = self.image("new.img", new)
        source, before = None, b""
        if old is not None:
            _, old_size, old_sha, before = self.image("old.img", old)
            source = old_size, old_sha
        made = ota.write_plan(image, size, sha, ota.difference(before, table), source, self.tmp / folder, **kw)
        return ota.read_plan((self.tmp / folder / "plans" / f"{made[0]}.txt").read_bytes()), self.tmp / folder, made

    def replayed(self, plan, folder, old):
        """계획이 old에서 만드는 블록들의 해시."""
        return ota.replay(plan, ota.block_hashes(b"".join(old or [])), lambda name: (folder / "parts" / f"{name}.bin").read_bytes())

    def test_fingerprint(self):
        path, size, sha, table = self.image("a.img", OLD)
        data = path.read_bytes()
        self.assertEqual((size, sha), (len(data), hashlib.sha256(data).hexdigest()))
        self.assertEqual(table[:ota.HASH], hashlib.sha256(OLD[0]).digest()[:ota.HASH])
        self.assertEqual(len(table), len(OLD) * ota.HASH)
        for bad in (b"", b"x" * (BLOCK + 1)):
            path.write_bytes(bad)
            with self.assertRaises(ota.OtaError):
                ota.fingerprint(path)

    def test_difference_names_what_changed(self):
        runs = ota.difference(self.image("old.img", OLD)[3], self.image("new.img", NEW)[3])
        self.assertEqual([tuple(run) for run in runs],
                         [("keep", 0, 50, 0), ("copy", 50, 20, 100), ("zero", 70, 20, 0), ("data", 90, 47, 0), ("keep", 137, 63, 137)])

    def test_delta_makes_the_new_image(self):
        plan, folder, (name, plan_bytes, download) = self.package(OLD, NEW)
        self.assertEqual(self.replayed(plan, folder, OLD), ota.block_hashes(b"".join(NEW)))
        self.assertEqual((folder / "plans" / f"{name}.txt").stat().st_size, plan_bytes)
        self.assertEqual(download, sum(f.stat().st_size for f in (folder / "parts").iterdir()))
        self.assertLess(download, 47 * BLOCK)
        self.assertEqual({f.name for f in folder.rglob("*") if f.is_file()}, {f"{name}.txt"} | {f"{part}.bin" for _, part in plan["parts"]})

    def test_delta_needs_the_right_old_image(self):
        plan, folder, _ = self.package(OLD, NEW)
        self.assertNotEqual(self.replayed(plan, folder, [noise(9999)] + OLD[1:]), ota.block_hashes(b"".join(NEW)))

    def test_full_package_needs_no_old_image(self):
        plan, folder, _ = self.package(None, NEW, slices=True)
        self.assertEqual(plan["source"], (0, "-"))
        self.assertFalse({op[0] for op in plan["ops"]} & {"keep", "copy"})
        self.assertEqual(self.replayed(plan, folder, None), ota.block_hashes(b"".join(NEW)))

    def test_same_input_gives_the_same_files(self):
        first, second = (self.package(OLD, NEW, folder)[2] for folder in ("a", "b"))
        self.assertEqual(first, second)

    def test_full_package_reuses_unchanged_parts(self):
        with mock.patch.multiple(ota, PART_BYTES=32 * BLOCK, OP_BLOCKS=8):
            before = set(self.package(None, NEW, slices=True)[1].rglob("*"))
            changed = NEW[:40] + [noise(12345)] + NEW[41:]
            plan, folder, _ = self.package(None, changed, slices=True)
            self.assertEqual(self.replayed(plan, folder, None), ota.block_hashes(b"".join(changed)))
        self.assertEqual(sorted(p.parent.name for p in set(folder.rglob("*")) - before), ["parts", "plans"])  # 바뀐 블록이 든 조각 하나와 계획

    def test_parts_stay_small(self):
        with mock.patch.multiple(ota, PART_BYTES=16 * BLOCK, OP_BLOCKS=8):
            for slices in (False, True):
                plan, _, _ = self.package(None, [noise(n) for n in range(100)], f"s{slices}", slices=slices)
                self.assertGreater(len(plan["parts"]), 5)
                self.assertLessEqual(max(size for size, _ in plan["parts"]), 16 * BLOCK)

    def test_same_part_twice_is_downloaded_once(self):
        blocks = [noise(n) for n in range(16)] * 2
        with mock.patch.multiple(ota, PART_BYTES=16 * BLOCK, OP_BLOCKS=8):
            plan, folder, (_, _, download) = self.package(None, blocks, slices=True)
            self.assertEqual(self.replayed(plan, folder, None), ota.block_hashes(b"".join(blocks)))
        self.assertEqual([len(plan["parts"]), len({h for _, h in plan["parts"]}), download], [2, 1, 16 * BLOCK])

    def test_damaged_part_is_refused(self):
        plan, folder, _ = self.package(OLD, NEW)
        part = next((folder / "parts").iterdir())
        good = part.read_bytes()
        for bad in (good[:-1], good + b"x", bytes([good[0] ^ 1]) + good[1:]):
            part.write_bytes(bad)
            with self.assertRaisesRegex(ota.OtaError, "part hash"):
                self.replayed(plan, folder, OLD)

    def test_unpack_checks_the_size(self):
        method, body = ota.pack(words(1))
        self.assertEqual((method, ota.unpack(("data", 0, 1, 0, 0, len(body), method), body)), ("zlib", words(1)))
        self.assertEqual(ota.pack(noise(1))[0], "raw")
        for op, part in ((("data", 0, 2, 0, 0, len(body), method), body), (("data", 0, 1, 0, 0, len(body) - 1, method), body),
                         (("data", 0, 1, 0, 0, len(body) + 4, method), body + b"more"), (("data", 0, 1, 0, 0, BLOCK - 1, "raw"), noise(1))):
            with self.assertRaises((ota.OtaError, ota.zlib.error)):
                ota.unpack(op, part)

    def test_plan_is_checked(self):
        _, folder, (name, *_) = self.package(OLD, NEW)
        text = (folder / "plans" / f"{name}.txt").read_text(encoding="ascii")
        ota.read_plan(text.encode())
        for old, new in (("npay-ota-plan 1", "npay-ota-plan 2"), ("keep 0 50\n", ""), ("keep 0 50\n", "keep 0 51\n"),
                         ("keep 0 50\n", "keep 0 50\nkeep 0 50\n"), ("copy 50 20 100", "copy 50 20 190"), ("zero 70 20", "zero 70 020"),
                         ("zero 70 20", "zero 70 -20"), ("zero 70 20", "wipe 70 20"), ("data 90 47 0", "data 90 47 1"),
                         ("data 90 47 0 0", "data 90 47 0 9999999"), ("keep 137 63\n", ""), ("keep 137 63\n", "keep 137 63"),
                         (f"target {len(NEW) * BLOCK}", f"target {len(NEW) * BLOCK - BLOCK}"), ("\nkeep 0 50", "\npart 5 " + "z" * 64 + "\nkeep 0 50")):
            self.assertIn(old, text)
            with self.subTest(new=new), self.assertRaises((ota.OtaError, ValueError)):
                ota.read_plan(text.replace(old, new, 1).encode())


class IndexTest(unittest.TestCase):
    FIELDS = [("version", 2026122301), ("notes.ko", "첫 줄\n둘째 줄 \\ 끝"), ("full", "a b c")]

    def setUp(self):
        self.text = ota.index_text(self.FIELDS).encode()
        self.line = b"signature." + b"0" * 16 + b"=QUJD\n"

    def test_values_come_back(self):
        signed, signatures = ota.split_index(self.text + self.line)
        self.assertEqual((signed, signatures), (self.text, {"0" * 16: "QUJD"}))
        self.assertEqual(ota.read_index(signed), {name: str(value) for name, value in self.FIELDS})
        self.assertEqual(self.text.count(b"\n"), len(self.FIELDS) + 1)  # 값의 줄바꿈이 줄을 늘리지 않는다

    def test_only_signatures_may_follow_a_signature(self):
        for data in (b"", self.text, self.text + self.line[:-1], self.text + self.line + b"version=9\n",
                     self.text + b"signature.xyz=QUJD\n", self.text + self.line + b"\n", self.text + self.line + b"x" * (300 << 10)):
            with self.subTest(end=data[-20:]), self.assertRaises(ota.OtaError):
                ota.split_index(data)

    def test_index_lines_are_strict(self):
        for data in (self.text.replace(b"index 1", b"index 2"), self.text + b"no mark\n", self.text + b"version=1\n",
                     self.text + b"BAD NAME=1\n", self.text[:-1]):
            with self.subTest(end=data[-20:]), self.assertRaises(ota.OtaError):
                ota.read_index(data)
        for name, value in (("signature.a", "1"), ("a b", "1"), ("a", "\x07")):
            with self.subTest(name=name), self.assertRaises(ota.OtaError):
                ota.index_text([(name, value)])


class KeyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.path = Path(cls.folder.name) / "keys" / "ota.pem"
        cls.key = ota_keys.create(cls.path, bits=2048)  # 실제 키는 4096이다. 만드는 데 오래 걸려 테스트에서는 줄인다

    def test_signature_belongs_to_one_key_and_one_text(self):
        der = ota_keys.public_der(ota_keys.load(self.path))
        signature = ota_keys.sign(self.key, b"text")
        self.assertTrue(ota_keys.verify(der, b"text", signature))
        self.assertFalse(ota_keys.verify(der, b"text2", signature))
        self.assertFalse(ota_keys.verify(der, b"text", "not base64"))
        other = ota_keys.RSA.generate(2048)
        self.assertFalse(ota_keys.verify(ota_keys.public_der(other), b"text", signature))
        self.assertEqual(ota_keys.sign(self.key, b"text"), signature)
        self.assertRegex(ota_keys.key_id(der), "^[0-9a-f]{16}$")
        self.assertRegex(ota_keys.folder(self.key), "^[0-9a-f]{32}$")
        self.assertEqual(ota_keys.folder(self.key), ota_keys.folder(ota_keys.load(self.path)))
        self.assertNotEqual(ota_keys.folder(self.key), ota_keys.folder(other))

    def test_key_file_is_private_and_never_overwritten(self):
        before = self.path.read_bytes()
        self.assertTrue(before.startswith(b"-----BEGIN PRIVATE KEY-----"))
        with self.assertRaises(FileExistsError):
            ota_keys.create(self.path, bits=2048)
        self.assertEqual(self.path.read_bytes(), before)
        if os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_half_written_key_is_not_left_behind(self):
        """디스크가 가득 차 쓰다 만 파일이 남으면, 다음부터 '이미 있는 키'로 보여 다시 만들지도 가져오지도 못한다."""
        path = Path(self.folder.name) / "full" / "ota.pem"
        real = os.fdopen

        def full(fd, mode):
            f = real(fd, mode)
            f.write = mock.Mock(side_effect=OSError(28, "No space left on device"))
            return f

        with mock.patch.object(ota_keys.os, "fdopen", full), self.assertRaises(OSError):
            ota_keys.main([str(path), "--from", str(self.path)])
        self.assertFalse(path.exists())

    def test_id_without_a_file_does_not_make_a_key(self):
        path = Path(self.folder.name) / "wanted.pem"
        with self.assertRaisesRegex(ValueError, "--from"):
            ota_keys.main([str(path), "--id", "0" * 16])
        self.assertFalse(path.exists())

    def test_real_key_is_4096_bits(self):
        with mock.patch.object(ota_keys.RSA, "generate", return_value=self.key) as generate:
            ota_keys.create(Path(self.folder.name) / "other.pem")
        generate.assert_called_once_with(4096)


if __name__ == "__main__":
    unittest.main()
