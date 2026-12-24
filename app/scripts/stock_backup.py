#!/usr/bin/env python3
"""언락 전 USER 사본에서 install_rom.py가 요구하는 순정 A 슬롯 백업 파일을 만든다.

emmc_user_full.bin의 GPT에서 super를 찾아 LP 메타데이터 슬롯 0을 체크섬까지 확인하고,
lpdump 형식의 lpdump-a.txt, 순정 logical system_a 전체인 stock-system_a.img, device.json을
쓰고 SHA256SUMS에 새 파일의 해시를 덧붙인다. 기기에는 접근하지 않는다.
"""
import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.i18n import t  # noqa: E402
from brom_unlock import gpt_partitions, region  # noqa: E402
from build_rom import digest  # noqa: E402
from install_rom import BACKUPS, PRODUCT, group_members, stock_system_size  # noqa: E402

SECTOR = 512
GEOMETRY_MAGIC, HEADER_MAGIC = 0x616C4467, 0x414C5030
PARTITION_FLAGS = ((1, "readonly"), (2, "slot-suffixed"), (4, "updated"), (8, "disabled"))
NEW_FILES = ("lpdump-a.txt", "stock-system_a.img", "device.json")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def name(raw):
    return raw.split(b"\0", 1)[0].decode("ascii")


def flags(value, table):
    return ",".join(label for bit, label in table if value & bit) or "none"


def lp_metadata(image, base, slot):
    """super(이미지 안의 base 오프셋)에서 LP 메타데이터 한 슬롯을 읽어 체크섬을 확인한다."""
    geometry = region(image, base + 4096, 4096)
    magic, size = struct.unpack_from("<II", geometry)
    max_size, slots, _block = struct.unpack_from("<III", geometry, 40)
    require(magic == GEOMETRY_MAGIC and 52 <= size <= 4096, t("stock_backup.lp.no_geometry"))
    require(hashlib.sha256(geometry[:8] + bytes(32) + geometry[40:size]).digest() == geometry[8:40],
            t("stock_backup.lp.geometry_checksum"))
    require(region(image, base + 8192, 4096) == geometry, t("stock_backup.lp.geometry_copies"))
    require(0 <= slot < slots, t("stock_backup.lp.no_slot"))
    raw = region(image, base + 12288 + max_size * slot, max_size)
    magic, major, minor, header_size = struct.unpack_from("<IHHI", raw)
    require(magic == HEADER_MAGIC and major == 10 and 128 <= header_size <= 256, t("stock_backup.lp.no_header"))
    tables_size, = struct.unpack_from("<I", raw, 44)
    require(header_size + tables_size <= max_size, t("stock_backup.lp.size"))
    require(hashlib.sha256(raw[:12] + bytes(32) + raw[44:header_size]).digest() == raw[12:44],
            t("stock_backup.lp.header_checksum"))
    tables = raw[header_size:header_size + tables_size]
    require(hashlib.sha256(tables).digest() == raw[48:80], t("stock_backup.lp.table_checksum"))

    def table(index, layout, minimum):
        offset, count, entry = struct.unpack_from("<III", raw, 80 + 12 * index)
        require(entry >= minimum and offset + count * entry <= tables_size, t("stock_backup.lp.table_range"))
        return [struct.unpack_from(layout, tables, offset + i * entry) for i in range(count)]

    extents = table(1, "<QIQI", 24)
    groups = [(name(n), f, limit) for n, f, limit in table(2, "<36sIQ", 48)]
    devices = [(first, device_size, name(n), f) for first, _a, _o, device_size, n, f in table(3, "<QIIQ36sI", 64)]
    partitions = []
    for raw_name, attributes, first, count, group in table(0, "<36sIIII", 52):
        require(first + count <= len(extents) and group < len(groups), t("stock_backup.lp.partition_range"))
        partitions.append((name(raw_name), attributes, groups[group][0], extents[first:first + count]))
    header_flags = struct.unpack_from("<I", raw, 128)[0] if minor >= 2 and header_size >= 132 else 0
    return {"version": (major, minor), "size": header_size + tables_size, "max_size": max_size,
            "slots": slots, "header_flags": header_flags, "partitions": partitions, "groups": groups,
            "devices": devices}


def lpdump_text(meta, slot):
    """AOSP lpdump의 텍스트 출력과 같은 형식으로 쓴다."""
    rule = "------------------------"
    out = [f"Slot {slot}:", "Metadata version: %d.%d" % meta["version"], f"Metadata size: {meta['size']} bytes",
           f"Metadata max size: {meta['max_size']} bytes", f"Metadata slot count: {meta['slots']}",
           "Header flags: " + flags(meta["header_flags"], ((1, "virtual_ab_device"),)), "Partition table:", rule]
    layout = []
    for partition, attributes, group, extents in meta["partitions"]:
        out += [f"  Name: {partition}", f"  Group: {group}", "  Attributes: " + flags(attributes, PARTITION_FLAGS),
                "  Extents:"]
        sector = 0
        for sectors, kind, target, source in extents:
            require(kind in (0, 1) and sectors > 0, t("stock_backup.lp.extent_kind"))
            last = sector + sectors - 1
            if kind:
                out.append(f"    {sector} .. {last} zero")
            else:
                require(source < len(meta["devices"]), t("stock_backup.lp.extent_device"))
                device = meta["devices"][source][2]
                out.append(f"    {sector} .. {last} linear {device} {target}")
                layout.append((device, target, sectors, partition))
            sector = last + 1
        out.append(rule)
    out += ["Super partition layout:", rule]
    out += [f"{device}: {start} .. {start + sectors}: {partition} ({sectors} sectors)"
            for device, start, sectors, partition in sorted(layout)]
    out += [rule, "Block device table:", rule]
    for first, size, device, device_flags in meta["devices"]:
        out += [f"  Partition name: {device}", f"  First sector: {first}", f"  Size: {size} bytes",
                "  Flags: " + flags(device_flags, ((1, "slot-suffixed"),)), rule]
    out += ["Group table:", rule]
    for group, group_flags, limit in meta["groups"]:
        out += [f"  Name: {group}", f"  Maximum size: {limit} bytes",
                "  Flags: " + flags(group_flags, ((1, "slot-suffixed"),)), rule]
    return "\n".join(out) + "\n"


def copy_partition(image, base, super_size, meta, partition, target):
    """logical 파티션의 extent를 순서대로 이어 붙여 쓴다. zero extent는 0으로 채운다."""
    matches = [extents for found, _a, _g, extents in meta["partitions"] if found == partition]
    require(len(matches) == 1 and matches[0], t("stock_backup.lp.partition_missing", partition=partition))
    with open(image, "rb") as source, open(target, "xb") as out:
        for sectors, kind, start, device in matches[0]:
            remaining = sectors * SECTOR
            if kind:
                out.seek(remaining, 1)
                out.truncate()
                continue
            require(meta["devices"][device][2] == "super" and (start + sectors) * SECTOR <= super_size,
                    t("stock_backup.lp.extent_outside"))
            source.seek(base + start * SECTOR)
            while remaining:
                chunk = source.read(min(remaining, 8 << 20))
                require(chunk, t("stock_backup.copy.truncated"))
                out.write(chunk)
                remaining -= len(chunk)


def main():
    parser = argparse.ArgumentParser(description=t("stock_backup.help.description"))
    parser.add_argument("--session", type=Path, required=True, metavar="DIR", help=t("stock_backup.help.session"))
    parser.add_argument("--serial", required=True, help=t("stock_backup.help.serial"))
    args = parser.parse_args()
    session, user = args.session, args.session / "emmc_user_full.bin"
    existing = [found for found in NEW_FILES if (session / found).exists()]
    require(not existing, t("stock_backup.exists", files=", ".join(existing)))
    sums = session / "SHA256SUMS"
    recorded = {line.split(maxsplit=1)[1].lstrip("*") for line in sums.read_text(encoding="utf-8").splitlines() if line.strip()}
    require(recorded.isdisjoint(NEW_FILES), t("stock_backup.sums_has_new"))
    missing = sorted(set(BACKUPS) - set(NEW_FILES) - recorded)
    require(not missing, t("stock_backup.sums_missing", files=", ".join(missing)))

    partitions, _backup = gpt_partitions(user)
    require("super" in partitions, t("stock_backup.no_super"))
    base, super_size = partitions["super"]
    meta = lp_metadata(user, base, 0)
    text = lpdump_text(meta, 0)
    size = stock_system_size(text)
    members, limit = group_members(text)
    (session / "lpdump-a.txt").write_text(text, encoding="utf-8")
    copy_partition(user, base, super_size, meta, "system_a", session / "stock-system_a.img")
    require((session / "stock-system_a.img").stat().st_size == size, t("stock_backup.size_mismatch"))
    (session / "device.json").write_text(json.dumps({"serial": args.serial, "product": PRODUCT}) + "\n", encoding="utf-8")
    with sums.open("a", encoding="utf-8") as out:
        for found in NEW_FILES:
            out.write(f"{digest(session / found)}  {found}\n")
    print(t("stock_backup.done.super", offset=f"{base:#x}", size=f"{super_size:,}", version=f"{meta['version'][0]}.{meta['version'][1]}"))
    print(t("stock_backup.done.system", size=f"{size:,}"))
    print(t("stock_backup.done.group", members=", ".join(members), limit=f"{limit:,}"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, struct.error, UnicodeDecodeError) as exc:
        sys.exit(t("stock_backup.failed", error=exc))
