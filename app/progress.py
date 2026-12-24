"""스크립트(app/scripts)가 설치 도우미에 진행을 알리는 줄.

설치 도우미(app/core.py)가 NPAY_PROGRESS=1로 스크립트를 실행할 때만 "@@npay-progress <완료> <전체> <단위>"를 한 줄씩 쓴다.
단위는 bytes(크기·속도로 보여 준다) 또는 steps(3/13처럼 보여 준다)이고, 전체가 0이면 진행 표시를 끝낸다.
터미널에서 스크립트를 직접 돌리면 아무것도 쓰지 않는다.
"""
import hashlib
import os
import time

MARK = "@@npay-progress"
CHUNK = 8 << 20


def enabled():
    return os.environ.get("NPAY_PROGRESS") == "1"


class Progress:
    """진행을 0.5초마다(그리고 끝에) 알린다. with 문으로 쓰면 끝날 때 진행 표시를 닫는다."""

    def __init__(self, total, unit="bytes", every=0.5):
        self.total, self.unit, self.every = total, unit, every
        self.done, self.last = 0, 0.0
        self.on = enabled() and total > 0

    def add(self, n=1):
        self.set(self.done + n)

    def set(self, done):
        self.done = done
        now = time.monotonic()
        if self.on and (now - self.last >= self.every or self.done >= self.total):
            self.last = now
            print(f"{MARK} {self.done} {self.total} {self.unit}", flush=True)

    def end(self):
        if self.on:
            print(f"{MARK} 0 0", flush=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.end()


def copy_file(src, dst):
    """src를 dst로 복사하며 진행을 알린다(shutil.copyfile처럼 내용만)."""
    with open(src, "rb") as source, open(dst, "wb") as out, Progress(os.path.getsize(src)) as progress:
        while chunk := source.read(CHUNK):
            out.write(chunk)
            progress.add(len(chunk))


def sha256_files(paths):
    """파일들의 SHA-256을 차례로 계산하며 전체 진행을 알린다. {경로: 해시}를 돌려준다."""
    sums = {}
    with Progress(sum(os.path.getsize(p) for p in paths)) as progress:
        for path in paths:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                while chunk := f.read(CHUNK):
                    h.update(chunk)
                    progress.add(len(chunk))
            sums[path] = h.hexdigest()
    return sums


def sha256_file(path):
    return sha256_files([path])[path]
