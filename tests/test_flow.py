"""설치 흐름(app.core)과 큰 파일 작업(app.archive)의 호스트 테스트. 기기와 네트워크는 쓰지 않는다."""
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app" / "scripts"))
sys.path.insert(0, str(ROOT))
from unittest import mock  # noqa: E402

from app import archive, core, folders, i18n, runner, toolchain  # noqa: E402
from app.ui import UI, Abort, Cancelled  # noqa: E402


class FakeUI(UI):
    """미리 넣어 둔 답을 차례로 돌려주고, 나머지 질문에는 기본값으로 답한다."""

    def __init__(self, answers=()):
        self.answers = list(answers)
        self.lines, self.tasks, self.questions = [], [], []
        self.cancel = False

    def say(self, text): self.lines.append(text)
    warn = notice = heading = say

    def output(self, text): self.lines.append(text)

    def _answer(self, question, default):
        self.questions.append(question)
        if self.answers:
            return self.answers.pop(0)
        if default is None:
            raise AssertionError(f"답이 없는 질문: {question}")
        return default

    def ask(self, question, default=True, danger=False, labels=None): return self._answer(question, default)
    def choose(self, question, options, default=None): return self._answer(question, default)
    def ask_value(self, question, default=""): return self._answer(question, default)
    def choose_many(self, question, choices, default): return self._answer(question, default)
    def ask_path(self, question, default="", kind="dir"): return self._answer(question, default)
    def password(self, prompt): return None
    def task_start(self, label, expect, kind): self.tasks.append(("start", label))
    def task(self, label, fraction, elapsed, eta, detail): self.tasks.append(("tick", label, fraction))
    def task_done(self, label, elapsed, ok): self.tasks.append(("done", label, ok))
    def cancel_requested(self): return self.cancel


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state = self.dir / "run-state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def flow(self, answers=()):
        flow = core.Flow(FakeUI(answers), self.state)
        if not flow.state.get("output_dir"):  # 산출물 폴더는 미리 정해 둔다
            flow.state.set("output_dir", str(self.dir / "output"))
        return flow

    def test_download_tick_shows_speed_only(self):
        flow = self.flow()
        seen = []
        flow.ui.task = lambda label, fraction, elapsed, eta, detail: seen.append((label, fraction, eta, detail))
        part = self.dir / "platform-tools.zip.part"
        part.write_bytes(b"x" * 2048)
        flow._tick("platform-tools.zip", time.monotonic() - 2, 120, part, 4096, None, "download")
        label, fraction, eta, detail = seen[-1]
        self.assertEqual((label, fraction), ("platform-tools.zip", 0.5))
        self.assertTrue(detail.endswith("/s"), detail)  # 속도만, 파일 이름·크기는 없다
        self.assertNotIn("platform-tools", detail)
        self.assertIsNotNone(eta)

    def test_output_dir_outside_program_folder(self):
        flow = core.Flow(FakeUI([str(core.ROOT / "work" / "x"), str(self.dir / "out2")]), self.state)
        flow.state.delete("output_dir")
        self.assertEqual(flow.ask_output_dir(), (self.dir / "out2").resolve())
        self.assertEqual(flow.out_root(), (self.dir / "out2").resolve() / "builds")
        self.assertEqual(len(flow.ui.questions), 2)  # 프로그램 폴더 안을 고르면 다시 묻는다

    def test_check_tools_dir(self):
        tc = toolchain
        self.assertIsNone(folders.check_tools_dir(""))
        self.assertIsNone(folders.check_tools_dir(str(tc.default_temp_root())))  # 기본값은 고른 것으로 치지 않는다
        picked = self.dir / "tools"
        self.assertEqual(folders.check_tools_dir(str(picked)), picked.resolve())
        self.assertTrue(picked.is_dir())
        with self.assertRaises(core.Abort):
            folders.check_tools_dir(str(core.ROOT / "work" / "tools"))  # 프로그램 폴더 안은 지워질 수 있다

    def test_state_persists_between_runs(self):
        flow = self.flow()
        flow.state.set("serial", "ABC")
        flow.state.set("next", "backup")
        again = self.flow()
        self.assertEqual(again.serial, "ABC")
        self.assertEqual(again.plan_start("resume"), "backup")
        again.state.delete("serial")
        self.assertNotIn("serial", json.loads(self.state.read_text()))

    def test_plan_start(self):
        flow = self.flow()
        self.assertEqual(flow.plan_start("resume"), "setup")
        flow.state.set("next", "finished")
        self.assertIsNone(flow.plan_start("resume"))
        self.assertEqual(flow.plan_start("from", "install"), "install")
        for step in ("nope", "build"):  # 빌드는 이제 단계가 아니다
            with self.assertRaises(Abort):
                flow.plan_start("from", step)
        self.assertEqual(flow.plan_start("restart"), "setup")
        self.assertFalse(self.state.exists())

    def test_estimate_shrinks_with_known_state(self):
        flow = self.flow()
        self.assertEqual(flow.estimate("dump"), 5400)
        self.assertEqual(flow.estimate("unlock"), 300)
        flow.state.set("unlock_mode", "unlocked")
        self.assertEqual(flow.estimate("unlock"), 120)
        flow.state.set("backup_zip", "/x.zip")
        self.assertEqual(flow.estimate("backup"), 60)
        self.assertEqual(flow.estimate("install"), 600)

    def test_next_runs_one_step_without_asking(self):
        """창의 '다음': 단계 하나만 하고 체크포인트의 다음을 그다음 단계로 옮긴다. 진행할지 묻지 않는다."""
        flow = self.flow()
        calls = []
        for step in core.STEP_NAMES:
            setattr(flow, f"step_{step}", lambda step=step: calls.append(step))
        flow.cleanup = lambda: None
        flow.run_flow(flow.plan_start("next"), single=True)
        self.assertEqual(calls, ["setup"])
        self.assertEqual(flow.next_step(), "dump")
        self.assertNotIn(core.t("flow.step.ask"), flow.ui.questions)
        for _ in core.STEP_NAMES[1:]:
            flow.run_flow(flow.plan_start("next"), single=True)
        self.assertEqual(calls, core.STEP_NAMES)
        self.assertEqual(flow.next_step(), "finished")
        self.assertIsNone(flow.plan_start("next"))

    def test_resume_after_abort(self):
        calls = []

        def make(answers, fail):
            flow = self.flow(answers)
            for step in core.STEP_NAMES:
                def run(step=step):
                    calls.append(step)
                    if step == fail:
                        raise Abort("멈춤")
                setattr(flow, f"step_{step}", run)
            flow.cleanup = lambda: None
            return flow

        flow = make([True, True], "dump")  # setup 진행, dump 진행
        with self.assertRaises(Abort):
            flow.run_flow(flow.plan_start("resume"))
        self.assertEqual(calls, ["setup", "dump"])
        self.assertEqual(flow.step_status("setup"), "done")
        self.assertEqual(flow.next_step(), "dump")

        calls.clear()
        flow = make([], None)
        flow.run_flow(flow.plan_start("resume"))
        self.assertEqual(calls, ["dump", "unlock", "backup", "install"])
        self.assertEqual(flow.next_step(), "finished")

    def test_setup_with_missing_tools_is_skipped(self):
        """의존성이 빠졌는데 계속하면 1단계를 완료가 아닌 건너뜀으로 남긴다."""
        flow = self.flow([True])  # '계속할까요?'에 예
        flow.setup = lambda: False
        flow.cleanup = lambda: None
        with mock.patch.object(core.env, "venv_ok", return_value=True):
            flow.run_flow("setup", single=True)
        self.assertEqual(flow.step_status("setup"), "skipped")
        self.assertEqual(flow.next_step(), "dump")
        flow = self.flow()
        flow.setup = lambda: True
        flow.run_flow("setup", single=True)
        self.assertEqual(flow.step_status("setup"), "done")

    def test_toolchain_fetches_python_when_missing(self):
        """도구 폴더를 바꾸면 새 폴더에 Python 3.12가 없다. 1단계가 다른 도구와 함께 받는다."""
        flow = self.flow([True])  # 받을까요?에 예
        tc = toolchain
        fetched = []
        flow.need_space = lambda *a: None
        flow.fetch_artifact = lambda art: fetched.append(art.name) or (self.dir / art.name)
        with mock.patch.object(tc, "missing", return_value=[]), \
                mock.patch.object(core.env, "python312_ok", return_value=False), \
                mock.patch.object(tc, "extract"), mock.patch.object(core.env, "refresh"):
            flow.install_toolchain()
        self.assertEqual(fetched, ["python"])
        with mock.patch.object(tc, "missing", return_value=[]), \
                mock.patch.object(core.env, "python312_ok", return_value=True):
            self.assertTrue(self.flow().install_toolchain())  # 있으면 묻지도 받지도 않는다

    def test_dump_can_skip_userdata(self):
        """언락 전 백업 범위를 묻고, userdata 빼기면 --skip-userdata로 받으며 진행 막대의 끝은 표시 파일의 오프셋이다."""
        flow = self.flow([1])  # 범위: userdata 빼기, 나머지 질문은 기본값
        session = self.dir / "session"
        session.mkdir()
        flow.pick_session = lambda: setattr(flow, "session", session)
        flow.state.set("unlock_probe", True)
        flow.need_space = lambda *a: None
        flow.write_sums = lambda: None
        calls = []

        def script(name, *args, **kw):
            calls.append((name, args, kw))
            if args[0] == "backup":
                (session / core.SKIP_MARKER).write_text(json.dumps({"offset": 1234}))
                self.assertEqual(kw["total"](), 1234)
            return 0, ""
        flow.script = script
        flow.step_dump()
        name, args, kw = calls[0]
        self.assertEqual((name, args[0]), ("brom_unlock", "backup"))
        self.assertIn("--skip-userdata", args)
        self.assertEqual(kw["expect"], 1800)
        self.assertEqual(flow.state.get("unlock_backup_scope"), "skip_userdata")
        self.assertIn(core.t("dump.skip_backup.notice"), flow.ui.lines)
        self.assertEqual(flow.estimate("dump"), 600 if core.has_all(session, core.BROM_FILES) else 2100)
        # 전체(기본)는 지금처럼 받는다. 지난번 고른 값이 질문의 기본값이 된다.
        flow2 = self.flow([0])
        flow2.pick_session = lambda: setattr(flow2, "session", self.dir / "other")
        (self.dir / "other").mkdir()
        flow2.state.set("unlock_probe", True)
        flow2.need_space = lambda *a: None
        flow2.write_sums = lambda: None
        calls.clear()
        flow2.script = lambda name, *args, **kw: calls.append((name, args, kw)) or (0, "")
        flow2.step_dump()
        self.assertNotIn("--skip-userdata", calls[0][1])
        self.assertEqual(calls[0][2]["total"], core.USER_BYTES)
        self.assertEqual(flow2.state.get("unlock_backup_scope"), "full")

    def test_scope_warns_when_disk_has_no_sparse_files(self):
        """세션 디스크가 희소 파일을 못 두면 고를 때 알리고, 진행 막대의 끝을 USER 전체로 둔다."""
        flow = self.flow([1])
        session = self.dir / "session"
        session.mkdir()
        flow.pick_session = lambda: setattr(flow, "session", session)
        flow.state.set("unlock_probe", True)
        flow.need_space = lambda *a: None
        flow.write_sums = lambda: None
        seen = []

        def script(name, *args, **kw):
            if args[0] == "backup":
                (session / core.SKIP_MARKER).write_text(json.dumps({"offset": 1234, "sparse": False}))
                seen.append(kw["total"]())
            return 0, ""
        flow.script = script
        with mock.patch.object(core.archive, "supports_sparse", return_value=False):
            flow.step_dump()
        self.assertIn(core.t("dump.scope.no_sparse", path=session), flow.ui.lines)
        self.assertEqual(seen, [core.USER_BYTES])
        flow = self.flow([0])
        flow.session = session
        with mock.patch.object(core.archive, "supports_sparse", return_value=True):
            flow.ask_backup_scope()
        self.assertNotIn(core.t("dump.scope.no_sparse", path=session), flow.ui.lines)

    def test_supports_sparse(self):
        self.assertTrue(archive.supports_sparse(self.dir / "아직" / "없는 폴더"))  # 있는 상위 폴더로 본다
        self.assertEqual(list(self.dir.iterdir()), [])  # 시험 파일은 남기지 않는다
        with mock.patch.object(archive, "allocated_size", return_value=64 << 20):  # 늘린 구간을 0으로 채운 디스크
            self.assertFalse(archive.supports_sparse(self.dir))
        with mock.patch.object(archive, "allocated_size", return_value=None):  # 할당 크기를 모르면
            self.assertFalse(archive.supports_sparse(self.dir))
        with mock.patch.object(archive, "set_sparse", return_value=False):  # 희소 표시를 거부하는 exFAT·FAT
            self.assertFalse(archive.supports_sparse(self.dir))
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_windows_sparse_marks_then_moves_end(self):
        """Windows(NTFS)는 희소 표시(FSCTL_SET_SPARSE)를 하고 truncate 대신 SetEndOfFile로 끝만 옮긴다."""
        calls = []

        class Kernel32:
            def DeviceIoControl(self, handle, code, *args):
                calls.append(("sparse", handle, code))
                return 1

            def SetEndOfFile(self, handle):
                calls.append(("end", handle))
                return 1
        path = self.dir / "image.bin"
        with open(path, "wb") as f, mock.patch.object(archive, "IS_WIN", True), \
                mock.patch.object(archive, "_kernel32", return_value=Kernel32()), \
                mock.patch.dict(sys.modules, {"msvcrt": type("M", (), {"get_osfhandle": staticmethod(lambda fd: 7)})}):
            f.write(b"head")
            self.assertTrue(archive.set_sparse(f))
            archive.set_size(f, 4096)
            self.assertEqual(f.tell(), 4096)
        self.assertEqual(calls, [("sparse", 7, 0x000900C4), ("end", 7)])
        self.assertEqual(path.read_bytes(), b"head")  # truncate로 늘리지 않았다(가짜 SetEndOfFile은 아무것도 안 한다)

    def test_sums_include_skip_marker(self):
        flow = self.flow()
        flow.session = self.dir
        for name in core.BROM_FILES + [core.SKIP_MARKER]:
            (self.dir / name).write_bytes(name.encode())
        flow.write_sums()
        names = set(archive.read_sums(self.dir))
        self.assertEqual(names, set(core.BROM_FILES) | {core.SKIP_MARKER})

    def test_session_default_is_under_output_folder(self):
        """세션 폴더 기본값은 산출물 폴더의 sessions/ 아래다. zip을 풀 곳도 같다."""
        flow = self.flow()
        out = Path(flow.state.get("output_dir"))
        self.assertEqual(flow.sessions_root(), out / "sessions")
        flow.ui.ask_path = lambda question, default="", kind="dir": flow.ui.questions.append(default) or default
        with mock.patch.dict(core.os.environ, {"NPAY_SESSION": ""}):
            flow.pick_session()
        self.assertEqual(flow.session.parent, (out / "sessions").resolve())  # pick_session은 경로를 resolve한다
        self.assertTrue(flow.session.name.startswith("npay-"))
        flow.state.delete("output_dir")  # 산출물 폴더를 정하기 전이면 예전처럼 work/sessions
        self.assertEqual(flow.sessions_root(), core.SESSIONS)

    def make_release(self, name, manifest, age=0):
        import os
        d = self.dir / "output" / "builds" / name
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps(manifest))
        (d / "system.img").write_bytes(b"x")
        stamp = time.time() - age
        os.utime(d / "manifest.json", (stamp, stamp))
        return d

    def test_install_without_builds_offers_to_build(self):
        """빌드가 없으면 지금 만들지 묻는다(버튼 '빌드하기'). 예면 만들고, 아니요면 설치를 멈춘다."""
        i18n.set_language("ko")
        flow = self.flow([True])
        asked = []
        ask = flow.ui.ask
        flow.ui.ask = lambda question, default=True, danger=False, labels=None: asked.append(labels) or ask(question, default)
        built = []
        flow.build_rom = lambda: built.append(1)
        self.assertTrue(flow.pick_release())
        self.assertEqual(built, [1])
        self.assertEqual(asked, [(i18n.t("build.none.yes"), i18n.t("common.no"))])
        flow = self.flow([False])
        flow.build_rom = lambda: built.append(2)
        self.assertFalse(flow.pick_release())
        self.assertEqual(built, [1])

    def test_run_build_is_separate_from_the_steps(self):
        """'ROM 빌드' 메뉴는 체크포인트의 단계를 바꾸지 않고 빌드만 한다."""
        self.state.write_text(json.dumps({"next": "backup", "output_dir": str(self.dir)}))
        flow = self.flow()
        built = []
        flow.build_rom = lambda: built.append(1)
        flow.run_build()
        self.assertEqual(built, [1])
        self.assertEqual(flow.next_step(), "backup")

    def update_flow(self, answers=(), record=True, build=None):
        """'단말 업데이트'를 돌리는 흐름과 한 일의 목록. 이 도구의 버전은 5다. build는 만들어 둔 빌드의 버전이다."""
        self.state.write_text(json.dumps({"next": "finished", "output_dir": str(self.dir / "output")}))
        prebuilt = self.dir / "prebuilt.json"
        prebuilt.write_text(json.dumps({"ota": {"version": 5, "server": "https://example.com/u/"}}), encoding="utf-8")
        patch = mock.patch.object(core, "PREBUILT", prebuilt)
        patch.start()
        self.addCleanup(patch.stop)
        session = self.dir / "session"
        session.mkdir(exist_ok=True)
        for name in core.BROM_FILES + core.STOCK_FILES + ["SHA256SUMS"] + ["installed.json"] * record:
            (session / name).write_bytes(b"{}")
        if build:
            self.make_release(f"made{build}", {"ota": {"version": build}, "options": {}})
        flow, done = self.flow(answers), []
        flow.session, flow.serial = session, "SER"
        flow.newest_version = lambda ota: 0
        flow.step_setup = lambda: done.append("setup")
        flow.ensure_bootloader = lambda known: done.append("connect")
        flow.probe_device = dict

        def build_rom():
            done.append("build")
            flow.release = self.dir / "new"
        flow.build_rom = build_rom
        flow.confirm_write = lambda expected, detail: expected
        flow.script = lambda name, *args, **kw: done.append((args[0], args[args.index("--confirm") + 1] if "--confirm" in args else None)) or (0, "")
        return flow, done

    def test_update_builds_then_keeps_the_data(self):
        """이미지를 먼저 만들고 단말을 연결해 데이터를 둔 채 쓴다. 체크포인트의 단계는 바꾸지 않는다."""
        written = ["connect", ("preflight", None), ("update", "KEEP-USERDATA:SER")]
        for build, made in ((None, ["build"]), (4, ["build"]), (5, [])):  # 이 버전으로 만들어 둔 빌드만 다시 쓴다
            with self.subTest(build=build):
                flow, done = self.update_flow(build=build)
                flow.run_update()
                self.assertEqual(done, ["setup", *made, *written])
                self.assertEqual((flow.next_step(), flow.state.get("installed_release")), ("finished", str(flow.release)))

    def test_update_stops_before_the_device_when_it_may_not_be_one_ui(self):
        flow, done = self.update_flow(record=False)  # 설치한 기록이 없다: 기본 답은 아니요
        with self.assertRaisesRegex(Abort, "새로 설치"):
            flow.run_update()
        self.assertEqual(done, ["setup"])
        flow, done = self.update_flow([True, True], record=False)
        flow.run_update()
        self.assertEqual(done[-1], ("update", "KEEP-USERDATA:SER"))
        flow, done = self.update_flow([False])
        with self.assertRaises(Cancelled):
            flow.run_update()
        self.assertEqual(done, [])

    def test_update_needs_no_backup(self):
        """백업이 없는 컴퓨터에서도 업데이트한다. 스크립트에 백업을 넘기지 않고, 폴더를 묻거나 만들지도 않는다."""
        flow, done = self.update_flow([True, True], record=False)
        flow.session, calls, script = None, [], flow.script
        flow.script = lambda *args, **kw: calls.append(args) or script(*args, **kw)
        flow.pick_session = lambda: self.fail("백업을 물었다")
        flow.run_update()
        self.assertEqual([args[1] for args in calls], ["preflight", "update"])
        self.assertFalse([args for args in calls if "--backups" in args])
        self.assertIsNone(flow.state.get("session"))

    def test_update_takes_another_device(self):
        """체크포인트와 다른 단말도 맞는지 묻고 업데이트한다. 설치하던 단말의 기록은 바꾸지 않는다."""
        for answers, goes_on in (([True], True), ([False], False)):
            with self.subTest(goes_on):
                flow = self.flow(answers)
                flow.serial = "OLD"
                flow.state.set("serial", "OLD")
                flow.script = lambda *args, **kw: (0, "")
                with mock.patch.object(core.env, "runs", return_value=True), \
                        mock.patch.object(core, "quiet_run", return_value=mock.Mock(stdout="NEW fastboot\n")):
                    if goes_on:
                        flow.ensure_bootloader(known=False)
                        self.assertEqual(flow.serial, "NEW")
                    else:
                        with self.assertRaises(Abort):
                            flow.ensure_bootloader(known=False)
                self.assertEqual(flow.state.get("serial"), "OLD")

    def install_flow(self, options, answers, codes=()):
        """빌드 하나를 설치하는 흐름과 부른 명령의 목록. codes는 부팅 기록 읽기의 종료 값이다."""
        name = f"build{len(list((self.dir / 'output').rglob('manifest.json')))}"
        release = self.make_release(name, {"ota": {"version": 5}, "options": {"rom": "oneui-9", "adb": "off", **options}})
        session = self.dir / "session"
        session.mkdir(exist_ok=True)
        for name in core.BROM_FILES + core.STOCK_FILES + ["SHA256SUMS"]:
            (session / name).write_bytes(b"x")
        flow = self.flow(answers)
        flow.session, flow.release, flow.serial = session, release, "SER"
        flow.pick_session = flow.ensure_bootloader = lambda **kw: None
        flow.pick_release, flow.probe_device = lambda: True, dict
        flow.ui.choose = lambda question, options, default=None: 1  # install
        flow.confirm_write = lambda expected, detail: expected
        calls, left = [], list(codes)
        flow.script = lambda name, *args, **kw: calls.append(args[:3]) or (left.pop(0) if args[0] == "logs" else 0, "")
        return flow, calls

    def test_boot_log_of_a_build_that_did_not_start(self):
        """진단용 빌드를 설치한 뒤 켜졌는지 묻고, 아니면 기록을 읽어 온다. 읽지 못했으면 다음에 단말을 건드리기 전에 다시 묻는다."""
        flow, calls = self.install_flow({"boot_debug": "log"}, [False, True, False], [2, 2])
        flow.step_install()
        self.assertEqual([c[0] for c in calls], ["preflight", "install", "logs", "logs"])
        self.assertEqual(calls[2], calls[3])  # 다시 해도 같은 폴더
        self.assertEqual(Path(calls[2][2]).parent, self.dir / "output" / "bootlogs")
        flow, calls = self.install_flow({}, [False], [0])
        flow.step_install()
        self.assertEqual([c[0] for c in calls], ["logs", "preflight", "install"])
        self.assertTrue(any(str(calls[0][2]) in line for line in flow.ui.lines))
        flow, calls = self.install_flow({}, [])  # 가져왔으면 더 묻지 않는다
        flow.step_install()
        self.assertEqual(([c[0] for c in calls], flow.ui.questions), (["preflight", "install"], []))

    def test_boot_log_is_not_needed_when_it_started(self):
        for answer in (True, None):  # None은 답하지 않고 창을 닫은 것
            flow, calls = self.install_flow({"boot_debug": "log"}, [True])
            if answer is None:
                flow.ui.ask = mock.Mock(side_effect=Cancelled)
                with self.assertRaises(Cancelled):
                    flow.step_install()
                self.assertTrue(flow.installed)  # 설치는 끝났다
            else:
                flow.step_install()
            self.assertEqual([c[0] for c in calls], ["preflight", "install"])
            flow, calls = self.install_flow({}, [True])
            flow.step_install()
            self.assertEqual(len(flow.ui.questions), 1 if answer is None else 0)

    def test_five_steps_in_order(self):
        self.assertEqual(core.STEP_NAMES, ["setup", "dump", "unlock", "backup", "install"])
        self.assertEqual([name for name, _ in core.STEPS], core.STEP_NAMES)

    def test_release_label_and_choice_at_install(self):
        """빌드 목록은 이름·버전·진단용인지·시각을 보여 주고, 설치할 빌드를 묻는다(기본값은 마지막으로 쓴 빌드)."""
        i18n.set_language("ko")
        old = self.make_release("oneui-9-5", {"ota": {"version": 5}, "options": {"rom": "oneui-9"}}, age=100)
        self.make_release("oneui-9-6", {"ota": {"version": 6}, "options": {"rom": "oneui-9", "boot_debug": "log"}})
        flow = self.flow([])
        flow.release = old
        seen = []
        flow.ui.choose = lambda question, options, default=None: seen.append((options, default)) or 1
        flow.state.set("installed_release", str(old))
        self.assertTrue(flow.pick_release())
        (new, before, last), default = seen[0]
        self.assertEqual(new.split("\n")[0], "oneui-9-6")  # 최신순, 첫 줄은 이름
        self.assertIn("6", new.split("\n")[1])
        self.assertIn(i18n.t("build.release.boot_debug"), new)
        self.assertNotIn(i18n.t("build.release.boot_debug"), before)
        self.assertTrue(before.endswith(i18n.t("build.release.installed")))
        self.assertEqual((last, default, flow.release), (i18n.t("build.release.new"), 1, old))
        built = []  # 끝의 '새로 빌드하기'를 고르면 그 자리에서 만든다
        flow.build_rom = lambda: built.append(1)
        flow.ui.choose = lambda question, options, default=None: len(options) - 1
        self.assertTrue(flow.pick_release())
        self.assertEqual(built, [1])

    def build_flow(self, answers, newest=0, result=(0, "")):
        """빌드하는 흐름과 부른 스크립트의 목록. 배포본의 버전은 5다."""
        flow, calls = self.flow(answers), []
        prebuilt = self.dir / "prebuilt.json"
        prebuilt.write_text(json.dumps({"ota": {"version": 5, "server": "https://example.com/u/"}}), encoding="utf-8")
        for patch in (mock.patch.object(core, "PREBUILT", prebuilt), mock.patch.object(core, "DOWNLOADS", self.dir / "Downloads"), mock.patch.object(folders, "BASE_DIR", self.dir / "base"),
                      mock.patch.object(core.env, "refresh")):
            patch.start()
            self.addCleanup(patch.stop)
        flow.newest_version = lambda ota: newest
        flow.need_space = lambda *a: None

        def script(name, *args, **kw):
            calls.append((name, *args))
            if name == "import_firmware":
                args[2].parent.mkdir(parents=True, exist_ok=True)
                args[2].write_bytes(b"new")
                return 0, ""
            return result
        flow.script = script
        return flow, calls

    def test_build_asks_only_for_the_firmware(self):
        firmware = self.dir / "SAMFW.zip"
        firmware.write_bytes(b"zip")
        flow, calls = self.build_flow([1, str(firmware)])
        base = self.dir / "base" / "oneui-9.img"
        out = flow.build_rom()
        self.assertEqual(calls, [("import_firmware", firmware.resolve(), "--out", base), ("build_rom", "--base", base, "--out", out)])
        self.assertEqual((out, len(flow.ui.questions)), (flow.out_root() / "oneui-9-5", 2))
        self.assertFalse(base.exists())  # 만든 베이스는 빌드 뒤 지운다
        self.assertEqual(flow.state.get("release"), str(out))
        out.mkdir(parents=True)  # 같은 이름이 있으면 덮어쓰지 않는다
        flow, calls = self.build_flow([1, str(firmware)])
        self.assertRegex(flow.build_rom().name, r"^oneui-9-5-[0-9]{6}$")

    def test_failed_build_keeps_the_base_for_the_next_try(self):
        firmware = self.dir / "SAMFW.zip"
        firmware.write_bytes(b"zip")
        base = self.dir / "base" / "oneui-9.img"
        flow, _ = self.build_flow([1, str(firmware)], result=(1, "만들어요\n배포한 이미지와 달라요\n"))
        with self.assertRaisesRegex(Abort, "배포한 이미지와 달라요"):  # 창의 안내에도 까닭이 나온다
            flow.build_rom()
        self.assertTrue(base.exists())
        flow, calls = self.build_flow([0])  # 남은 이미지를 다시 쓴다
        flow.build_rom()
        self.assertEqual([c[0] for c in calls], ["build_rom"])

    def test_build_stops_for_a_new_version(self):
        flow, calls = self.build_flow([False], newest=6)
        with self.assertRaises(Cancelled):
            flow.build_rom()
        self.assertEqual(calls, [])
        flow, _ = self.build_flow([], newest=5)
        flow.check_new_version({"version": 5, "server": ""})
        self.assertEqual(flow.ui.questions, [])

    def test_newest_version(self):
        listed = self.dir / "update.txt"
        listed.write_text("npay-ota 1\nversion=202612241130\nnotes=version=9\n", encoding="utf-8")
        ota = {"server": self.dir.as_uri() + "/"}
        self.assertEqual(core.Flow.newest_version(ota), 202612241130)
        listed.write_bytes(b"\xff\xfe")
        self.assertEqual(core.Flow.newest_version(ota), 0)
        listed.unlink()  # 인터넷이 없거나 아직 아무것도 올라오지 않았다
        self.assertEqual(core.Flow.newest_version(ota), 0)

    def test_build_needs_the_released_programs(self):
        flow, calls = self.build_flow([])
        with mock.patch.object(core, "PREBUILT", self.dir / "none.json"), self.assertRaises(Abort):
            flow.build_rom()
        self.assertEqual(calls, [])

    def test_firmware_is_found_in_downloads(self):
        flow, calls = self.build_flow([])
        downloads = self.dir / "Downloads"
        self.assertIsNone(flow.find_firmware())  # 폴더가 없어도 된다
        downloads.mkdir()

        def save(name, *files):
            with zipfile.ZipFile(downloads / name, "w") as z:
                for file in files:
                    z.writestr(file, b"x")
            return downloads / name
        parts = ["AP_X133DXU5CZK3_1.tar.md5", "CSC_KOO_X133KOO5CZK3_1.tar.md5"]
        good = save("good.zip", *parts)
        save("other.zip", "AP_X133DXU4AAA1_1.tar.md5", parts[1])
        (downloads / "part.zip").write_bytes(b"not a zip yet")
        self.assertIsNone(flow.find_firmware())  # 작은 zip은 열지 않는다
        with mock.patch.object(core, "FIRMWARE_BYTES", 0):
            self.assertEqual(flow.find_firmware(), good)
            newer = save("newer.zip", *parts)
            os.utime(newer, (2 ** 31, 2 ** 31))
            self.assertEqual(flow.find_firmware(), newer)
            flow.build_rom()  # 찾은 파일이 기본값이다
        self.assertEqual(calls[0][:2], ("import_firmware", newer.resolve()))

    def test_waits_until_the_download_is_complete(self):
        flow, calls = self.build_flow([0])
        firmware = self.dir / "Downloads" / "SAMFW.zip"
        firmware.parent.mkdir()
        firmware.write_bytes(b"PK half")
        copied = []
        flow.ui.copy = copied.append

        def sleep(seconds):  # 기다리는 사이에 다 받았다
            with zipfile.ZipFile(firmware, "w") as z:
                for part in core.FIRMWARE_PARTS:
                    z.writestr(part + "1.tar.md5", b"x")
        with mock.patch.object(core, "FIRMWARE_BYTES", 0), mock.patch.object(core.time, "sleep", side_effect=sleep) as slept:
            flow.build_rom()
        self.assertEqual((slept.call_count, copied), (1, [core.FIRMWARE_NAME]))
        self.assertEqual(calls[0][:2], ("import_firmware", firmware.resolve()))

    def test_waiting_can_be_stopped(self):
        flow, calls = self.build_flow([0])
        flow.ui.cancel = True
        with self.assertRaises(Cancelled):
            flow.build_rom()
        self.assertEqual(calls, [])

    def test_firmware_parts_match_the_importer(self):
        import import_firmware
        self.assertEqual(core.FIRMWARE_PARTS, tuple(import_firmware.ARCHIVES))

    def test_missing_firmware_stops(self):
        flow, calls = self.build_flow([1, str(self.dir / "none.zip")])
        with self.assertRaisesRegex(Abort, "none.zip"):
            flow.build_rom()
        self.assertEqual(calls, [])

    def test_stopped_import_leaves_no_temporary_files(self):
        """Windows에서는 멈추면 스크립트가 임시 폴더를 지우지 못한다. 공간을 보기 전과 멈춘 뒤에 도우미가 지운다."""
        firmware = self.dir / "SAMFW.zip"
        firmware.write_bytes(b"zip")
        flow, _ = self.build_flow([1, str(firmware)])
        temporary = self.dir / "base" / "oneui-9.img.tmp"
        temporary.mkdir(parents=True)
        flow.need_space = lambda *a: self.assertFalse(temporary.exists())

        def stopped(*args, **kw):
            temporary.mkdir()
            raise Cancelled()
        flow.script = stopped
        with self.assertRaises(Cancelled):
            flow.build_rom()
        self.assertEqual(os.listdir(self.dir / "base"), [])

    def test_update_without_a_record_warns(self):
        """이 컴퓨터에서 설치한 기록이 없으면 새로 설치가 기본이고, 업데이트를 고르면 알 수 없다고 알린다."""
        for installed, warned in ((None, True), ("/x", False)):
            flow, defaults = self.flow([]), []
            flow.pick_release = lambda: True
            flow.state.set("installed_release", installed)
            flow.ui.choose = lambda question, options, default=None, defaults=defaults: defaults.append(default) or 0
            self.assertEqual(flow.ask_install_action(), "update")
            self.assertEqual((defaults, i18n.t("install.update.unknown") in flow.ui.lines), ([1 if warned else 0], warned))

    def test_backup_made_after_another_rom_warns(self):
        """다른 ROM 위에서 받은 백업이면 설치는 하되, 순정으로 되돌릴 수 없다고 알린다."""
        for flags, warned in ((0, False), (3, True)):
            for action, text in (("install", "backup.other_rom"), ("restore", "install.restore.other_rom")):
                with self.subTest(flags=flags, action=action):
                    flow, _ = self.install_flow({}, [])
                    (Path(flow.session) / "stock-vbmeta_a.bin").write_bytes(b"AVB0".ljust(120, b"\0") + flags.to_bytes(4, "big") + bytes(132))
                    flow.ask_install_action = lambda action=action: action
                    flow.step_install()
                    self.assertEqual(i18n.t(text) in flow.ui.lines, warned)

    def test_restore_needs_no_build(self):
        """순정으로 되돌릴 때는 빌드를 묻지 않는다. 빌드를 모두 지웠어도 되돌릴 수 있어야 한다."""
        flow, calls = self.install_flow({}, [])
        flow.pick_release = lambda: self.fail("빌드를 묻지 않아야 한다")
        flow.ui.choose = lambda question, options, default=None: 2  # restore
        flow.state.set("installed_release", "/x")
        flow.step_install()
        self.assertEqual([c[:2] for c in calls], [("restore", "--serial")])
        self.assertIsNone(flow.state.get("installed_release"))
        self.assertFalse(flow.installed)

    def test_unlock_needs_dump_when_locked(self):
        session = self.dir / "session"
        session.mkdir()
        flow = self.flow()
        flow.state.set("session", str(session))
        flow.state.set("unlock_mode", "locked")
        flow = self.flow()
        with self.assertRaises(Abort) as caught:
            flow.step_unlock()
        self.assertEqual(str(caught.exception), i18n.t("unlock.need_dump"))
        flow.state.set("unlock_mode", "unlocked")  # 이미 언락된 기기는 백업 없이 건너뛴다.
        self.flow().step_unlock()

    def test_step_titles_follow_language(self):
        try:
            i18n.set_language("en")
            self.assertEqual(core.step_title("dump"), "Pre-unlock backup")
            i18n.set_language("ko")
            self.assertEqual(core.step_title("dump"), "언락 전 백업")
            self.assertEqual(runner.fmt_dur(3720), "1시간 2분")
        finally:
            i18n._current = None

    def test_download_checks_sha256(self):
        source = self.dir / "src.bin"
        source.write_bytes(b"payload")
        url = source.as_uri()
        good = runner.sha256_of(source)
        flow = self.flow()
        flow.download(url, self.dir / "a.bin", sha256=good)
        self.assertEqual((self.dir / "a.bin").read_bytes(), b"payload")
        with self.assertRaises(Abort):
            flow.download(url, self.dir / "b.bin", sha256="0" * 64)
        self.assertFalse((self.dir / "b.bin").exists())
        self.assertFalse((self.dir / "b.bin.part").exists())

    def test_stop_on_windows_terminates_then_kills(self):
        calls = []

        class Proc:
            def poll(self): return None
            def terminate(self): calls.append("terminate")
            def kill(self): calls.append("kill")
            def send_signal(self, sig): calls.append(f"signal {sig}")
            def wait(self, timeout):
                calls.append("wait")
                if calls.count("wait") == 1:
                    raise runner.subprocess.TimeoutExpired("x", timeout)

        with mock.patch.object(runner, "IS_WIN", True):
            core.Flow._stop(Proc())
        self.assertEqual(calls, ["terminate", "wait", "kill", "wait"])

    def test_sudo_is_skipped_on_windows(self):
        with mock.patch.object(runner, "IS_WIN", True):
            self.assertEqual(self.flow().sudo_prefix("always"), ([], None))

    def test_scripts_run_with_a_console_on_windows(self):
        """창은 pythonw.exe로 뜬다. 그대로 스크립트를 띄우면 그 안의 도구(clang, fastboot)마다 검은 창이 뜨고 출력이 기록에 남지 않는다."""
        folder = self.dir / "Scripts"
        self.assertEqual(runner.console_python(str(folder / "pythonw.exe")), str(folder / "python.exe"))
        self.assertEqual(runner.console_python(str(folder / "python.exe")), str(folder / "python.exe"))
        self.assertEqual(runner.console_python(sys.executable), sys.executable)
        flow, calls = self.flow(), []
        flow.run = lambda argv, **kw: calls.append(str(argv[0])) or (0, "")
        with mock.patch.object(runner, "PYTHON", "python.exe"), mock.patch.object(core.env, "runs", return_value=False):
            flow.script("build_rom")
        self.assertEqual(calls, ["python.exe"])

    def test_run_streams_output_while_running(self):
        flow = self.flow()
        code = "import sys, time\nfor i in range(3):\n    print(i, flush=True)\n    time.sleep(0.2)\n"
        rc, out = flow.run([sys.executable, "-c", code], capture=True)
        self.assertEqual(rc, 0)
        self.assertEqual(out.split(), ["0", "1", "2"])
        self.assertGreaterEqual(len([l for l in flow.ui.lines if l.strip()]), 2)  # 여러 번에 나눠 넘어온다

    def test_run_captures_output_and_reports_task(self):
        flow = self.flow()
        rc, out = flow.run([sys.executable, "-c", "print('안녕')"], label="출력", capture=True)
        self.assertEqual((rc, out.strip()), (0, "안녕"))
        self.assertEqual(flow.ui.tasks[0], ("start", "출력"))
        self.assertEqual(flow.ui.tasks[-1], ("done", "출력", True))
        self.assertNotEqual(flow.run([sys.executable, "-c", "raise SystemExit(3)"])[0], 0)

    def test_progress_lines_are_taken_out_of_output(self):
        """스크립트의 진행 줄은 기록에 찍지 않고 진행으로 바꾼다. 조각으로 나뉘어 와도 된다."""
        progress = {"rest": "", "done": 0, "total": 0, "unit": "bytes", "seen": None}
        take = core.Flow._take_progress
        self.assertEqual(take(progress, "앞줄\n@@npay-pro"), "앞줄\n")  # 진행 줄일 수 있는 끝은 들고 있는다
        self.assertEqual(take(progress, "gress 10 40\n뒷줄\n"), "뒷줄\n")
        self.assertEqual((progress["done"], progress["total"]), (10, 40))
        self.assertEqual(take(progress, "\rProgress: 50%"), "\rProgress: 50%")  # 줄바꿈 없는 진행 표시는 바로 보낸다
        self.assertEqual(take(progress, "@@npay-progress 0 0\n"), "")
        self.assertEqual(progress["total"], 0)  # 전체 0은 진행 표시를 끝낸다
        self.assertEqual(take(progress, "@@npay-progress x y\n"), "@@npay-progress x y\n")  # 형식이 틀리면 그대로
        self.assertEqual(take(progress, "@@npay-progress 3 13 steps\n"), "")
        self.assertEqual((progress["done"], progress["total"], progress["unit"]), (3, 13, "steps"))
        self.assertEqual(take(progress, "@@npay-progress 1 2 parsecs\n"), "@@npay-progress 1 2 parsecs\n")
        flow = self.flow()
        flow._tick_progress("system_a", time.monotonic(), progress)
        self.assertEqual(flow.ui.tasks[-1][:3], ("tick", "system_a", 3 / 13))

    def test_run_turns_script_progress_into_task(self):
        flow = self.flow()
        code = ("import os, time; assert os.environ['NPAY_PROGRESS'] == '1'; "
                "print('@@npay-progress 512 1024', flush=True); time.sleep(1.3); "
                "print('@@npay-progress 1024 1024', flush=True); time.sleep(1.3); print('끝')")
        rc, out = flow.run([sys.executable, "-c", code], label="해시", capture=True)
        self.assertEqual((rc, out.strip()), (0, "끝"))
        ticks = [task for task in flow.ui.tasks if task[0] == "tick"]
        self.assertTrue(ticks)
        self.assertIn(1.0, [task[2] for task in ticks])
        self.assertNotIn("@@npay-progress", "".join(flow.ui.lines))

    def test_run_can_be_cancelled_only_when_allowed(self):
        flow = self.flow()
        flow.ui.cancel = True
        started = time.monotonic()
        with self.assertRaises(Cancelled):
            flow.run([sys.executable, "-c", "import time; time.sleep(30)"])
        self.assertLess(time.monotonic() - started, 10)
        rc, _ = flow.run([sys.executable, "-c", "pass"], cancellable=False)
        self.assertEqual(rc, 0)

    def test_write_needs_yes_and_fills_confirmation(self):
        with self.assertRaises(Abort):
            self.flow([False]).confirm_write("UNLOCK-SECCFG", "seccfg에 써요.")
        flow = self.flow([True])
        self.assertEqual(flow.confirm_write("UNLOCK-SECCFG", "seccfg에 써요."), "UNLOCK-SECCFG")
        self.assertIn("seccfg에 써요.", flow.ui.questions[-1])


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.session = self.dir / "session"
        self.session.mkdir()
        (self.session / "emmc_user_full.bin").write_bytes(bytes(3 << 20) + b"user")
        (self.session / "seccfg-before.bin").write_bytes(b"seccfg")
        (self.session / ".state").write_text("숨은 파일")

    def tearDown(self):
        self.tmp.cleanup()

    def test_sums_zip_and_unzip_round_trip(self):
        ticks = []
        archive.write_sums(self.session, ["emmc_user_full.bin", "seccfg-before.bin"], lambda d, t: ticks.append(d))
        self.assertEqual(ticks[-1], (3 << 20) + 4 + 6)
        with self.assertRaises(ValueError):
            archive.write_sums(self.session, ["seccfg-before.bin"], lambda d, t: None)
        self.assertEqual(set(archive.read_sums(self.session)), {"emmc_user_full.bin", "seccfg-before.bin"})

        dest = self.dir / "backups" / "npay-connect-SERIAL.zip"
        archive.make_zip(self.session, dest, lambda d, t: None, lambda d, t: None)
        with zipfile_names(dest) as names:
            self.assertIn("npay-connect-SERIAL/emmc_user_full.bin", names)
            self.assertNotIn("npay-connect-SERIAL/.state", names)
        restored = archive.unzip(dest, self.dir / "restored", lambda d, t: None)
        self.assertEqual((restored / "seccfg-before.bin").read_bytes(), b"seccfg")
        self.assertFalse((self.dir / "restored.part").exists())

    def test_zip_rejects_files_that_differ_from_sums(self):
        archive.write_sums(self.session, ["seccfg-before.bin"], lambda d, t: None)
        (self.session / "seccfg-before.bin").write_bytes(b"changed")
        dest = self.dir / "bad.zip"
        with self.assertRaises(ValueError):
            archive.make_zip(self.session, dest, lambda d, t: None, lambda d, t: None)
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_name("bad.zip.part").exists())

    def test_releases_newest_first(self):
        out = self.dir / "out"
        for name, variant, age in (("old", "gapps", 100), ("new", "vanilla", 0), ("broken", "gapps", 0)):
            d = out / name
            d.mkdir(parents=True)
            (d / "manifest.json").write_text(json.dumps({"variant": variant}))
            if name != "broken":
                (d / "system.img").write_bytes(b"x")
            stamp = time.time() - age
            import os
            os.utime(d / "manifest.json", (stamp, stamp))
        rows = archive.releases(out)
        self.assertEqual([p.name for p, _, _ in rows], ["new", "old"])
        self.assertEqual(rows[0][1]["variant"], "vanilla")


class zipfile_names:
    def __init__(self, path):
        import zipfile
        self.zf = zipfile.ZipFile(path)

    def __enter__(self):
        return self.zf.namelist()

    def __exit__(self, *exc):
        self.zf.close()


if __name__ == "__main__":
    unittest.main()
