"""창 세션(app.session)의 호스트 테스트. Qt 없이 가짜 핸들러로 서버와 클라이언트를 확인한다."""
import json
import os
import sys
import tempfile
import unittest
from multiprocessing.connection import AuthenticationError, Client
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import session  # noqa: E402


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / "gui-session.json"
        tag = os.urandom(4).hex()
        self.address = (rf"\\.\pipe\npay-connect-test-{tag}" if os.name == "nt"
                        else str(Path(tempfile.gettempdir()) / f"npay-test-{tag}.sock"))
        self.calls = []

        def handler(op, args):
            self.calls.append((op, args))
            if op == "boom":
                raise RuntimeError("실패")
            return {"ok": True, "op": op, "args": args}
        self.server = session.Server(handler, self.file, self.address).start()

    def tearDown(self):
        self.server.close()
        self.tmp.cleanup()

    def test_round_trip_and_file(self):
        data = json.loads(self.file.read_text())
        self.assertEqual(data["pid"], os.getpid())
        if os.name != "nt":
            self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        with session.connect(self.file) as client:
            self.assertEqual(client.call("status"), {"ok": True, "op": "status", "args": {}})
            reply = client.call("answer", id=3, value=["ko", "en"])
            self.assertEqual(reply["args"], {"id": 3, "value": ["ko", "en"]})
            reply = client.call("boom")
            self.assertFalse(reply["ok"])
            self.assertIn("실패", reply["error"])
            self.assertTrue(client.call("status")["ok"])  # 오류 뒤에도 연결은 살아 있다

    def test_wrong_key_rejected(self):
        with self.assertRaises((AuthenticationError, EOFError, OSError)):
            conn = Client(self.address, session.FAMILY, authkey=b"x" * 32)
            conn.send({"op": "status"})
            conn.recv()
        self.assertEqual(self.calls, [])
        with session.connect(self.file) as client:  # 서버는 계속 받는다
            self.assertTrue(client.call("status")["ok"])

    def test_close_cleans_up(self):
        self.server.close()
        self.assertFalse(self.file.exists())
        if os.name != "nt":
            self.assertFalse(Path(self.address).exists())
        self.assertIsNone(session.connect(self.file))

    def test_stale_file_ignored_and_busy_detected(self):
        with self.assertRaises(session.SessionBusy):  # 살아 있는 세션이 있으면 두 번째 서버는 못 연다
            session.Server(lambda op, args: {"ok": True}, self.file, self.address + "2").start()
        self.server.close()
        self.file.write_text(json.dumps({"address": self.address, "pid": 2 ** 22 + 7, "authkey": "00" * 32}))
        self.assertIsNone(session.connect(self.file))  # 죽은 pid
        again = session.Server(lambda op, args: {"ok": True, "again": 1}, self.file, self.address).start()
        try:
            with session.connect(self.file) as client:
                self.assertEqual(client.call("status")["again"], 1)
        finally:
            again.close()

    def test_event_log(self):
        log = session.EventLog(size=3)
        for i in range(5):
            log.add("say", f"줄 {i}")
        events, nxt = log.since(0)
        self.assertEqual([e["seq"] for e in events], [3, 4, 5])
        self.assertEqual(nxt, 6)
        self.assertEqual(log.since(5)[0][0]["text"], "줄 4")
        self.assertEqual(log.since(nxt), ([], 6))
        log.clear()  # 비워도 seq는 이어 간다
        self.assertEqual(log.since(0), ([], 6))
        log.add("say", "새 줄")
        self.assertEqual([e["seq"] for e in log.since(nxt)[0]], [6])  # next를 그대로 넘기면 빠지는 것이 없다


if __name__ == "__main__":
    unittest.main()
