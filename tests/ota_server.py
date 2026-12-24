"""단말 쪽 시험에 쓰는 업데이트 서버의 폴더를 만든다: 계획과 조각의 폴더, 작은 꾸러미, 전체 꾸러미. 단말의 프로그램은 이 모양도 받는다.
블록을 통째로 담아 삼성 파일의 내용이 섞이므로 공개하는 업데이트는 이것이 아니라 app/scripts/ota_patch.py로 만든다.

<out>/site의 내용을 빌드할 때 적은 주소에 올리면 단말이 <주소>/<폴더>/update.txt를 읽는다. 폴더 이름은 서명 키에서 나온다
(ota_keys.folder). 계획과 조각은 내용의 SHA-256이 이름이라, 새 파일을 먼저 올리고 update.txt를 맨 마지막에 바꾸면 받는 중인
단말에도 영향이 없다. <out>/history에는 지난 빌드의 블록 해시만 둔다. 옛 이미지를 지워도 작은 꾸러미를 만들 수 있다. 서명 키나
삼성 펌웨어가 다른 빌드는 이 업데이트를 받지 않으므로 폴더를 나눠 둔다.
"""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT)]
from app.progress import Progress  # noqa: E402
import ota_format  # noqa: E402
from ota_format import OtaError, require  # noqa: E402
import ota_keys  # noqa: E402

def t(key, **values):
    return f"{key} {values}"


KEEP = 8  # 지난 버전 몇 개까지 작은 꾸러미를 만드는가


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def current(folder, key):
    """지금 내놓은 목록의 {이름: 값}. 없거나 이 키로 서명한 것이 아니면 빈 dict다."""
    der = ota_keys.public_der(key)
    try:
        signed, signatures = ota_format.split_index((folder / "update.txt").read_bytes())
    except (OSError, OtaError):
        return {}
    return ota_format.read_index(signed) if ota_keys.verify(der, signed, signatures.get(ota_keys.key_id(der), "")) else {}


def files(folder, index):
    """목록이 가리키는 파일 이름들: 계획과 그 조각. 읽을 수 없는 계획은 없는 것으로 본다."""
    names = set()
    for name, value in index.items():
        plan = f"plans/{value.split()[0]}.txt" if name == "full" or name.startswith("delta.") else None
        if plan:
            try:
                parts = ota_format.read_plan((folder / plan).read_bytes())["parts"]
            except (OSError, ValueError):
                continue
            names |= {plan} | {f"parts/{h}.bin" for _, h in parts}
    return names


def siblings(builds, key_id):
    """옆에 있는 빌드 가운데 이 키의 업데이트를 받는 것들의 [(폴더, manifest)]. 무선으로 내놓지 않고 USB로만 설치한 빌드도 있다."""
    found = []
    for path in sorted(builds.glob("*/manifest.json")):
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if (manifest.get("ota") or {}).get("key") == key_id:
            found.append((path.parent, manifest))
    return found


def shelf(history, info):
    """info(manifest의 ota)와 같은 업데이트를 받는 빌드들의 블록 해시를 두는 폴더."""
    return history / f"{info['key']}-{info['base']}"


def remember(builds, history):
    """빌드들의 블록 해시를 history에 모은다."""
    for path, manifest in builds:
        kept = shelf(history, manifest["ota"]) / f"{manifest['ota']['version']}-{manifest['system_sha256']}.blocks"
        if (path / "system.blocks").is_file() and not kept.exists():
            write(kept, (path / "system.blocks").read_bytes())


def remembered(folder, below):
    """폴더에 모은 것의 [(버전, system의 SHA-256, 경로)]. below보다 낮은 버전만, 최신순이다. exFAT에서 macOS가 만드는 ._ 파일은 뺀다."""
    names = ((re.fullmatch(r"(\d+)-([0-9a-f]{64})\.blocks", path.name), path) for path in folder.glob("*.blocks"))
    return sorted(((int(name[1]), name[2], path) for name, path in names if name and int(name[1]) < below), reverse=True)


def address(server):
    """manifest의 서버 주소에서 사용자가 적은 부분. 맨 끝은 키에서 나온 폴더다."""
    return server.rstrip("/").rpartition("/")[0] + "/"


def tidy(notes):
    """'바뀐 점'을 목록에 넣을 수 있게 고친다. 붙여 넣은 글의 탭과 특수한 빈칸은 빈칸 하나로 바꾸고, 보이지 않는 글자는 뺀다."""
    shown = "".join(c for c in notes if c.isprintable() or c.isspace())
    return "\n".join(" ".join(line.split()) for line in shown.splitlines()).strip()


def publish(release, out, key_path, notes="", variant_change=False):
    """올릴 파일을 만들고 {folder, servers, version, fresh, removed, deltas, full}을 돌려준다. 새 목록은 다 확인한 뒤 맨 마지막에 쓴다.
    servers의 첫째는 이 빌드의 주소이고, 나머지는 이미 설치했을 수 있는 지난 빌드의 주소다. fresh는 지난 목록에 없던 파일의
    [(이름, 크기)]다."""
    manifest = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
    require(key_path.is_file(), t("publish_ota.no_key", path=key_path))
    key = ota_keys.load(key_path)
    der = ota_keys.public_der(key)
    folder, history, info = out / "site" / ota_keys.folder(key), out / "history", manifest.get("ota")
    require(info, t("publish_ota.no_ota"))
    require(info["key"] == ota_keys.key_id(der), t("publish_ota.other_key", path=key_path))
    require("boot_debug" not in manifest["options"], t("publish_ota.boot_debug"))
    version, size, sha, before = info["version"], manifest["system_bytes"], manifest["system_sha256"], current(folder, key)
    if before:
        require(version > int(before["version"]) or sha == before["system_sha256"],
                t("publish_ota.old_version", version=version, last=before["version"]))
        require(variant_change or manifest["variant"] == before["variant"],
                t("publish_ota.other_variant", variant=manifest["variant"], last=before["variant"]))
    builds, kept = siblings(release.parent, info["key"]), shelf(history, info)
    remember(builds, history)
    bases, deltas = remembered(kept, version)[:KEEP], []
    with Progress(size * (3 + 2 * len(bases))) as progress:
        print(t("publish_ota.stage.read"), flush=True)
        *found, table = ota_format.fingerprint(release / "system.img", progress.add)
        require(found == [size, sha], t("publish_ota.changed"))

        def package(old, source, **kw):
            """꾸러미 하나를 쓰고 검사해 목록에 적을 값과 받을 크기를 돌려준다."""
            name, plan_bytes, download = ota_format.write_plan(release / "system.img", size, sha, ota_format.difference(old, table),
                                                               source, folder, progress.add, **kw)
            plan = ota_format.read_plan((folder / "plans" / f"{name}.txt").read_bytes())
            made = ota_format.replay(plan, old, lambda part: (folder / "parts" / f"{part}.bin").read_bytes(), progress.add)
            require(made == table, t("publish_ota.package"))
            return f"{name} {plan_bytes} {download}", download

        for old_version, old_sha, path in bases:
            print(t("publish_ota.stage.delta", version=old_version), flush=True)
            old = path.read_bytes()
            value, download = package(old, (len(old) // ota_format.HASH * ota_format.BLOCK, old_sha))
            deltas.append((f"delta.{old_sha}", f"{value} {old_version}", (old_version, download)))
        print(t("publish_ota.stage.full"), flush=True)
        value, full = package(b"", None, slices=True)
    # 목록에 지난 주소까지 모두 적어 둔다. 지난 빌드의 폴더를 지우고 다시 내놓아도 그 단말이 보는 주소를 잊지 않는다
    servers = list(dict.fromkeys([info["server"], *before.get("server", "").split(), *(manifest["ota"]["server"] for _, manifest in builds)]))
    fields = [("version", version), *((name, info[name]) for name in ("device", "rom", "base")), ("variant", manifest["variant"]),
              ("build_id", manifest["build_id"]), ("system_bytes", size), ("system_sha256", sha), ("notes", tidy(notes)), ("server", " ".join(servers)),
              ("full", value), *(row[:2] for row in deltas)]
    text = ota_format.index_text(fields).encode()
    data = text + f"signature.{info['key']}={ota_keys.sign(key, text)}\n".encode()
    require(ota_format.split_index(data)[0] == text, t("publish_ota.package"))  # 단말이 받지 않을 만큼 길면 여기서 멈춘다
    new, old = files(folder, ota_format.read_index(text)), files(folder, before)
    keep = new | old | {"update.txt"}
    write(folder / "update.txt", data)
    write(kept / f"{version}-{sha}.blocks", table)
    removed = [p for p in sorted(folder.rglob("*")) if p.is_file() and p.relative_to(folder).as_posix() not in keep]
    for path in removed + [path for *_, path in remembered(kept, version)[KEEP:]]:
        path.unlink()
    return {"folder": folder, "servers": list(dict.fromkeys(map(address, servers))), "version": version, "full": full,
            "fresh": [(name, (folder / name).stat().st_size) for name in sorted(new - old)],
            "removed": [p.relative_to(folder).as_posix() for p in removed], "deltas": [row[2] for row in deltas]}


def readable(size):
    return f"{size / 1e6:,.1f}MB" if size >= 100_000 else f"{size / 1e3:.0f}KB"
