#!/usr/bin/env python3
"""공개한 곳에 올릴 수 있는 무선 업데이트를 만든다. 삼성 파일의 내용은 담지 않는다.

바뀐 블록에는 삼성 파일의 내용이 섞여 있어 블록째 담을 수 없다. 옛 system에 없는 바이트만 담고(방식
patch, 형식은 ota_format.py) 나머지는 단말에 이미 있는 system에서 베낀다. 전체 꾸러미는 만들지 않으므로, 모르는 system이 깔린
단말은 PC로 설치해야 한다. 펌웨어 원본(--base)과 견주어 담으면 안 되는 것이 있으면 멈춘다.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.i18n import t  # noqa: E402
from ext4img import Ext4Image  # noqa: E402
import ota_format  # noqa: E402
from ota_format import BLOCK, HASH, OP_BLOCKS, PART_BYTES, require  # noqa: E402
import ota_keys  # noqa: E402

SEED = 32            # 옛 파일에서 같은 곳을 찾을 때 견주는 길이
RESUME = 8           # 바뀐 곳이 끝나고 다시 베끼기 시작하는 길이
OURS_LIMIT = 64 << 10    # 삼성 파일 하나를 고치며 새로 담아도 되는 크기. 다른 펌웨어의 파일로 통째로 바꾸면 넘는다
BASE_LIMIT = 4 << 10     # 그 가운데 원본에도 있는 내용. 고쳤던 곳을 되돌릴 때 조금 생긴다


def same(a, i, b, j):
    """a[i:]와 b[j:]가 앞에서부터 같은 길이."""
    n, step, most = 0, 64, min(len(a) - i, len(b) - j)
    while n < most:
        size = min(step, most - n)
        if a[i + n:i + n + size] == b[j + n:j + n + size]:
            n, step = n + size, step * 2
        elif size == 1:
            break
        else:
            step = max(1, size // 2)
            most = min(most, n + size)
    return n


def match(old, new, seeds=True):
    """new를 [(길이, old에서의 자리 또는 None)]으로 나눈다. None은 old에 없는 내용이다. seeds가 아니면 같은 자리만 본다."""
    index = {}
    if seeds:
        for i in range(0, len(old) - SEED + 1, SEED):
            index.setdefault(old[i:i + SEED], i)
    out, i, start, shift = [], 0, 0, 0
    while i < len(new):
        found = None
        for j in {i + shift: 0, i: 0}:
            if 0 <= j < len(old) and new[i:i + RESUME] == old[j:j + RESUME]:
                found = j
                break
        if found is None and seeds:
            found = index.get(new[i:i + SEED])
            while found is not None and i > start and found and new[i - 1] == old[found - 1]:
                i, found = i - 1, found - 1
        if found is None:
            i += 1
            continue
        n = same(new, i, old, found)
        if i > start:
            out.append((i - start, None))
        out.append((n, found))
        shift, i = found - i, i + n
        start = i
    if start < len(new):
        out.append((len(new) - start, None))
    return out


def varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    return bytes(out + bytes([n]))


def encode(rows, new):
    """[(길이, 옛 이미지에서의 자리 또는 None)] → 명령들: 새 바이트의 길이와 내용, 베낄 길이와 자리를 번갈아 적는다."""
    out, at, rows = bytearray(), 0, list(rows)
    while rows:
        fresh = rows.pop(0)[0] if rows[0][1] is None else 0
        out += varint(fresh) + new[at:at + fresh]
        at += fresh
        size, place = rows.pop(0) if rows and rows[0][1] is not None else (0, 0)
        out += varint(size) + varint(place)
        at += size
    require(at == len(new), "patch")
    return bytes(out)


def joined(rows):
    """이어지는 조각을 합친다."""
    out = []
    for size, place in rows:
        if out and (place is None and out[-1][1] is None or None not in (place, out[-1][1]) and out[-1][1] + out[-1][0] == place):
            out[-1] = (out[-1][0] + size, out[-1][1])
        elif size:
            out.append((size, place))
    return out


class Files:
    """이미지의 파일이 어느 블록에 있는지."""

    def __init__(self, image):
        self.fs = Ext4Image(image, read_only=True)
        self.nodes = {}

    def __enter__(self):
        def walk(folder, ino):
            for _, block in self.fs.dir_blocks(self.fs.inode(ino)):
                for _, child, _, _, kind, name in self.fs.entries(block):
                    path = f"{folder}/{name.decode()}"
                    if child and name not in (b".", b"..") and kind == 2:
                        walk(path, child)
                    elif child and kind == 1:
                        self.nodes[path] = child
        walk("", 2)
        return self

    def __exit__(self, *_):
        self.fs.close()

    def blocks(self, path):
        """[(파일 안의 블록, 이미지의 블록, 개수)]"""
        return [(first, place, n) for first, place, n, ready in self.fs.extents(self.fs.inode(self.nodes[path]))[0] if ready]

    def read(self, path):
        return self.fs.read_inode_data(self.fs.inode(self.nodes[path])) if path in self.nodes else None


def places(files, path, at, size):
    """파일 안의 [at, at + size)를 이미지에서의 [(길이, 자리)]로."""
    for first, place, n in files.blocks(path):
        low, high = max(at, first * BLOCK), min(at + size, (first + n) * BLOCK)
        if low < high:
            yield high - low, place * BLOCK + low - first * BLOCK


def changed(old, new, wanted):
    """바뀐 블록마다 (경로 또는 None, 옛 이미지에서 베낄 곳들)."""
    out = {}
    for path in new.nodes:
        mine = {place + i: first + i for first, place, n in new.blocks(path) for i in range(n) if place + i in wanted}
        if not mine:
            continue
        after, before = bytes(new.read(path)), old.read(path)
        before = bytes(before) if before is not None else b""
        numbers = {number: place for place, number in mine.items()}
        for first in sorted(n for n in numbers if n - 1 not in numbers):
            last = first
            while last + 1 in numbers:
                last += 1
            part = after[first * BLOCK:(last + 1) * BLOCK]
            if len(before) == len(after):
                rows = match(before[first * BLOCK:(last + 1) * BLOCK], part, seeds=False)
                rows = [(size, place if place is None else place + first * BLOCK) for size, place in rows]
            else:
                rows = match(before, part)
            flat, at = [], first * BLOCK
            for size, place in rows:
                flat += [(size, None)] if place is None else list(places(old, path, place, size))
            flat.append((-len(part) % BLOCK, None))  # 파일 끝 뒤의 0
            for number in range(first, last + 1):
                need, mine_rows = BLOCK, []
                while need:
                    size, place = flat.pop(0)
                    take = min(size, need)
                    if take:
                        mine_rows.append((take, place))
                    if size > take:
                        flat.insert(0, (size - take, None if place is None else place + take))
                    need -= take
                out[numbers[number]] = path, mine_rows
    return out


def audit(literals, base):
    """담으려는 새 바이트가 우리 것인지 본다. literals는 {경로: [바이트]}, base는 펌웨어 원본의 Files. 삼성 것이 섞였으면 멈춘다."""
    for path, pieces in sorted(literals.items()):
        total, original = sum(map(len, pieces)), base.read(path)
        if original is None:
            require("npay" in path.lower() or path.endswith("/skip_mount.cfg"), t("ota_patch.unknown_file", path=path))
            continue
        found = sum(size for piece in pieces if len(piece) >= SEED for size, place in match(bytes(original), piece) if place is not None)
        require(total <= OURS_LIMIT and found <= BASE_LIMIT, t("ota_patch.samsung_file", path=path, size=total))


def package(old_image, new_image, base_image, old_print, new_print):
    """옛 이미지에서 새 이미지로 가는 (계획, {조각 이름: 내용}, {경로: 새로 담은 바이트 수})."""
    (old_size, old_sha, old_table), (size, sha, table) = old_print, new_print
    known = {}
    for i in range(len(old_table) // HASH):
        known.setdefault(old_table[i * HASH:(i + 1) * HASH], i)
    runs = ota_format.difference(old_table, table)
    wanted = {i for kind, first, n, _ in runs if kind == "data" for i in range(first, first + n)}
    literals, lines, parts, part = {}, [], {}, bytearray()
    names = []

    def close():
        if part:
            name = hashlib.sha256(part).hexdigest()
            names.append(f"part {len(part)} {name}")
            parts[name] = bytes(part)
            part.clear()

    with Files(old_image) as old, Files(new_image) as new, Files(base_image) as base, open(old_image, "rb") as before, open(new_image, "rb") as after:
        found = changed(old, new, wanted)

        def rows_of(i, data):
            h = table[i * HASH:(i + 1) * HASH]
            if h in known:
                return None, [(BLOCK, known[h] * BLOCK)]
            if i in found:
                return found[i]
            before.seek(i * BLOCK)  # 파일이 아닌 곳: 같은 자리와 견준다
            return None, [(n, place if place is None else place + i * BLOCK) for n, place in match(before.read(BLOCK), data, seeds=False)]

        for kind, first, n, src in runs:
            if kind != "data":
                lines.append(f"{kind} {first} {n}" + (f" {src}" if kind == "copy" else ""))
                continue
            for at in range(first, first + n, OP_BLOCKS):
                count = min(OP_BLOCKS, first + n - at)
                after.seek(at * BLOCK)
                data, rows = after.read(count * BLOCK), []
                for i in range(count):
                    path, mine = rows_of(at + i, data[i * BLOCK:(i + 1) * BLOCK])
                    place = i * BLOCK
                    for size_, source in mine:
                        if path and source is None and any(data[place:place + size_]):
                            literals.setdefault(path, []).append(data[place:place + size_])
                        place += size_
                    rows += mine
                body = ota_format.zlib.compress(encode(joined(rows), data), 9)
                require(len(body) <= count * BLOCK, "patch size")
                if len(part) + len(body) > PART_BYTES:
                    close()
                lines.append(f"data {at} {count} {len(parts)} {len(part)} {len(body)} patch")
                part.extend(body)
        close()
        audit(literals, base)
    text = "\n".join([ota_format.PLAN_HEAD, f"source {old_size} {old_sha}", f"target {size} {sha}", *names, *lines]) + "\n"
    return text.encode(), parts, {path: sum(map(len, pieces)) for path, pieces in literals.items()}


def rebuild(plan, old_image, parts):
    """계획이 옛 이미지에서 만드는 것의 SHA-256. 단말의 Plan.run과 같은 일을 한다."""
    whole = hashlib.sha256()
    with open(old_image, "rb") as old:
        for op in plan["ops"]:
            word, first, n = op[:3]
            if word == "data":
                whole.update(ota_format.unpack(op, parts[plan["parts"][op[3]][1]], old))
                continue
            old.seek((op[3] if word == "copy" else first) * BLOCK)
            while n:
                take = min(n, 1024)
                whole.update(old.read(take * BLOCK) if word != "zero" else bytes(take * BLOCK))
                n -= take
    return whole.hexdigest()


def tidy(notes):
    """'바뀐 점'을 목록에 넣을 수 있게 고친다. 붙여 넣은 글의 탭과 특수한 빈칸은 빈칸 하나로 바꾸고, 보이지 않는 글자는 뺀다."""
    shown = "".join(c for c in notes if c.isprintable() or c.isspace())
    return "\n".join(" ".join(line.split()) for line in shown.splitlines()).strip()


def readable(size):
    return f"{size / 1e6:,.1f}MB" if size >= 100_000 else f"{size / 1e3:.0f}KB"


def release(folder):
    """빌드 폴더의 (manifest, 이미지, 지문). 이미지가 manifest와 다르면 멈춘다."""
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    found = ota_format.fingerprint(folder / "system.img")
    require(found[:2] == (manifest["system_bytes"], manifest["system_sha256"]), t("ota_patch.changed"))
    return manifest, folder / "system.img", found


def publish(new, olds, base, out, key_path, notes=""):
    """out에 릴리즈에 붙일 파일(update.txt, <해시>.txt, <해시>.bin)을 쓴다. 폴더가 없는 곳에 올리므로 이름만 쓴다.
    {버전: (받을 크기, {경로: 새로 담은 크기})}을 돌려준다."""
    require(not out.exists() or not any(out.iterdir()), t("ota_patch.not_empty", path=out))
    manifest, image, found = release(new)
    info, key = manifest.get("ota"), ota_keys.load(key_path)
    require(info, t("ota_patch.no_ota"))
    require(info["key"] == ota_keys.key_id(ota_keys.public_der(key)), t("ota_patch.other_key", path=key_path))
    require("boot_debug" not in manifest["options"], t("ota_patch.boot_debug"))
    files, rows, report = {}, [], {}
    for folder in olds:
        before, old_image, old = release(folder)
        theirs = before["ota"]
        require(all(theirs[name] == info[name] for name in ("device", "rom", "base", "key")) and before["variant"] == manifest["variant"]
                and theirs["version"] < info["version"], t("ota_patch.other_build", path=folder))
        text, parts, literal = package(old_image, image, base, old, found)
        require(rebuild(ota_format.read_plan(text), old_image, parts) == found[1], t("ota_patch.package"))
        name, download = hashlib.sha256(text).hexdigest(), sum(map(len, parts.values()))
        files |= {f"{name}.txt": text} | {f"{part}.bin": body for part, body in parts.items()}
        rows.append((f"delta.{old[1]}", f"{name} {len(text)} {download} {theirs['version']}"))
        report[theirs["version"]] = download, literal
    index = ota_format.index_text([("version", info["version"]), *((name, info[name]) for name in ("device", "rom", "base")),
                                   ("variant", manifest["variant"]), ("build_id", manifest["build_id"]), ("system_bytes", found[0]),
                                   ("system_sha256", found[1]), ("notes", tidy(notes)), ("server", info["server"]), *rows]).encode()
    data = index + f"signature.{info['key']}={ota_keys.sign(key, index)}\n".encode()
    require(ota_format.split_index(data)[0] == index, t("ota_patch.package"))
    out.mkdir(parents=True, exist_ok=True)
    for name, body in [*files.items(), ("update.txt", data)]:
        (out / name).write_bytes(body)
    return report


def arg_parser():
    p = argparse.ArgumentParser(description=t("ota_patch.help.description"))
    p.add_argument("--release", required=True, type=Path, help=t("ota_patch.help.release"))
    p.add_argument("--old", action="append", default=[], type=Path, help=t("ota_patch.help.old"))
    p.add_argument("--base", required=True, type=Path, help=t("ota_patch.help.base"))
    p.add_argument("--out", required=True, type=Path, help=t("ota_patch.help.out"))
    p.add_argument("--key", required=True, type=Path, help=t("ota_patch.help.key"))
    p.add_argument("--notes", type=Path, metavar="TXT", help=t("ota_patch.help.notes"))
    return p


def main(argv=None):
    args = arg_parser().parse_args(argv)
    report = publish(args.release, args.old, args.base, args.out, args.key, args.notes.read_text(encoding="utf-8") if args.notes else "")
    for version, (size, literal) in report.items():
        print(t("ota_patch.download", version=version, size=readable(size)))
        for path, count in sorted(literal.items()):
            print(f"  {count:>9,} {path}")
    print(t("ota_patch.done", path=args.out))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as e:
        raise SystemExit(str(e))
