"""창(GUI) 세션 서버와 클라이언트. 창이 켜져 있으면 터미널(app.cli)이 이 세션에 붙는다.

표준 라이브러리 multiprocessing.connection을 쓴다. 주소는 macOS·Linux에서 임시 폴더의 Unix 소켓,
Windows에서 이름 있는 파이프다. 인증 키(32바이트 난수)는 work/gui-session.json(권한 600)에 주소, pid와 함께 둔다.
같은 사용자만 그 파일을 읽을 수 있으므로 같은 사용자의 터미널만 붙는다.

요청은 dict이고 "op"가 종류다. 응답도 dict이고 성공하면 "ok": True, 실패하면 "ok": False와 "error"가 있다.

  status                    → running, cancellable, steps{단계: done|skipped|running|failed|pending|next},
                              current, overall{fraction, step_index, step_count, elapsed, step_eta, total_eta}|None,
                              task{label, fraction, info}|None, notice, question(아래)|None, next_seq, language
  events  since=n           → events[{seq, kind, text}](n번부터), next(다음에 넘길 n). kind: say warn notice heading output
                              question finished. finished는 작업 하나가 끝났다는 기록이고, 앞서 끝난 작업의 것도 남아 있다.
  answer  id=, value=       → 열려 있는 질문(id)에 답한다. 창의 대화상자는 닫힌다. cancel=True면 '멈춤'과 같다.
                              value 형식: ask=bool, choose=선택지 번호(int), choose_many=value 목록,
                              options={key: value 또는 multi면 value 목록}, value·path·password=str
  start   mode=, step=      → mode: resume, restart, from(step 필요), setup, build. 이미 실행 중이면 실패.
  stop                      → 실행 중인 작업을 멈춘다. 기기에 쓰는 중이면 실패.

question: {id, kind, text, default, options, fields, expected, path_kind}. kind는 ask, choose, choose_many,
options, value, path, password. options는 [글], fields는 [{key, label, choices[[value, 글]], default, help, multi}].
"""
import collections
import hashlib
import json
import os
import secrets
import tempfile
import threading
from multiprocessing.connection import AuthenticationError, Client as _connect, Listener
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SESSION_FILE = ROOT / "work" / "gui-session.json"
TAG = hashlib.sha256(str(ROOT).encode()).hexdigest()[:12]
FAMILY = "AF_PIPE" if os.name == "nt" else "AF_UNIX"


class SessionBusy(Exception):
    """같은 저장소의 다른 창이 이미 세션을 열어 두었다."""


def default_address():
    if os.name == "nt":
        return rf"\\.\pipe\connect-oneui-{TAG}"
    return str(Path(tempfile.gettempdir()) / f"connect-oneui-{TAG}.sock")


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_session(path=SESSION_FILE):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if {"address", "pid", "authkey"} <= set(data) else None
    except (OSError, ValueError):
        return None


class EventLog:
    """최근 로그 이벤트의 고리 버퍼. seq는 1부터 늘어난다. 여러 스레드에서 써도 된다."""

    def __init__(self, size=5000):
        self.items = collections.deque(maxlen=size)
        self.lock = threading.Lock()
        self.seq = 0

    def add(self, kind, text):
        with self.lock:
            self.seq += 1
            self.items.append({"seq": self.seq, "kind": kind, "text": text})
            return self.seq

    def clear(self):
        """쌓인 이벤트를 비운다. seq는 이어 가서, 붙어 있던 터미널은 새 이벤트부터 받는다."""
        with self.lock:
            self.items.clear()

    def since(self, n):
        """(n번부터의 이벤트, 다음에 넘길 n)"""
        with self.lock:
            return [e for e in self.items if e["seq"] >= n], self.seq + 1

    @property
    def next_seq(self):
        with self.lock:
            return self.seq + 1


class Server:
    """요청을 handler(op, args) → dict로 넘긴다. handler는 서버 스레드에서 불리므로 스레드 안전해야 한다."""

    def __init__(self, handler, session_file=SESSION_FILE, address=None):
        self.handler = handler
        self.session_file = Path(session_file)
        self.address = address or default_address()
        self.listener = None
        self.authkey = None
        self.running = False
        self.thread = None

    def start(self):
        existing = read_session(self.session_file)
        if existing and pid_alive(existing.get("pid")):
            probe = connect(self.session_file)
            if probe:
                probe.close()
                raise SessionBusy(existing.get("pid"))
        self._remove_stale()
        self.authkey = secrets.token_bytes(32)
        self.listener = Listener(self.address, FAMILY, authkey=self.authkey)
        self._write_session()
        self.running = True
        self.thread = threading.Thread(target=self._accept_loop, name="npay-session", daemon=True)
        self.thread.start()
        return self

    def _remove_stale(self):
        self.session_file.unlink(missing_ok=True)
        self._unlink_socket()

    def _unlink_socket(self):
        if FAMILY == "AF_UNIX":
            Path(self.address).unlink(missing_ok=True)

    def _write_session(self):
        self.session_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.session_file.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"address": self.address, "pid": os.getpid(), "authkey": self.authkey.hex()}, f)
        os.replace(tmp, self.session_file)

    def _accept_loop(self):
        while self.running:
            try:
                conn = self.listener.accept()
            except AuthenticationError:
                continue
            except OSError:
                break
            if not self.running:
                conn.close()
                break
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn:
            while self.running:
                try:
                    request = conn.recv()
                except (EOFError, OSError):
                    return
                if not isinstance(request, dict) or not isinstance(request.get("op"), str):
                    reply = {"ok": False, "error": "bad request"}
                else:
                    args = {k: v for k, v in request.items() if k != "op"}
                    try:
                        reply = self.handler(request["op"], args)
                    except Exception as exc:  # 한 요청의 오류로 세션을 끊지 않는다.
                        reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                try:
                    conn.send(reply)
                except (OSError, ValueError):
                    return

    def close(self):
        if not self.running:
            return
        self.running = False
        self._stop_accepting()
        data = read_session(self.session_file)
        if data and data.get("pid") == os.getpid():
            self.session_file.unlink(missing_ok=True)
        self._unlink_socket()

    def _stop_accepting(self):
        """수락 스레드를 끝내고 리스너를 닫는다."""
        def wake():  # 막혀 있는 accept()를 깨운다. 수락 스레드가 이미 끝났으면 아래 close()가 이 연결을 끊는다.
            try:
                _connect(self.address, FAMILY, authkey=self.authkey).close()
            except (OSError, AuthenticationError, EOFError):
                pass
        waker = threading.Thread(target=wake, daemon=True)
        waker.start()
        if self.thread:
            self.thread.join(2)
        try:
            self.listener.close()
        except OSError:
            pass
        waker.join(2)
        if self.thread:
            self.thread.join(5)


class Client:
    def __init__(self, conn):
        self.conn = conn

    def call(self, op, **args):
        self.conn.send({"op": op, **args})
        return self.conn.recv()

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def connect(session_file=SESSION_FILE):
    """켜져 있는 창의 세션. 세션 파일이 없거나, 그 프로세스가 없거나, 붙지 못하면 None."""
    data = read_session(session_file)
    if not data or not pid_alive(data.get("pid")):
        return None
    try:
        conn = _connect(data["address"], FAMILY, authkey=bytes.fromhex(data["authkey"]))
    except (OSError, ValueError, AuthenticationError, EOFError):
        return None
    return Client(conn)
