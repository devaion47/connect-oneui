"""설치 흐름의 명령 실행. 하위 프로세스를 띄워 출력을 화면에 넘기고, 진행도·남은 시간을 계산하고,
sudo 암호, 다운로드, 디스크 공간, 기기 쓰기 확인을 다룬다. Flow(app/core.py)가 Runner를 상속해 self.run(...)으로 쓴다.
"""
import codecs
import hashlib
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

from . import env
from . import toolchain as _tc
from .i18n import t
from .ui import Abort, Cancelled

ROOT = env.ROOT
SCRIPTS = ROOT / "app" / "scripts"
# 스크립트가 진행을 알리는 줄(app/progress.py). NPAY_PROGRESS=1일 때만 "@@npay-progress <완료> <전체> [bytes|steps]"를
# 한 줄씩 쓰고, 설치 도우미는 이 줄을 기록에 찍지 않고 작업 진행으로 바꾼다. 전체가 0이면 진행 표시를 끝낸다.
PROGRESS_MARK = "@@npay-progress "
IS_WIN = os.name == "nt"
# GUI(pythonw)에서 콘솔 프로그램을 띄울 때 콘솔 창이 뜨지 않게 한다.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if IS_WIN else 0


def console_python(executable):
    """스크립트를 띄울 Python. 창은 콘솔이 없는 pythonw.exe로 뜨는데, 스크립트까지 그것으로 띄우면 그 안의 도구(clang, fastboot)마다
    검은 창이 새로 뜨고 출력도 그 창으로 가서 기록에 남지 않는다. python.exe면 NO_WINDOW의 보이지 않는 콘솔을 함께 쓴다."""
    path = Path(executable)
    return str(path.with_name("python.exe")) if path.name.lower() == "pythonw.exe" else executable


PYTHON = console_python(sys.executable)


def fmt_dur(seconds):
    s = max(int(seconds), 0)
    if s >= 3600:
        return t("common.duration.hours", h=s // 3600, m=s % 3600 // 60)
    if s >= 60:
        return t("common.duration.minutes", m=s // 60, s=s % 60)
    return t("common.duration.seconds", s=s)


def fmt_bytes(n):
    for unit, size in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            return f"{n / size:.1f}{unit}"
    return f"{n}B"


def quiet_run(argv, **kw):
    """짧은 조회 명령. Windows GUI에서는 콘솔 창을 띄우지 않는다."""
    return subprocess.run(argv, creationflags=NO_WINDOW, **kw)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Progress:
    """파일 작업의 tick(done, total) 콜백. 처음 불릴 때 진행 표시를 시작한다."""

    def __init__(self, ui, label, cancellable, after=None):
        self.ui, self.label, self.cancellable, self.after = ui, label, cancellable, after
        self.t0 = None

    def __call__(self, done, total):
        if self.t0 is None:
            if self.after:
                self.after.finish(True)
            self.t0 = time.monotonic()
            self.ui.task_start(self.label, 0, "file")
            self.ui.busy(self.cancellable)
        if self.cancellable and self.ui.cancel_requested():
            raise Cancelled()
        elapsed = time.monotonic() - self.t0
        rate = done / elapsed if elapsed > 0 else 0
        eta = (total - done) / rate if rate and elapsed >= 3 else None
        speed = f" · {fmt_bytes(rate)}/s" if elapsed >= 1 else ""  # 시작 직후의 속도는 의미가 없다.
        self.ui.task(self.label, done / total if total else None, elapsed, eta,
                     f"{fmt_bytes(done)}/{fmt_bytes(total)}{speed}")

    def finish(self, ok):
        if self.t0 is not None:
            self.ui.busy(True)
            self.ui.task_done(self.label, time.monotonic() - self.t0, ok)
            self.t0 = None
            self.after = None


class Runner:
    """Flow가 상속하는 명령 실행 부분. self.ui와 self.password(sudo 암호)를 쓴다."""

    def sudo_prefix(self, when):
        """when="mac": macOS에서만 root로(BROM 단계의 USB 접근). when="always": 늘 root로(apt).
        터미널은 sudo가 직접 암호를 묻고, 창은 암호를 받아 sudo -S로 넘긴다. Windows는 sudo가 없다."""
        if IS_WIN or os.geteuid() == 0 or (when == "mac" and not env.IS_MAC):
            return [], None
        if self.ui.is_tty:
            if subprocess.run(["sudo", "-v"]).returncode:
                raise Abort(t("flow.sudo.failed"))
            return ["sudo"], None
        for _ in range(3):
            if self.password is None:
                self.password = self.ui.password(t("flow.sudo.prompt"))
                if self.password is None:
                    raise Abort(t("flow.sudo.required"))
            check = subprocess.run(["sudo", "-S", "-k", "-p", "", "-v"], input=self.password + "\n",
                                   text=True, capture_output=True)
            if check.returncode == 0:
                return ["sudo", "-S", "-p", ""], self.password
            self.password = None
            self.ui.warn(t("flow.sudo.wrong"))
        raise Abort(t("flow.sudo.failed"))

    def run(self, argv, label=None, expect=0, watch=None, total=0, sudo=None, cancellable=True,
            responder=None, capture=False, cwd=None, kind="command"):
        """명령을 실행하며 출력을 화면에 넘긴다. label이 있으면 진행도와 남은 시간을 계산해 알린다.
        출력은 리더 스레드가 큐로 넘긴다(Windows 파이프에는 select를 쓸 수 없다)."""
        proc = self._spawn(argv, sudo, responder, cwd)
        chunks = self._read_output(proc)
        self.ui.busy(cancellable)
        if label:
            self.ui.task_start(label, expect, kind)
        t0 = time.monotonic()
        last = 0.0
        seen = None
        captured, pending = [], ""
        progress = {"rest": "", "done": 0, "total": 0, "unit": "bytes", "seen": None}
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        ok = False
        rc = None
        try:
            while True:
                try:
                    data = chunks.get(timeout=0.5)
                except queue.Empty:
                    data = b""
                if data is None:
                    break
                if data:
                    text = self._take_progress(progress, decoder.decode(data))
                    if text:
                        self.ui.output(text)
                    if capture:
                        captured.append(text)
                    if responder:
                        pending += text
                        reply = responder(pending)
                        if reply is not None:
                            proc.stdin.write(reply.encode())
                            proc.stdin.flush()
                            pending = ""
                now = time.monotonic()
                if label and now - last >= 1:
                    last = now
                    if progress["total"]:
                        self._tick_progress(label, t0, progress)
                    else:
                        seen = self._tick(label, t0, expect, watch, total, seen, kind)
                if cancellable and self.ui.cancel_requested():
                    self._stop(proc)
                    raise Cancelled()
            rc = proc.wait()
            ok = rc == 0
        except BaseException:
            self._stop(proc)
            raise
        finally:
            for stream in (proc.stdout, proc.stdin):
                if stream and not stream.closed:
                    try:
                        stream.close()
                    except OSError:  # 이미 끝난 자식의 stdin
                        pass
            self.ui.busy(True)
            if label:
                self.ui.task_done(label, time.monotonic() - t0, ok)
        return rc, "".join(captured)

    def _spawn(self, argv, sudo, responder, cwd):
        """명령을 띄운다. sudo면 암호를 stdin으로 먼저 넘기고, 답할 것(responder)이 없으면 stdin을 닫는다."""
        argv = [str(a) for a in argv]
        password = None
        if sudo:
            prefix, password = self.sudo_prefix(sudo)
            argv = prefix + argv
        use_stdin = password is not None or responder is not None
        proc = subprocess.Popen(
            argv, cwd=cwd or ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            # 하위 Python 스크립트의 출력과 파일 기본 인코딩을 UTF-8로 맞춘다(한국어 Windows 기본은 cp949라
            # 출력이 깨지고, 인코딩을 안 적은 파일 읽기는 죽는다). 출력은 run에서 UTF-8로 읽는다.
            env=dict(os.environ, NPAY_PROGRESS="1", PYTHONUTF8="1"),
            stdin=subprocess.PIPE if use_stdin else (None if self.ui.is_tty else subprocess.DEVNULL),
            start_new_session=not self.ui.is_tty and not IS_WIN,
            creationflags=0 if self.ui.is_tty else NO_WINDOW)
        if password is not None:
            proc.stdin.write((password + "\n").encode())
            proc.stdin.flush()
        if use_stdin and responder is None:
            proc.stdin.close()
        return proc

    @staticmethod
    def _read_output(proc):
        """자식의 출력을 리더 스레드가 조각째 큐에 넣는다. 끝나면 None을 넣는다."""
        chunks = queue.Queue()

        def reader():
            try:
                while True:
                    data = proc.stdout.read1(65536)
                    if not data:
                        break
                    chunks.put(data)
            except (OSError, ValueError):  # 멈출 때 파이프가 먼저 닫힌다.
                pass
            finally:
                chunks.put(None)

        threading.Thread(target=reader, daemon=True).start()
        return chunks

    @staticmethod
    def _take_progress(progress, text):
        """명령 출력에서 진행 줄을 걸러 progress에 담고, 나머지 글자를 돌려준다. 줄이 덜 왔으면 진행 줄일 수 있는
        끝부분만 다음 조각까지 들고 있는다(mtkclient의 \r 진행 표시처럼 줄바꿈 없는 출력은 바로 보낸다)."""
        lines = (progress["rest"] + text).split("\n")
        last = lines.pop()
        shown = []
        for line in lines:
            if line.startswith(PROGRESS_MARK):
                fields = line[len(PROGRESS_MARK):].split()
                try:
                    done, total = int(fields[0]), int(fields[1])
                    unit = fields[2] if len(fields) > 2 else "bytes"
                    if len(fields) > 3 or unit not in ("bytes", "steps"):
                        raise ValueError(unit)
                except (ValueError, IndexError):
                    shown.append(line + "\n")
                    continue
                if unit != progress["unit"] or not total:
                    progress["seen"] = None  # 새 진행이면 속도를 처음부터 잰다
                progress["done"], progress["total"], progress["unit"] = done, total, unit
            else:
                shown.append(line + "\n")
        if last and PROGRESS_MARK.startswith(last[:len(PROGRESS_MARK)]):
            progress["rest"] = last
        else:
            progress["rest"] = ""
            shown.append(last)
        return "".join(shown)

    def _tick_progress(self, label, t0, progress):
        """스크립트가 알린 진행(완료/전체 바이트)으로 작업 진행률, 속도, 남은 시간을 알린다."""
        now = time.monotonic()
        done, total = progress["done"], progress["total"]
        if progress["seen"] is None:
            progress["seen"] = (now - 1, done)
        since, start = progress["seen"]
        rate = (done - start) / max(now - since, 1)
        eta = (total - done) / rate if rate > 0 else None
        if progress["unit"] == "steps":
            detail = f"{done}/{total}"
        else:
            speed = f" · {fmt_bytes(rate)}/s" if rate > 0 else ""
            detail = f"{fmt_bytes(done)}/{fmt_bytes(total)}{speed}"
        self.ui.task(label, min(done / total, 1.0), now - t0, eta, detail)

    def _tick(self, label, t0, expect, watch, total, seen, kind="command"):
        now = time.monotonic()
        elapsed = now - t0
        if callable(total):  # 읽을 양을 명령이 시작한 뒤에야 알 때
            total = total()
        size = Path(watch).stat().st_size if watch and Path(watch).exists() else 0
        if kind == "download":
            # 다운로드는 속도와 남은 시간만 보여 준다(파일 이름은 라벨). 크기를 모르면 속도만.
            seen = seen or (now - 1 if size else None)
            rate = size / max(now - seen, 1) if seen else 0
            eta = (total - size) / rate if rate and total else None
            fraction = min(size / total, 1.0) if total else None
            self.ui.task(label, fraction, elapsed, eta, f"{fmt_bytes(rate)}/s" if rate else "")
            return seen
        if size and total:
            seen = seen or now - 1
            rate = size / max(now - seen, 1)
            eta = (total - size) / rate if rate else None
            detail = f"{Path(watch).name} {fmt_bytes(size)}/{fmt_bytes(total)}"
            self.ui.task(label, min(size / total, 1.0), elapsed, eta, detail)
        else:
            eta = expect - elapsed if expect else None
            detail = "" if eta is None or eta > 0 else t("flow.task.overdue", expect=fmt_dur(expect))
            self.ui.task(label, None, elapsed, eta if eta and eta > 0 else None, detail)
        return seen

    @staticmethod
    def _stop(proc):
        """자식을 멈춘다. posix는 SIGINT → SIGTERM → SIGKILL, Windows는 terminate → kill."""
        if proc.poll() is not None:
            return
        if IS_WIN:
            steps = [proc.terminate, proc.kill]
        else:
            steps = [lambda: proc.send_signal(signal.SIGINT), lambda: proc.send_signal(signal.SIGTERM), proc.kill]
        for stop in steps:
            try:
                stop()
                proc.wait(5)
                return
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                return

    def script(self, name, *args, **kw):
        return self.run([PYTHON, SCRIPTS / f"{name}.py", *args], **kw)

    def must(self, result, message):
        rc = result[0] if isinstance(result, tuple) else result
        if rc:
            raise Abort(message)
        return result

    def file_task(self, label, func, *args, cancellable=True):
        """archive의 파일 작업을 진행도와 함께 실행한다."""
        progress = Progress(self.ui, label, cancellable)
        ok = False
        try:
            result = func(*args, progress)
            ok = True
            return result
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            raise Abort(str(exc)) from exc
        finally:
            progress.finish(ok)

    def need_space(self, path, gb, purpose):
        p = Path(path)
        while not p.exists():
            p = p.parent
        free = shutil.disk_usage(p).free // (1 << 30)
        if free >= gb:
            return
        self.ui.warn(t("flow.space.low", purpose=purpose, need=gb, free=free))
        if not self.ui.ask(t("flow.space.ask"), False):
            raise Abort(t("flow.space.abort"))

    def download(self, url, dest, sha256=None):
        """curl로 받는다. 끊기면 .part에서 이어 받고, 받은 크기로 진행도·속도·남은 시간을 계산한다.
        진행 표시의 라벨은 받는 파일 이름이다. sha256이 있으면 받은 뒤 대조하고, 다르면 지우고 멈춘다."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _tc.remember_temp_root()
        head = quiet_run(["curl", "-sIL", url], capture_output=True, text=True).stdout
        sizes = re.findall(r"(?im)^content-length:\s*(\d+)", head)
        total = int(sizes[-1]) if sizes else 0
        part = dest.with_name(dest.name + ".part")
        self.must(self.run(["curl", "-fL", "--retry", "3", "-C", "-", "-sS", "-o", part, url], label=dest.name,
                           expect=120, watch=part, total=total, kind="download"), t("flow.download.failed", url=url))
        if sha256:
            actual = sha256_of(part)
            if actual != sha256.lower():
                part.unlink(missing_ok=True)
                raise Abort(t("flow.download.hash_mismatch", name=dest.name, expected=sha256, actual=actual))
        part.replace(dest)

    def confirm_write(self, expected, detail):
        """기기에 쓰기 전 경고 확인(예/아니요). 예면 스크립트의 --confirm에 넘길 문자열을 돌려준다."""
        if not self.ui.ask(t("flow.write.confirm", detail=detail), False, danger=True):
            raise Abort(t("flow.write.declined"))
        return expected
