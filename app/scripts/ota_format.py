"""무선 업데이트 꾸러미의 형식: 목록(update.txt), 계획(plans/<sha256>.txt), 조각(parts/<sha256>.bin).

목록은 `이름=값` 줄이고 마지막 signature.<키 id> 줄 앞까지의 바이트에 서명한다. 계획은 새 이미지를 앞에서부터 만드는
명령 줄이다. 블록은 4096바이트다.
    keep <자리> <개수>                                    옛 system의 같은 자리와 내용이 같다
    copy <자리> <개수> <옛 자리>                           옛 system의 다른 자리에 있다
    zero <자리> <개수>                                    0으로 찬 블록
    data <자리> <개수> <조각 번호> <위치> <길이> <방식>    조각 안의 데이터(방식 zlib|raw|patch)
patch는 zlib로 줄인 명령들이고, 새 바이트의 길이와 내용, 옛 system에서 베낄 길이와 자리(바이트)를 다 채울 때까지 번갈아 적는다.
수는 7비트씩 낮은 자리부터 적고, 뒤가 더 있으면 맨 위 비트를 켠다. ota_patch.py가 만든다.
단말에서 읽는 쪽은 templates/ota의 Java 코드이고, 두 쪽이 같은 규칙을 지켜야 한다. 서명은 ota_keys.py가 맡는다.
"""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import zlib

BLOCK = 4096
OP_BLOCKS = 256            # data 명령 하나가 만드는 가장 큰 크기(1 MiB)
PART_BYTES = 24 << 20      # 조각 파일의 가장 큰 크기. 무료 정적 호스트의 파일 한도(25 MiB) 안
SHORT_RUN = 16             # 이보다 짧은(64 KiB) '다른 자리' 복사와 0 구간은 데이터로 보낸다
HASH = 16                  # 블록 해시는 SHA-256의 앞 16바이트만 쓴다
INDEX_HEAD, PLAN_HEAD = "npay-ota-index 1", "npay-ota-plan 1"


class OtaError(ValueError):
    pass


def require(ok, why):
    if not ok:
        raise OtaError(why)


def parallel(jobs, work, ahead):
    """jobs의 결과를 순서대로 준다. 앞서 하는 일은 ahead개까지라 메모리가 늘지 않는다. zlib·hashlib는 GIL을 놓아 준다."""
    with ThreadPoolExecutor(ahead) as pool:
        waiting = deque()
        for job in jobs:
            waiting.append(pool.submit(work, job))
            if len(waiting) >= ahead * 2:
                yield waiting.popleft().result()
        while waiting:
            yield waiting.popleft().result()


def threads():
    return max(2, min(8, (os.cpu_count() or 4) - 2))


# ------------------------------------------------------------ 이미지 지문

def block_hashes(data):
    view = memoryview(data)
    return b"".join(hashlib.sha256(view[i:i + BLOCK]).digest()[:HASH] for i in range(0, len(data), BLOCK))


def fingerprint(image, tick=lambda n: None):
    """이미지의 (바이트 수, SHA-256, 블록 해시를 이은 bytes). 블록 해시만 남기면 옛 이미지를 지워도 차이를 만들 수 있다."""
    whole, blocks, size = hashlib.sha256(), [], 0

    def chunks():
        with open(image, "rb") as f:
            while chunk := f.read(4 << 20):
                yield chunk

    for chunk, hashes in parallel(chunks(), lambda chunk: (chunk, block_hashes(chunk)), threads()):
        whole.update(chunk)
        blocks.append(hashes)
        size += len(chunk)
        tick(len(chunk))
    require(size and size % BLOCK == 0, "image size")
    return size, whole.hexdigest(), b"".join(blocks)


ZERO_HASH = block_hashes(bytes(BLOCK))


# ------------------------------------------------------------ 차이

def difference(old, new):
    """블록 해시로 새 이미지를 만드는 구간들 [(종류, 자리, 개수, 옛 자리)]. old가 비어 있으면 전체 꾸러미다."""
    count_old, count = len(old) // HASH, len(new) // HASH
    places = {}
    for i in range(count_old):
        places.setdefault(old[i * HASH:(i + 1) * HASH], i)
    runs, i = [], 0

    def at(table, n):
        return table[n * HASH:(n + 1) * HASH]

    while i < count:
        h = at(new, i)
        if i < count_old and at(old, i) == h:
            kind, src = "keep", i
        elif h == ZERO_HASH:
            kind, src = "zero", 0
        else:
            last = runs[-1] if runs else None
            follow = last[3] + last[2] if last and last[0] == "copy" else None
            if follow is not None and follow < count_old and at(old, follow) == h:
                kind, src = "copy", follow
            else:
                src = places.get(h)
                kind = "data" if src is None else "copy"
        last = runs[-1] if runs else None
        if last and last[0] == kind and (kind in ("keep", "zero", "data") or last[3] + last[2] == src):
            last[2] += 1
        else:
            runs.append([kind, i, 1, src or 0])
        i += 1
    merged = []
    for kind, dst, n, src in runs:  # 짧은 이동 복사와 짧은 0 구간은 데이터로 보내고(명령이 잘게 나뉘지 않게) 이어진 데이터는 합친다
        if kind in ("copy", "zero") and n < SHORT_RUN:
            kind = "data"
        if merged and kind == "data" and merged[-1][0] == "data":
            merged[-1][2] += n
        else:
            merged.append([kind, dst, n, src])
    return merged


# ------------------------------------------------------------ 꾸러미 쓰기

def pack(raw):
    """(방식, 바이트). 줄지 않으면 그대로 넣는다."""
    small = zlib.compress(raw, 6)
    return ("zlib", small) if len(small) < len(raw) else ("raw", raw)


def keep(path, data):
    """이름이 내용의 해시인 파일을 쓴다. 쓰다 멈춘 파일이 제 이름을 갖지 않게 다른 이름으로 쓴 뒤 바꾸고, 온전한 것이 이미 있으면 둔다."""
    if path.is_file() and path.read_bytes() == data:
        return
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def write_plan(image, size, sha, runs, source, folder, tick=lambda n: None, slices=False):
    """runs대로 계획과 조각을 folder에 쓴다. source는 (옛 크기, 옛 sha256)이나 None. slices면(전체 꾸러미) 조각의 경계를
    이미지의 같은 자리(24 MiB마다)에 둬서, 다음 버전에서 바뀌지 않은 조각을 그대로 다시 쓴다.
    이미 있는 조각은 다시 쓰지 않는다. (계획 sha256, 계획 크기, 받을 바이트)를 돌려준다."""
    folder = Path(folder)
    for name in ("plans", "parts"):
        (folder / name).mkdir(parents=True, exist_ok=True)
    slice_blocks = PART_BYTES // BLOCK
    lines, parts, part, start = [], [], [], None

    def close():
        if not part:
            return
        body = b"".join(part)
        name = hashlib.sha256(body).hexdigest()
        keep(folder / "parts" / f"{name}.bin", body)
        parts.append((len(body), name))
        part.clear()

    def jobs():
        with open(image, "rb") as f:
            for kind, dst, n, src in runs:
                if kind != "data":
                    yield kind, dst, n, src, None
                    continue
                while n:
                    take = min(n, OP_BLOCKS - dst % OP_BLOCKS if slices else OP_BLOCKS)
                    f.seek(dst * BLOCK)
                    yield kind, dst, take, 0, f.read(take * BLOCK)
                    dst, n = dst + take, n - take

    def work(job):
        kind, dst, n, src, raw = job
        return kind, dst, n, src, pack(raw) if kind == "data" else None

    for kind, dst, n, src, packed in parallel(jobs(), work, threads()):
        if kind == "data":
            method, body = packed
            here = dst // slice_blocks if slices else 0
            if part and (here != start or sum(map(len, part)) + len(body) > PART_BYTES):
                close()
            start = here
            lines.append(f"data {dst} {n} {len(parts)} {sum(map(len, part))} {len(body)} {method}")
            part.append(body)
        else:
            lines.append(f"{kind} {dst} {n}" + (f" {src}" if kind == "copy" else ""))
        tick(n * BLOCK)
    close()
    head = [PLAN_HEAD, f"source {source[0]} {source[1]}" if source else "source 0 -", f"target {size} {sha}"]
    text = "\n".join(head + [f"part {b} {h}" for b, h in parts] + lines) + "\n"
    name = hashlib.sha256(text.encode()).hexdigest()
    keep(folder / "plans" / f"{name}.txt", text.encode())
    return name, len(text), sum({h: b for b, h in parts}.values())  # 내용이 같은 조각은 한 번만 받는다


# ------------------------------------------------------------ 계획 읽기

HEX64 = re.compile(r"[0-9a-f]{64}")


def numbers(words):
    require(all(re.fullmatch(r"0|[1-9]\d{0,15}", w) for w in words), "number")
    return [int(w) for w in words]


def read_plan(data):
    """계획을 읽고 검사한다: 자리가 0부터 빈틈없이 이어지고 끝이 target과 같고, 조각 밖을 가리키지 않는다."""
    lines = data.decode("ascii").split("\n")
    head = re.fullmatch(r"source (\d+) ([0-9a-f]{64}|-)\ntarget (\d+) ([0-9a-f]{64})", "\n".join(lines[1:3]))
    require(lines[0] == PLAN_HEAD and lines[-1] == "" and head, "plan header")
    src_size, src_sha, size, sha = head.groups()
    (source_bytes, target_bytes), parts, ops, at = numbers([src_size, size]), [], [], 0
    for line in lines[3:-1]:
        word, *rest = line.split(" ")
        if word == "part":
            require(not ops and len(rest) == 2 and HEX64.fullmatch(rest[1]), "part")
            parts.append((numbers(rest[:1])[0], rest[1]))
            require(parts[-1][0] <= PART_BYTES, "part size")
            continue
        n_fields = {"keep": 2, "zero": 2, "copy": 3, "data": 6}.get(word)
        require(n_fields == len(rest), "op")
        nums = numbers(rest[:5] if word == "data" else rest)
        dst, n = nums[:2]
        require(dst == at and n > 0, "order")
        at += n
        if word in ("keep", "copy"):
            src = nums[2] if word == "copy" else dst
            require((src + n) * BLOCK <= source_bytes, "source range")
        if word == "data":
            part, offset, length = nums[2:]
            require(part < len(parts) and offset + length <= parts[part][0] and 0 < length <= n * BLOCK
                    and n <= OP_BLOCKS and rest[5] in ("zlib", "raw", "patch"), "data")
        ops.append((word, *nums, *rest[5:]) if word == "data" else (word, *nums))
    require(at * BLOCK == target_bytes, "target size")
    return {"source": (source_bytes, src_sha), "target": (target_bytes, sha), "parts": parts, "ops": ops}


def patched(script, size, old):
    """patch 명령들이 만드는 내용. old는 옛 이미지를 연 파일이다."""
    out, at = bytearray(), 0

    def number():
        nonlocal at
        value = shift = 0
        while True:
            require(at < len(script) and shift < 63, "patch")
            byte = script[at]
            at, value, shift = at + 1, value | (byte & 127) << shift, shift + 7
            if byte < 128:
                return value

    while len(out) < size:
        before = len(out)
        fresh = number()
        require(fresh <= min(size - len(out), len(script) - at), "patch")
        out += script[at:at + fresh]
        at += fresh
        count, place = number(), number()
        require(count <= size - len(out), "patch")
        old.seek(place)
        out += old.read(count)
        require(len(out) == before + fresh + count > before, "patch")
    require(at == len(script), "patch")
    return bytes(out)


def unpack(op, part, old=None):
    """data 명령 하나의 내용. 푼 크기를 확인한다. patch면 옛 이미지(old)도 읽는다."""
    _, _, n, _, offset, length, method = op
    body = part[offset:offset + length]
    if method == "patch":
        engine = zlib.decompressobj()
        script = engine.decompress(body, 2 * n * BLOCK)
        require(old and engine.eof and not engine.unconsumed_tail and not engine.unused_data, "zlib")
        return patched(script, n * BLOCK, old)
    if method == "zlib":
        engine = zlib.decompressobj()
        body = engine.decompress(body, n * BLOCK)
        require(engine.eof and not engine.unconsumed_tail and not engine.unused_data, "zlib")
    require(len(body) == n * BLOCK, "data size")
    return body


def replay(plan, old, read_part, tick=lambda n: None):
    """계획이 만드는 이미지의 블록 해시(fingerprint의 것과 같은 모양). 내놓기 전에 꾸러미를 검사할 때 쓴다. old는 옛 이미지의
    블록 해시라서, 옛 이미지를 지운 뒤에도 검사할 수 있다."""
    made, loaded = [], (None, None)
    for op in plan["ops"]:
        word, dst, n = op[:3]
        if word == "data":
            if loaded[0] != op[3]:
                body = read_part(plan["parts"][op[3]][1])
                require((len(body), hashlib.sha256(body).hexdigest()) == plan["parts"][op[3]], "part hash")
                loaded = (op[3], body)
            made.append(block_hashes(unpack(op, loaded[1])))
        elif word == "zero":
            made.append(ZERO_HASH * n)
        else:
            src = op[3] if word == "copy" else dst
            made.append(old[src * HASH:(src + n) * HASH])
        tick(n * BLOCK)
    return b"".join(made)


# ------------------------------------------------------------ 목록

NAME = re.compile(r"[a-z0-9_.]{1,80}")


def index_text(fields):
    """목록의 서명할 부분. 값의 줄바꿈은 \\n으로 적는다."""
    lines = [INDEX_HEAD]
    for name, value in fields:
        value = str(value).replace("\\", "\\\\").replace("\n", "\\n")
        require(NAME.fullmatch(name) and not name.startswith("signature.") and value.isprintable(), name)
        lines.append(f"{name}={value}")
    return "\n".join(lines) + "\n"


def split_index(data):
    """(서명한 바이트, {키 id: base64 서명}). 서명을 확인하기 전에는 내용을 읽지 않는다."""
    require(len(data) <= 256 << 10, "index size")
    at = data.find(b"\nsignature.")
    require(at > 0, "no signature")
    signed, tail = data[:at + 1], data[at + 1:].decode("ascii")
    rows = [re.fullmatch(r"signature\.([0-9a-f]{16})=([A-Za-z0-9+/=]+)", line) for line in tail.splitlines()]
    require(all(rows) and tail.endswith("\n"), "signature lines")
    return signed, {r[1]: r[2] for r in rows}


def read_index(signed):
    """서명을 확인한 목록의 {이름: 값}."""
    lines = signed.decode("utf-8").split("\n")
    require(lines[0] == INDEX_HEAD and lines[-1] == "", "index header")
    out = {}
    for line in lines[1:-1]:
        name, mark, value = line.partition("=")
        require(mark and NAME.fullmatch(name) and name not in out, "index line")
        out[name] = re.sub(r"\\(.)", lambda m: "\n" if m[1] == "n" else m[1], value)
    return out
