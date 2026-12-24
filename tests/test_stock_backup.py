import contextlib
import hashlib
import io
import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.i18n import set_language  # noqa: E402
import install_rom as rom
import stock_backup as stock

SUPER_LBA, SUPER_SIZE, MAX_SIZE = 2048, 8 << 20, 4096
SYSTEM = bytes(range(256)) * 6  # 3 sectors


def lp_name(text):
    return text.encode().ljust(36, b"\0")


def super_image():
    """system_a가 linear 2섹터 + zero 1섹터 + linear 1섹터인 LP 이미지."""
    partitions = (struct.pack("<36sIIII", lp_name("system_a"), 1, 0, 3, 1) +
                  struct.pack("<36sIIII", lp_name("vendor_a"), 1, 3, 1, 1) +
                  struct.pack("<36sIIII", lp_name("system_b"), 1, 4, 0, 2))
    extents = (struct.pack("<QIQI", 2, 0, 2048, 0) + struct.pack("<QIQI", 1, 1, 0, 0) +
               struct.pack("<QIQI", 1, 0, 4096, 0) + struct.pack("<QIQI", 8, 0, 6144, 0))
    groups = b"".join(struct.pack("<36sIQ", lp_name(n), 0, limit)
                      for n, limit in (("default", 0), ("main_a", SUPER_SIZE - 4096), ("main_b", SUPER_SIZE - 4096)))
    devices = struct.pack("<QIIQ36sI", 2048, 4096, 0, SUPER_SIZE, lp_name("super"), 0)
    tables = partitions + extents + groups + devices
    header = bytearray(256)
    struct.pack_into("<IHHI", header, 0, stock.HEADER_MAGIC, 10, 2, 256)
    struct.pack_into("<I", header, 44, len(tables))
    header[48:80] = hashlib.sha256(tables).digest()
    offset = 0
    for index, (data, entry) in enumerate(((partitions, 52), (extents, 24), (groups, 48), (devices, 64))):
        struct.pack_into("<III", header, 80 + 12 * index, offset, len(data) // entry, entry)
        offset += len(data)
    struct.pack_into("<I", header, 128, 1)
    header[12:44] = hashlib.sha256(bytes(header)).digest()
    geometry = bytearray(4096)
    struct.pack_into("<II", geometry, 0, stock.GEOMETRY_MAGIC, 52)
    struct.pack_into("<III", geometry, 40, MAX_SIZE, 1, 4096)
    geometry[8:40] = hashlib.sha256(bytes(geometry[:52])).digest()
    image = bytearray(SUPER_SIZE)
    image[4096:8192] = image[8192:12288] = geometry
    image[12288:12288 + len(header) + len(tables)] = bytes(header) + tables
    image[2048 * 512:2048 * 512 + 1024] = SYSTEM[:1024]
    image[4096 * 512:4096 * 512 + 512] = SYSTEM[1024:]
    return bytes(image)


def user_image(path, content):
    """super 하나만 든 GPT 디스크."""
    entry = b"\x01" * 32 + struct.pack("<QQQ", SUPER_LBA, SUPER_LBA + len(content) // 512 - 1, 0)
    entries = (entry + "super".encode("utf-16le").ljust(72, b"\0")).ljust(128 * 4, b"\0")
    header = bytearray(92)
    struct.pack_into("<8sII", header, 0, b"EFI PART", 0x10000, 92)
    struct.pack_into("<QIII", header, 72, 2, 4, 128, zlib.crc32(entries))
    struct.pack_into("<I", header, 16, zlib.crc32(bytes(header)))
    with open(path, "wb") as out:
        out.seek(0x200)
        out.write(header)
        out.seek(0x400)
        out.write(entries)
        out.seek(SUPER_LBA * 512)
        out.write(content)


class StockBackup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        set_language("ko")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = Path(tmp.name)
        self.user = self.session / "emmc_user_full.bin"
        user_image(self.user, super_image())
        recorded = set(rom.BACKUPS) - set(stock.NEW_FILES)
        (self.session / "SHA256SUMS").write_text("".join(f"{'0' * 64}  {name}\n" for name in sorted(recorded)))

    def run_main(self, serial="fixture-serial"):
        out = io.StringIO()
        with patch.object(sys, "argv", ["stock_backup.py", "--session", str(self.session), "--serial", serial]), \
                contextlib.redirect_stdout(out):
            stock.main()
        return out.getvalue()

    def test_files_match_install_expectations(self):
        out = self.run_main()
        layout = (self.session / "lpdump-a.txt").read_text()
        self.assertIn("    0 .. 1 linear super 2048\n    2 .. 2 zero\n    3 .. 3 linear super 4096\n", layout)
        self.assertIn("Header flags: virtual_ab_device\n", layout)
        self.assertIn("super: 2048 .. 2050: system_a (2 sectors)\n", layout)
        self.assertEqual(rom.stock_system_size(layout), 2048)
        self.assertEqual(rom.group_members(layout), (["system_a", "vendor_a"], SUPER_SIZE - 4096))
        self.assertEqual((self.session / "stock-system_a.img").read_bytes(),
                         SYSTEM[:1024] + bytes(512) + SYSTEM[1024:])
        self.assertEqual(json.loads((self.session / "device.json").read_text()),
                         {"serial": "fixture-serial", "product": rom.PRODUCT})
        sums = dict(reversed(line.split("  ")) for line in (self.session / "SHA256SUMS").read_text().splitlines())
        self.assertEqual(set(sums), set(rom.BACKUPS))
        for name in stock.NEW_FILES:
            self.assertEqual(sums[name], hashlib.sha256((self.session / name).read_bytes()).hexdigest())
        self.assertEqual(sums["seccfg-before.bin"], "0" * 64)  # 보존 시점의 기록은 그대로 둔다.
        self.assertIn("2,048바이트", out)

    def test_existing_files_are_kept(self):
        (self.session / "device.json").write_text("kept")
        with self.assertRaisesRegex(ValueError, "덮어쓰지 않아요"):
            self.run_main()
        self.assertEqual((self.session / "device.json").read_text(), "kept")
        self.assertFalse((self.session / "stock-system_a.img").exists())

    def test_tampered_metadata_is_rejected(self):
        for offset, message in ((SUPER_LBA * 512 + 12288 + 256 + 40, "테이블 체크섬"),
                                (SUPER_LBA * 512 + 12288 + 100, "헤더 체크섬"),
                                (SUPER_LBA * 512 + 4096 + 44, "geometry 체크섬")):
            with self.subTest(message):
                user_image(self.user, super_image())
                with open(self.user, "r+b") as image:
                    image.seek(offset)
                    image.write(b"\xa5")
                with self.assertRaisesRegex(ValueError, message):
                    self.run_main()
                self.assertFalse((self.session / "lpdump-a.txt").exists())

    def test_requires_recorded_backup_digests(self):
        (self.session / "SHA256SUMS").write_text(f"{'0' * 64}  emmc_boot1.bin\n")
        with self.assertRaisesRegex(ValueError, "보존 시점의 해시가 없어요"):
            self.run_main()


if __name__ == "__main__":
    unittest.main()
