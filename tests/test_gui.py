"""설치 도우미 창(app.gui)의 호스트 테스트. 화면 없이(offscreen) 띄운다. PySide6가 없으면 건너뛴다."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QAbstractItemView, QApplication, QComboBox, QDialog, QLabel, QPushButton, QWidget,
    )
    from app import gui, gui_dialogs, gui_stage, gui_theme, gui_widgets, i18n, runner, toolchain
    from app.ui import Option
except ImportError:  # PySide6가 없는 Python
    gui = None

FIELDS = [
    Option("screen", "화면", [("on", "켬"), ("off", "끔")], "on", ""),
    Option("keyboard-languages", "키보드", [("ko", "한국어"), ("en-US", "영어"), ("ja", "일본어"), ("de", "독일어")],
           ["ko", "en-US"], "", True),
] if gui else []


def request(kind, **payload):
    return {"kind": kind, "event": threading.Event(), "result": None, **payload}


@unittest.skipIf(gui is None, "PySide6 없음")
class GuiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.saved_lang = i18n.language()

    def setUp(self):
        i18n.set_language("ko")
        # 실제 work/run-state.json(진행 중인 설치)에 기대지 않도록 빈 임시 경로를 쓴다.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch = mock.patch.object(gui.core, "STATE_PATH", Path(tmp.name) / "run-state.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.logs = Path(tmp.name) / "logs"
        patch = mock.patch.object(gui, "LOGS_DIR", self.logs)
        patch.start()
        self.addCleanup(patch.stop)
        self.window = gui.MainWindow()

    def tearDown(self):
        self.window.worker = None  # 테스트가 실패해 실행 중 표시가 남아도 닫을 때 '창을 닫을까요?'를 묻지 않게
        self.window.close()
        i18n.set_language(self.saved_lang)

    def test_window_log_keeps_what_the_window_shows(self):
        """창 기록은 work/logs/window-*.log에도 남는다. 안내는 시각과 종류를 붙이고, 명령 출력은 그대로 쓴다."""
        w = self.window
        w.on_log("빌드를 시작해요.", "heading")
        w.on_log("kotlinc 오류\r\n", "output")
        w.on_log("진행 1%\r진행 2%", "output")
        w.on_log("빌드에 실패했어요.", "warn")
        files = list(self.logs.glob("window-*.log"))
        self.assertEqual(len(files), 1)  # 창 하나에 파일 하나
        lines = files[0].read_bytes().decode("utf-8").split("\n")  # \r도 그대로 남았는지 본다
        i = next(n for n, line in enumerate(lines) if line.endswith("heading] 빌드를 시작해요."))
        self.assertRegex(lines[i], r"^\[\d\d:\d\d:\d\d heading\] ")
        self.assertEqual(lines[i + 1:i + 3], ["kotlinc 오류", "진행 1%\r진행 2%"])
        self.assertRegex(lines[i + 3], r"^\[\d\d:\d\d:\d\d warn\] 빌드에 실패했어요\.$")  # 줄 중간에서 시작하지 않는다

    def test_window_log_keeps_recent_files(self):
        self.logs.mkdir(exist_ok=True)
        for i in range(25):
            (self.logs / f"window-20260101-0000{i:02d}-1.log").write_text("old", encoding="utf-8")
        log = gui.WindowLog()
        log.write("say", "새 창")
        self.assertEqual(len(list(self.logs.glob("window-*.log"))), gui.WindowLog.KEEP)
        self.assertFalse((self.logs / "window-20260101-000000-1.log").exists())  # 가장 오래된 것부터 지운다
        newest = max(self.logs.glob("window-*.log"))
        self.assertIn("새 창", newest.read_text(encoding="utf-8"))
        log.write("output", "이어서")
        with mock.patch.object(gui, "open", mock.Mock(side_effect=PermissionError), create=True):
            log.write("output", "못 쓴 글")  # 쓰지 못해도 창은 그대로 동작한다
        self.assertTrue(newest.read_text(encoding="utf-8").endswith("새 창\n이어서"))

    def test_window_log_is_not_left_open(self):
        """Windows에서는 열어 둔 파일이 있으면 폴더를 지우지 못해, 창 시험이 모두 실패하고 2단계가 '테스트가 실패했어요'로 끝났다."""
        opened, real = [], open

        def watched(*args, **kwargs):
            opened.append(real(*args, **kwargs))
            return opened[-1]

        with mock.patch.object(gui, "open", watched, create=True):
            log = gui.WindowLog()
            log.write("say", "하나")
            log.write("output", "둘")
        self.assertTrue(opened)
        self.assertTrue(all(f.closed for f in opened))

    def test_output_rewrites_progress_line(self):
        w = self.window
        w.log.clear()
        w.on_log("어댑터를 다시 꽂아요.", "notice")
        w.on_log("Progress: 10%\rProgress: 20%", "output")
        w.on_log("\rProgress: 30%\n완료\n", "output")
        lines = w.log.toPlainText().splitlines()
        self.assertIn("Progress: 30%", lines)
        self.assertNotIn("Progress: 20%", lines)
        self.assertEqual(lines[-1], "완료")
        self.assertFalse(w.notice.isHidden())
        # Windows 프로그램의 \r\n은 줄바꿈이다. 진행 줄로 보면 줄이 지워져 빈 줄만 남았다.
        w.on_log("BROM 연결\r\nDA 보내기\r\n", "output")
        self.assertEqual(w.log.toPlainText().splitlines()[-2:], ["BROM 연결", "DA 보내기"])
        # 명령 출력은 앞의 안내 문구 색을 물려받지 않는다.
        block = w.log.document().findBlock(w.log.toPlainText().index("Progress: 30%"))
        notice_color = gui_theme.theme()["amber_ink"].lower()
        self.assertNotEqual(block.begin().fragment().charFormat().foreground().color().name(), notice_color)
        # 세션 이벤트에도 남는다.
        kinds = [e["kind"] for e in w.events.since(0)[0]]
        self.assertIn("notice", kinds)
        self.assertIn("output", kinds)

    def test_options_dialog_defaults_and_multi(self):
        dialog = gui_dialogs.OptionsDialog(self.window, "ROM 빌드 옵션", FIELDS)
        self.assertEqual(dialog.result_values(), {"screen": "on", "keyboard-languages": ["ko", "en-US"]})
        multi = dialog.multis["keyboard-languages"]
        multi.search.setText("일본")  # 검색은 보이는 항목만 거른다
        hidden = [multi.list.item(i).isHidden() for i in range(multi.list.count())]
        self.assertEqual(hidden, [True, True, False, True])
        multi.set_selected(["ja", "ko"])
        self.assertEqual(dialog.result_values()["keyboard-languages"], ["ko", "ja"])  # choices 순서
        multi.search.clear()
        rect = multi.list.visualItemRect(multi.list.item(3))  # 줄을 한 번 누르면 한 번만 바뀐다
        QTest.mouseClick(multi.list.viewport(), Qt.LeftButton, pos=rect.center())
        self.assertEqual(dialog.result_values()["keyboard-languages"], ["ko", "ja", "de"])
        multi.set_selected([])
        self.assertFalse(dialog.ok.isEnabled())  # 하나 이상 골라야 한다
        multi.set_selected(["de"])
        self.assertTrue(dialog.ok.isEnabled())

    def test_danger_ask_is_warning(self):
        """기기 쓰기 경고: 빨간 문장, 왼쪽 '아니요'(기본, 회색 면, 포커스), 오른쪽 '진행하기'(빨간 면). Esc는 아니요."""
        req = request("ask", question="계속 켜 둘까요?", default=False, danger=True)
        box, read = self.window._dialog(req)
        self.assertIsInstance(box, gui_dialogs.MessageDialog)
        self.assertEqual(box.kind, "danger")
        self.assertEqual(box.default_button().text(), gui.t("common.no"))
        self.assertEqual(box.text.objectName(), "messageDanger")  # 빨간 문장
        box.show()
        self.app.processEvents()
        self.assertEqual(box.text.palette().color(box.text.foregroundRole()).name(), gui_theme.theme()["red_ink"].lower())
        yes, no = box.buttons["yes"], box.buttons["no"]
        self.assertEqual(yes.text(), gui.t("common.proceed"))
        self.assertEqual(yes.objectName(), "dangerSolid")  # 위험한 쪽은 빨간 면
        self.assertEqual(no.objectName(), "")  # 기본(아니요)은 회색 면
        self.assertLess(no.mapTo(box, no.rect().topLeft()).x(), yes.mapTo(box, yes.rect().topLeft()).x())
        self.assertTrue(no.hasFocus() or QApplication.focusWidget() is None)
        box.reject()  # Esc는 '아니요'
        self.assertEqual(read(), (False, False))
        box.close()

    def test_ask_dialog_yes_and_layout(self):
        """일반 질문은 기본 '예'가 파랑이고 포커스를 받는다. 버튼은 다른 대화상자처럼 오른쪽에 [아니요][예] 순서다."""
        req = request("ask", question="진행할까요?", default=True)
        box, read = self.window._dialog(req)
        self.assertEqual(box.kind, "question")
        self.assertEqual(box.text.objectName(), "message")
        self.assertEqual(box.default_button(), box.buttons["yes"])
        self.assertEqual(box.buttons["yes"].objectName(), "primary")
        self.assertEqual(box.buttons["no"].objectName(), "")
        self.assertEqual(list(box.buttons), ["no", "yes"])
        box.show()
        self.app.processEvents()
        no, yes = box.buttons["no"], box.buttons["yes"]
        self.assertLess(no.mapTo(box, no.rect().topLeft()).x(), yes.mapTo(box, yes.rect().topLeft()).x())
        self.assertEqual(box.layout_.contentsMargins().left(), 28)  # BaseDialog와 같은 여백
        # 확인·멈춤 대화상자도 같은 순서: 왼쪽 '멈춤', 오른쪽 '확인'(기본).
        choose = gui_dialogs.ChooseDialog(self.window, "고르세요", ["a", "b"], 0)
        choose.show()
        self.app.processEvents()
        cancel = choose.cancel_button
        self.assertLess(cancel.mapTo(choose, cancel.rect().topLeft()).x(), choose.ok.mapTo(choose, choose.ok.rect().topLeft()).x())
        self.assertTrue(choose.ok.isDefault())
        choose.close()
        box.buttons["yes"].click()
        self.assertEqual(read(), (True, False))

    def test_long_answers_are_stacked(self):
        """버튼 글이 길어 나란히 들어가지 않으면 위아래로 쌓고 '예'를 위에 둔다."""
        box, _ = self.window._dialog(request("ask", question="시작했나요?", default=True, labels=("화면이 켜지고 삼성 로고가 나왔어요" * 2, "아니요")))
        box.show()
        self.app.processEvents()
        yes, no = box.buttons["yes"], box.buttons["no"]
        self.assertLess(yes.geometry().bottom(), no.geometry().top())
        self.assertEqual(yes.width(), no.width())
        box.close()

    def test_options_request_round_trip(self):
        req = request("options", title="옵션", fields=FIELDS)

        def fake_exec(dialog):
            combo = dialog.combos["screen"]
            combo.setCurrentIndex(combo.findData("off"))
            dialog.accept()
            return QDialog.Accepted
        original = gui_dialogs.OptionsDialog.exec
        gui_dialogs.OptionsDialog.exec = fake_exec
        try:
            self.window.on_request(req)
        finally:
            gui_dialogs.OptionsDialog.exec = original
        self.assertTrue(req["event"].is_set())
        self.assertEqual(req["result"], {"screen": "off", "keyboard-languages": ["ko", "en-US"]})

    def test_remote_answer_closes_dialog(self):
        """터미널(세션)이 답하면 열린 대화상자가 닫히고 그 값으로 이어 간다."""
        w = self.window
        req = request("options", title="옵션", fields=FIELDS)
        replies = []

        def answer():
            status = w.handle_remote("status", {})
            q = status["question"]
            self.assertEqual(q["kind"], "options")
            self.assertTrue(q["fields"][1]["multi"])
            bad = {"op": "answer", "args": {"id": q["id"], "value": {"keyboard-languages": []}},
                   "event": threading.Event(), "reply": None}
            w.on_remote(bad)
            replies.append(bad["reply"])
            good = {"op": "answer", "args": {"id": q["id"], "value": {"screen": "off", "keyboard-languages": ["de"]}},
                    "event": threading.Event(), "reply": None}
            w.on_remote(good)
            replies.append(good["reply"])
        QTimer.singleShot(50, answer)
        w.on_request(req)  # 대화상자가 열리고, 위의 답이 닫는다
        self.assertFalse(replies[0]["ok"])
        self.assertTrue(replies[1]["ok"])
        self.assertEqual(req["result"], {"screen": "off", "keyboard-languages": ["de"]})
        self.assertIsNone(w.pending)

    def test_remote_cancel_and_ask(self):
        w = self.window
        req = request("ask", question="진행할까요?", default=True)
        QTimer.singleShot(50, lambda: w.remote_answer(w.pending["id"], False, False))
        w.on_request(req)
        self.assertIs(req["result"], False)
        req = request("choose", question="고르세요", options=["a", "b"], default=0)
        QTimer.singleShot(50, lambda: w.remote_answer(w.pending["id"], None, True))
        w.on_request(req)
        self.assertTrue(req.get("cancelled"))

    def test_steps_states_and_current(self):
        w = self.window
        self.assertEqual(w.step_list.count(), len(gui.core.STEP_NAMES))
        w.on_steps({"setup": "done", "dump": "failed", "unlock": "running"}, "unlock")
        items = {w.step_list.item(i).data(gui_widgets.STEP_ROLE): w.step_list.item(i) for i in range(w.step_list.count())}
        self.assertEqual(items["setup"].data(gui_widgets.STATE_ROLE), "done")
        self.assertEqual(items["dump"].data(gui_widgets.STATE_ROLE), "failed")
        self.assertTrue(items["unlock"].data(gui_widgets.CURRENT_ROLE))
        self.assertEqual(items["install"].data(gui_widgets.STATE_ROLE), "pending")
        self.assertNotIn("build", items)  # ROM 빌드는 단계가 아니다
        self.assertEqual(w.pulse_timer.isActive(), gui_theme.motion_allowed())  # 진행 중 LED만 깜빡인다
        w.on_steps({}, "backup", idle=True)
        self.assertEqual(items["backup"].data(gui_widgets.STATE_ROLE), "next")
        self.assertEqual(w.handle_remote("status", {})["steps"]["backup"], "next")
        self.assertFalse(w.pulse_timer.isActive())

    def test_overall_heading_and_progress_bar(self):
        """머리에는 'N / 5', 단계 제목, 설명, 오른쪽에 전체 진행률과 이 단계의 남은 시간. 전체 진행 막대는 진행률 글자 옆에 있다."""
        w = self.window
        self.assertTrue(w.task_card.isHidden())  # 작업 카드는 진행 중에만 보인다
        self.assertTrue(w.overall_bar.isVisibleTo(w.main_page))
        w.worker = object()
        w.last_step = None
        w.on_overall(0.46, 2, 5470, 180, 2900)
        self.assertEqual(w.step_index.text(), "3 / 5")
        self.assertEqual(w.step_title.text(), gui.core.step_title("unlock"))
        self.assertEqual(w.step_sub.text(), gui.core.step_detail("unlock"))
        self.assertEqual(w.task_label.text(), gui.core.step_title("unlock"))  # 작업이 없으면 단계 이름
        self.assertEqual(w.eta_label.text(), gui.t("main.eta_remaining", duration=runner.fmt_dur(180)))
        self.assertEqual(w.overall_bar.value(), 460)
        self.assertEqual(w.overall_pct.text(), "46%")
        # 이 단계에서 90초 지났으면 단계 몫(180 / 전체 예상 5370초)의 절반만큼 더 찬다. 남은 시간은 90초.
        w.step_clock = (time.monotonic() - 90, 180)
        w._tick()
        total = 2900 / (1 - 0.46)
        self.assertAlmostEqual(w.overall_bar.value() / 1000, 0.46 + 180 / total * 0.5, places=2)
        self.assertEqual(w.eta_label.text(), gui.t("main.eta_remaining", duration=runner.fmt_dur(90)))
        self.assertEqual(w.task_bar.value(), 500)  # 작업이 없으면 작업 카드는 단계 경과 / 예상
        # 작업 진행도를 알면 그 값을 쓰고, 막대는 한 단계 안에서 줄어들지 않는다.
        w.on_task_start("seccfg", 90, "command")
        self.assertEqual(w.task_label.text(), "seccfg")
        w.on_task("seccfg", 0.8, 30, 58, "")
        self.assertAlmostEqual(w.overall_bar.value() / 1000, 0.46 + 180 / total * 0.8, places=2)
        before = w.overall_bar.value()
        w.on_task("seccfg", 0.1, 31, 58, "")
        self.assertEqual(w.overall_bar.value(), before)
        self.assertEqual(w.overall_pct.text(), f"{before / 10:.0f}%")
        self.assertEqual(w.task_bar.value(), 800)  # 작업 카드도 줄어들지 않는다
        self.assertIn("10.0%", w.handle_remote("status", {})["task"]["info"])  # 터미널에는 작업 진행률도 싣는다
        w.on_task_done("seccfg", 40, True)
        self.assertEqual(w.task_label.text(), gui.core.step_title("unlock"))
        w.worker = None

    def test_start_page_language_and_output_folder(self):
        """체크포인트가 없으면 시작 화면에서 언어와 산출물 폴더를 고르고 본 화면으로 간다."""
        import tempfile
        from unittest import mock
        tmp = tempfile.TemporaryDirectory()
        saved = i18n.SETTINGS
        i18n.SETTINGS = Path(tmp.name) / "settings.json"
        state = Path(tmp.name) / "run-state.json"
        try:
            with mock.patch.object(gui.core, "STATE_PATH", state):
                w = gui.MainWindow()
                page = w.start_page
                self.assertIs(w.stack.currentWidget(), page)
                self.assertFalse(hasattr(w, "language_switch"))  # 머리글의 언어 전환은 없다
                page.language_buttons["en"].click()
                self.assertEqual(i18n.language(), "en")
                self.assertEqual(page.start_button.text(), "Start")
                page.folder.setText(str(gui.core.ROOT / "work" / "out"))
                page.start_button.click()
                self.assertFalse(page.error.isHidden())  # 프로그램 폴더 안은 안 된다
                self.assertIs(w.stack.currentWidget(), page)
                page.folder.setText(str(Path(tmp.name) / "out"))
                self.assertEqual(Path(page.tools.text()), toolchain.TEMP)  # 지금 쓰는 도구 폴더
                page.tools.setText(str(gui.core.ROOT / "work" / "tools"))
                page.start_button.click()
                self.assertFalse(page.error.isHidden())  # 도구 폴더도 프로그램 폴더 안은 안 된다
                page.tools.setText(str(Path(tmp.name) / "tools"))
                with mock.patch.object(gui.folders, "set_tools_dir") as set_tools:
                    page.start_button.click()
                set_tools.assert_called_once_with((Path(tmp.name) / "tools").resolve())
                self.assertIs(w.stack.currentWidget(), w.main_page)
                self.assertEqual(gui.core.State(state).get("output_dir"), str((Path(tmp.name) / "out").resolve()))
                self.assertEqual(i18n.saved_language(), "en")
                w.close()
                self.assertIs(gui.MainWindow().stack.currentWidget().__class__, QWidget)  # 다음부터는 본 화면
        finally:
            i18n.SETTINGS = saved
            tmp.cleanup()

    def test_temp_paths_become_links(self):
        """OS 임시 폴더 경로는 <임시 폴더>/…로 줄이고, 누르면 그 폴더를 연다. 조사와 끝 마침표는 경로가 아니다."""
        base = tempfile.gettempdir()
        path = os.path.join(base, "npay-connect", "downloads", "gsi")
        temp = gui.t("main.temp_folder")
        parts = gui_widgets.split_temp_paths(f"{path}에 받았어요.")
        self.assertEqual(parts, [(temp + path[len(base):], path), ("에 받았어요.", None)])
        self.assertEqual(gui_widgets.shorten_temp_paths(f"'{base}'"), f"'{temp}'")
        self.assertEqual(gui_widgets.split_temp_paths(base + "2/x"), [(base + "2/x", None)])  # 이름이 이어지면 다른 폴더
        self.assertEqual(gui_widgets.split_temp_paths("/usr/bin"), [("/usr/bin", None)])

        w = self.window
        w.on_log(f"받는 곳: {path}", "say")
        self.assertIn(f"받는 곳: {temp}", w.log.toPlainText())
        self.assertNotIn(base, w.log.toPlainText())
        w.append_output(f"saved {path}/x.7z\n")
        self.assertIn(f"saved {temp}", w.log.toPlainText())
        block = w.log.document().lastBlock().previous()
        anchors = []
        it = block.begin()
        while not it.atEnd():
            if it.fragment().charFormat().isAnchor():
                anchors.append(it.fragment().charFormat().anchorHref())
            it += 1
        self.assertEqual(anchors, [path + "/x.7z"])

        label = gui_widgets.wrap_label(f"{path}에 있어요")
        self.assertEqual(label.textFormat(), Qt.RichText)
        self.assertIn(f'href="{path}"', label.text())
        self.assertNotIn(base + "<", label.text())
        with mock.patch.object(gui_widgets.QDesktopServices, "openUrl") as opened:
            label.linkActivated.emit(path)
            gui_widgets.open_folder(path + "/없는파일.7z")
        self.assertEqual(opened.call_count, 2)
        self.assertEqual(gui_widgets.wrap_label("그냥 글").textFormat(), Qt.PlainText)

    def test_task_card_shows_task_progress(self):
        """작업 카드: 진행률을 아는 작업이면 막대가 그 값이고 오른쪽에 크기·속도·남은 시간, 모르면 경과 시간이다."""
        w = self.window
        w.worker = object()
        w.on_task_start("해시 계산", 0, "file")
        w.on_task("해시 계산", None, 1, None, "")
        self.assertTrue(w.task_info.text().startswith(gui.t("main.task_elapsed", duration="").strip()))
        w.on_task("해시 계산", 0.25, 30, 90, "1.0 GB/4.0 GB · 32.0 MB/s")
        self.assertEqual(w.task_bar.value(), 250)
        self.assertEqual(w.task_info.text(),
                         "1.0 GB/4.0 GB · 32.0 MB/s · " + gui.t("main.task_remaining", duration=runner.fmt_dur(90)))
        w.on_task_done("해시 계산", 120, True)
        self.assertNotIn("GB", w.task_info.text())
        self.assertEqual(w.task_info.toolTip(), gui.t("main.task_finished", duration=runner.fmt_dur(120)))
        w.worker = None

    def test_eta_at_top_right(self):
        """오른쪽 위 시간: 쉬는 중에는 이 단계의 예상 시간, 진행 중에는 이 단계의 남은 시간, 다 마치면 마친 시각."""
        w = self.window
        w.on_overall(0.2, 1, 0, 120, 600)
        self.assertEqual(w.eta_label.text(), gui.t("main.task_expect", duration=runner.fmt_dur(120)))
        w.worker = object()
        w.last_step = None
        w.on_overall(0.2, 1, 0, 120, 600)
        w.step_clock = (time.monotonic() - 30, 120)
        w._tick()
        self.assertEqual(w.eta_label.text(), gui.t("main.eta_remaining", duration=runner.fmt_dur(90)))
        w.step_clock = (time.monotonic() - 300, 120)  # 예상을 넘기면 비운다
        w._tick()
        self.assertEqual(w.eta_label.text(), "")
        w.worker = None

    def test_download_task_line(self):
        w = self.window
        w.worker = object()
        w.on_task_start("HeliBoard_4.2-release.apk", 120, "download")
        w.on_task("HeliBoard_4.2-release.apk", 0.5, 3, 80, "1.2MB/s")
        self.assertEqual(w.task_label.text(), "HeliBoard_4.2-release.apk")
        self.assertEqual(w.task_info.text(),
                         "1.2MB/s · " + gui.t("main.task_remaining", duration=runner.fmt_dur(80)))
        self.assertEqual(w.task_bar.value(), 500)  # 다운로드 진행률
        w.worker = None

    def test_stop_disabled_while_writing(self):
        w = self.window
        w.worker = object()  # 실행 중인 것처럼
        w.on_busy(False)
        self.assertFalse(w.action_button.isEnabled())
        self.assertEqual(w.stop_hint.text(), gui.t("main.stop_button.writing"))  # 왜 못 누르는지 옆에 적는다
        w.on_busy(True)
        self.assertTrue(w.action_button.isEnabled())
        self.assertEqual(w.action_button.text(), gui.t("main.stop_button"))
        self.assertEqual(w.stop_hint.text(), "")
        w.worker = None
        w.update_buttons()

    def test_one_action_button(self):
        """버튼은 '초기화', '이전', '다음/멈춤'(쉬면 '다음', 진행 중이면 '멈춤'), '기록 보기'와 위쪽 탭 셋이다.
        단계 목록은 고를 수 없다(툴팁은 남는다)."""
        w = self.window
        buttons = [b for b in w.main_page.findChildren(QPushButton) if b.isVisibleTo(w.main_page)]
        self.assertCountEqual(buttons, [w.reset_button, w.back_button, w.action_button, w.log_button,
                                       w.install_button, w.update_button, w.menu_button])
        self.assertEqual(w.action_button.objectName(), "primary")
        self.assertEqual(w.reset_button.objectName(), "link")
        self.assertEqual(w.step_list.selectionMode(), QAbstractItemView.NoSelection)
        w.step_list.setCurrentRow(2)
        self.assertEqual(w.step_list.selectedItems(), [])
        self.assertIn(gui.core.step_detail("dump"), w.step_list.item(1).toolTip())

    def state_window(self, data):
        """체크포인트(data, None이면 없음)를 둔 임시 경로로 창을 만든다."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name) / "run-state.json"
        if data is not None:
            state.write_text(json.dumps(data), encoding="utf-8")
        patch = mock.patch.object(gui.core, "STATE_PATH", state)
        patch.start()
        self.addCleanup(patch.stop)
        w = gui.MainWindow()
        self.addCleanup(w.close)
        return w, state

    def test_back_button_moves_checkpoint_back(self):
        """'이전'은 왼쪽 아래, '다음'은 오른쪽 아래에 있고, 이전은 체크포인트의 다음 단계를 하나 앞으로 옮긴다."""
        data = {"output_dir": "/tmp/out", "next": "backup", "step_setup": "done",
                "step_dump": "done", "step_unlock": "done", "unlock_confirmed": True}
        w, state = self.state_window(data)
        w.continue_pending = False  # 뜰 때 묻는 '계속하시겠습니까?'는 다른 테스트에서 본다
        w.resize(900, 640)
        w.show()
        QApplication.processEvents()
        back, action = w.back_button, w.action_button
        self.assertLess(back.mapTo(w, back.rect().topLeft()).x(), action.mapTo(w, action.rect().topLeft()).x())
        self.assertGreater(action.mapTo(w, action.rect().topRight()).x(), w.width() * 3 // 4)
        self.assertEqual(back.text(), "이전")
        self.assertTrue(back.isEnabled())
        asked = []

        def answer(choice):
            def fake_exec(dialog):
                asked.append(dialog.title.text())
                dialog.choice = choice
                return 0
            return fake_exec
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("no")):  # 언락은 기기에 쓰는 단계라 묻는다
            w.on_back()
        self.assertEqual(asked, ["기기에 쓰는 단계로 돌아갈까요?"])
        self.assertEqual(json.loads(state.read_text())["next"], "backup")
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")):
            w.on_back()
        saved = json.loads(state.read_text())
        self.assertEqual(saved["next"], "unlock")
        self.assertNotIn("step_unlock", saved)
        self.assertTrue(saved["unlock_confirmed"])  # 하위 단계 기록은 남겨 다시 할 때 확인만 한다
        self.assertIn(gui.core.step_title("unlock"), action.text())
        asked.clear()
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")):  # 쓰지 않는 단계는 묻지 않는다
            w.on_back()
            w.on_back()
            w.on_back()
        self.assertEqual(asked, [])
        self.assertEqual(json.loads(state.read_text())["next"], "setup")
        self.assertFalse(back.isEnabled())  # 1단계에서는 더 돌아갈 곳이 없다
        w.on_back()
        self.assertEqual(json.loads(state.read_text())["next"], "setup")
        # 다 끝난 흐름에서는 마지막 단계로 돌아간다.
        w, state = self.state_window({"output_dir": "/tmp/out", "next": "finished", "finished_at": "2026-12-14 13:00",
                                      "step_install": "done"})
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")):
            w.on_back()
        saved = json.loads(state.read_text())
        self.assertEqual(saved["next"], "install")
        self.assertNotIn("finished_at", saved)
        self.assertNotIn("step_install", saved)
        # 진행 중에는 누를 수 없다.
        w.worker = object()
        w.update_buttons()
        self.assertFalse(w.back_button.isEnabled())
        w.worker = None

    def test_next_button_follows_checkpoint(self):
        w, _ = self.state_window(None)
        self.assertEqual(w.action_button.text(), gui.t("main.next_button", number=1, title=gui.core.step_title("setup")))
        self.assertEqual(w.action_button.text(), "다음: 1. " + gui.core.step_title("setup"))
        w, _ = self.state_window({"output_dir": "/tmp/out", "next": "unlock", "step_dump": "done"})
        self.assertEqual(w.action_button.text(), "다음: 3. " + gui.core.step_title("unlock"))
        self.assertTrue(w.action_button.isEnabled())
        w, _ = self.state_window({"output_dir": "/tmp/out", "next": "finished", "finished_at": "2026-12-13 10:00"})
        self.assertTrue(w.action_button.isEnabled())  # 다 끝났으면 '처음으로'가 된다
        self.assertEqual(w.action_button.text(), "처음으로")
        self.assertEqual(w.step_title.text(), gui.t("main.finished_all"))
        self.assertEqual(w.overall_bar.value(), 1000)
        self.assertEqual(w.overall_pct.text(), "100%")
        self.assertEqual(w.eta_label.text(), gui.t("main.finished_at", when="2026-12-13 10:00"))

    def test_restart_after_finishing(self):
        """다 마친 뒤 '처음으로'는 진행 기록을 지울지 묻고(기본 아니요), 예면 체크포인트를 지우고 시작 화면으로 간다."""
        w, state = self.state_window({"output_dir": "/tmp/out", "next": "finished", "finished_at": "2026-12-13 10:00",
                                      "step_install": "done"})
        asked = []

        def answer(choice):
            def fake_exec(dialog):
                asked.append((dialog.kind, dialog.title.text()))
                dialog.choice = choice
                return 0
            return fake_exec
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("no")), mock.patch.object(w, "start") as start:
            w.on_action()
            start.assert_not_called()  # 다 끝난 흐름에서 '다음'을 시작하지 않는다
        self.assertEqual(asked, [("warning", "진행 기록을 지울까요?")])
        self.assertTrue(state.exists())
        self.assertIs(w.stack.currentWidget(), w.main_page)
        w.events.add("say", "지난 기록")
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")):
            w.on_action()
        self.assertFalse(state.exists())
        self.assertIs(w.stack.currentWidget(), w.start_page)
        self.assertNotIn("지난 기록", [e["text"] for e in w.events.since(0)[0]])
        self.assertEqual(w.action_button.text(), "다음: 1. " + gui.core.step_title("setup"))

    def test_next_runs_one_step_with_worker(self):
        """'다음'은 Worker(mode="next")를 띄운다. 한 단계를 마치면 기록에 한 줄만 남기고 대화상자는 띄우지 않는다."""
        w, _ = self.state_window({"output_dir": "/tmp/out", "next": "dump", "step_setup": "done"})
        with mock.patch.object(gui, "Worker") as worker, \
                mock.patch.object(gui_dialogs.MessageDialog, "exec", return_value=0) as shown:
            w.action_button.click()
            self.assertEqual(worker.call_args.args[2], "next")
            self.assertTrue(w.tick_timer.isActive())
            self.assertEqual(w.action_button.text(), gui.t("main.stop_button"))  # 진행 중에는 같은 버튼이 멈춤
            self.assertEqual(w.action_button.objectName(), "danger")
            self.assertTrue(w.action_button.isEnabled())
            w.action_button.click()
            self.assertTrue(w.cancel_event.is_set())
            self.assertFalse(w.action_button.isEnabled())  # 멈추는 중에는 다시 못 누른다
            message = gui.t("main.finished_step", number=2, title=gui.core.step_title("dump"))
            w.on_finished("step", message)
            self.assertEqual(shown.call_count, 0)
            self.assertIn(message, w.log.toPlainText())
            self.assertFalse(w.tick_timer.isActive())
            for status in ("done", "stopped", "error"):  # 전부 완료, 멈춤, 오류는 대화상자로 알린다
                w.start("next")
                w.on_finished(status, "x")
            self.assertEqual(shown.call_count, 3)

    def test_worker_next_mode_runs_single_step(self):
        flow = mock.Mock()
        flow.plan_start.return_value = "dump"
        flow.next_step.return_value = "unlock"
        got = []
        with mock.patch.object(gui.core, "Flow", return_value=flow), mock.patch.object(gui.env, "refresh"):
            worker = gui.Worker(gui.Bridge(), threading.Event(), "next")
            worker.finished_with.connect(lambda *a: got.append(a))
            worker.run()
            flow.plan_start.assert_called_with("next", None)
            flow.run_flow.assert_called_with("dump", single=True)
            self.assertEqual(got[-1], ("step", gui.t("main.finished_step", number=2, title=gui.core.step_title("dump"))))
            flow.next_step.return_value = "finished"  # 마지막 단계까지 마쳤다
            worker.run()
            self.assertEqual(got[-1], ("done", gui.t("main.finished_all")))
            worker = gui.Worker(gui.Bridge(), threading.Event(), "resume")  # 세션의 resume은 끝까지 간다
            worker.finished_with.connect(lambda *a: got.append(a))
            worker.run()
            flow.run_flow.assert_called_with("dump", single=False)

    def test_continue_question_on_open(self):
        """진행 중인 체크포인트가 있으면 창이 뜬 직후 '계속하시겠습니까?'를 묻는다."""
        data = {"output_dir": "/tmp/out", "next": "unlock", "step_dump": "done"}
        w, state = self.state_window(data)
        asked = []

        def answer(choice):
            def fake_exec(dialog):
                asked.append((dialog.kind, dialog.title.text()))
                dialog.choice = choice
                return 0
            return fake_exec
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")), mock.patch.object(w, "start") as start:
            w.ask_continue()
            start.assert_called_once_with("next")
        self.assertEqual(asked[-1], ("question", "계속하시겠습니까?"))
        self.assertTrue(state.exists())
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer(None)):  # Esc는 아무것도 하지 않는다
            w.ask_continue()
        self.assertTrue(state.exists())
        self.assertIs(w.stack.currentWidget(), w.main_page)
        w.events.add("say", "지난 기록")
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("no")):  # 확인에서도 아니요면 그대로 둔다
            w.ask_continue()
        self.assertEqual(asked[-1], ("warning", "진행 기록을 지울까요?"))
        self.assertTrue(state.exists())
        self.assertIs(w.stack.currentWidget(), w.main_page)
        choices = iter(["no", "yes"])

        def no_then_yes(dialog):
            dialog.choice = next(choices)
            return 0
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", no_then_yes):
            w.ask_continue()
        self.assertFalse(state.exists())  # 체크포인트만 지우고 시작 화면으로
        # 터미널 attach에 지운 기록이 다시 나오지 않는다(새로 보여 준 사용법만 남는다)
        self.assertEqual([e["text"] for e in w.events.since(0)[0]], [gui.t("guide.usage")])
        self.assertIs(w.stack.currentWidget(), w.start_page)
        # 다 끝났거나 체크포인트가 없으면 묻지 않는다.
        asked.clear()
        for data in ({"output_dir": "/tmp/out", "next": "finished"}, None):
            w, _ = self.state_window(data)
            with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")):
                w.ask_continue()
        self.assertEqual(asked, [])
        i18n.set_language("en")
        self.assertEqual(gui.t("main.continue_title"), "Continue where you left off?")

    def test_remote_start_closes_continue_question(self):
        w, _ = self.state_window({"output_dir": "/tmp/out", "next": "unlock", "step_dump": "done"})
        with mock.patch.object(gui, "Worker"):
            QTimer.singleShot(50, lambda: w.start("resume"))
            w.ask_continue()  # 대화상자가 열리고, 터미널의 시작이 닫는다
            self.assertIsNone(w.continue_dialog)
            self.assertIsNotNone(w.worker)
            w.worker = None

    def builds_window(self, data=None, builds=()):
        """산출물 폴더(임시)의 builds/에 가짜 빌드(이름, 버전)를 최신순으로 두고 창을 만든다."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "out"
        root = out / "builds"
        for i, (name, version) in enumerate(builds):
            d = root / name
            d.mkdir(parents=True)
            (d / "system.img").write_bytes(b"x")
            (d / "manifest.json").write_text(json.dumps({"ota": {"version": version}, "options": {"rom": "oneui-9", "adb": "off"}}))
            stamp = time.time() - i * 100
            os.utime(d / "manifest.json", (stamp, stamp))
        w, state = self.state_window({"output_dir": str(out), **(data or {})})
        return w, state, root

    def test_builds_tab_counts_builds(self):
        """위쪽 'ROM 빌드' 탭의 숫자는 만든 빌드 수다. 설치 단계가 도는 동안은 메뉴가 꺼진다."""
        w, _, root = self.builds_window(builds=[("oneui-9-6", 6), ("oneui-9-5", 5)])
        self.assertTrue(w.menu_button.isCheckable())
        self.assertFalse(w.menu_button.isChecked())
        self.assertEqual(w.menu_button.text(), "ROM 빌드")
        self.assertEqual(w.menu_button.count, 2)
        self.assertEqual(w.menu_button.accessibleName(), gui.t("main.builds_menu.count", count=2))
        shutil.rmtree(root / "oneui-9-5")
        w.refresh_idle()  # 다시 읽으면 숫자가 바뀐다
        self.assertEqual(w.menu_button.count, 1)
        w.worker = object()  # 설치 단계 진행 중
        w.update_buttons()
        self.assertFalse(w.menu_button.isEnabled())
        w.show_builds()
        self.assertIs(w.work_stack.currentWidget(), w.work_view)
        self.assertFalse(w.menu_button.isChecked())
        w.worker = None
        w.update_buttons()
        self.assertTrue(w.menu_button.isEnabled())

    def test_builds_page_lists_builds_and_builds_new(self):
        """'ROM 빌드' 메뉴는 빌드 카드(이름, 태그, 판·옵션·시각, '폴더')를 보여 주고, '새로 빌드'는 Worker(mode build)를 띄운다.
        빌드 중에는 진행 화면이 'ROM 빌드' 제목이 되고 설치 버튼은 꺼지며, 마치면 목록으로 돌아온다."""
        w, state, root = self.builds_window(builds=[("oneui-9-6", 6), ("oneui-9-5", 5)])
        gui.core.State(state).set("installed_release", str(root / "oneui-9-6"))
        w.show_builds()
        self.assertIs(w.work_stack.currentWidget(), w.builds_page)
        self.assertTrue(w.menu_button.isChecked())
        self.assertFalse(w.install_button.isChecked())
        cards = w.build_cards
        self.assertEqual([c.path.name for c in cards], ["oneui-9-6", "oneui-9-5"])
        self.assertEqual(cards[0].tags, [gui.t("main.builds_installed")])
        self.assertEqual(cards[1].tags, [])
        self.assertIn("5", cards[1].meta.text())
        self.assertIn("builds", w.builds_folder.text())
        with mock.patch.object(gui_widgets.QDesktopServices, "openUrl") as opened:
            cards[0].folder.click()
        self.assertTrue(opened.call_args.args[0].toLocalFile().endswith("oneui-9-6"))
        with mock.patch.object(gui, "Worker") as worker, \
                mock.patch.object(gui_dialogs.MessageDialog, "exec", return_value=0) as shown:
            w.new_build_button.click()
            self.assertEqual(worker.call_args.args[2], "build")
            self.assertTrue(w.building)
            self.assertIs(w.work_stack.currentWidget(), w.work_view)
            self.assertTrue(w.step_index.isHidden() and w.step_list.isHidden())  # 단계 표시 없이 'ROM 빌드'
            self.assertFalse(w.install_button.isEnabled())
            self.assertEqual(w.step_title.text(), gui.core.step_title(gui.core.BUILD))
            self.assertEqual(w.step_sub.text(), gui.t("main.builds_running_sub"))
            self.assertTrue(w.menu_button.isChecked() and w.menu_button.isEnabled())
            self.assertFalse(w.reset_button.isEnabled() or w.back_button.isEnabled() or w.new_build_button.isEnabled())
            self.assertEqual(w.action_button.text(), gui.t("main.stop_button"))
            # 빌드가 알리는 단계 상태·전체 진행은 설치 단계 화면을 바꾸지 않는다(단계 표시는 쉬는 중 그대로).
            w.on_steps({"setup": "running"}, None)
            self.assertEqual(w.step_list.item(0).data(gui_widgets.STATE_ROLE), "next")
            w.on_overall(0.5, 3, 0, 60, 120)
            self.assertEqual(w.step_title.text(), gui.core.step_title(gui.core.BUILD))
            w.show_install()  # 빌드하는 동안은 빌드 화면 그대로
            self.assertIs(w.work_stack.currentWidget(), w.work_view)
            self.assertTrue(w.menu_button.isChecked())
            (root / "npay-new").mkdir()
            (root / "npay-new" / "system.img").write_bytes(b"x")
            (root / "npay-new" / "manifest.json").write_text("{}")
            w.on_finished("built", gui.t("main.finished_build"))
            self.assertEqual(shown.call_count, 0)  # 빌드를 마치면 대화상자 없이 목록으로
        self.assertFalse(w.building)
        self.assertIs(w.work_stack.currentWidget(), w.builds_page)
        self.assertEqual(w.menu_button.count, 3)
        self.assertIn(gui.t("main.finished_build"), w.log.toPlainText())
        w.install_button.click()  # '설치' 탭을 누르면 설치 화면으로
        self.assertIs(w.work_stack.currentWidget(), w.work_view)
        self.assertFalse(w.menu_button.isChecked())
        self.assertFalse(w.step_index.isHidden() or w.step_list.isHidden())

    def test_cards_fit_a_narrow_window(self):
        """창의 가장 좁은 폭에서도 카드의 버튼이 잘리지 않고 설명은 줄을 바꿔 다 보인다. 이름은 자리가 모자랄 때만 줄이고 툴팁으로 보인다."""
        if not QFontDatabase.families():  # Windows의 offscreen에는 글꼴이 없어 모든 글자가 네모로 넓어진다
            self.skipTest("글꼴 없음")
        self.addCleanup(i18n.set_language, "ko")
        for language in ("ko", "en"):
            for name in ("npay-oneui-9", "npay-oneui-9-20261222-2051", "n" * 64):
                with self.subTest(language=language, name=name):
                    i18n.set_language(language)
                    w, _, root = self.builds_window(builds=[(name, 5)])
                    gui.core.State(gui.core.STATE_PATH).set("installed_release", str(root / name))
                    w.resize(w.minimumSize())
                    w.show_builds()
                    w.show()
                    QApplication.processEvents()
                    card, = w.build_cards
                    view = card.parentWidget().parentWidget()  # 스크롤 영역의 보이는 부분
                    button = card.folder
                    self.assertTrue(view.rect().contains(button.rect().translated(button.mapTo(view, QPoint(0, 0)))), button.text())
                    self.assertGreaterEqual(card.meta.height(), card.meta.heightForWidth(card.meta.width()))
                    self.assertTrue(card.rect().contains(card.meta.geometry()))
                    shown = QLabel.text(card.name)
                    self.assertEqual((card.name.text(), card.name.toolTip()), (name, name))
                    if len(name) < 20:
                        self.assertEqual(shown, name)
                    self.assertLessEqual(card.name.fontMetrics().horizontalAdvance(shown), card.name.width())
                    w.hide()

    def test_pasted_path_without_quotes(self):
        """Windows 탐색기의 '경로로 복사'는 경로를 큰따옴표로 감싼다. 그대로 붙여 넣어도 파일을 찾는다."""
        for text, expected in (('"D:\\받은 파일\\SAMFW.zip"', "D:\\받은 파일\\SAMFW.zip"), ("  /a/b.zip ", "/a/b.zip"), ("", "")):
            dialog = gui_dialogs.PathDialog(self.window, "펌웨어", "", "file")
            dialog.edit.setText(text)
            self.assertEqual(dialog.path(), expected)
            dialog.close()

    def test_cards_do_not_flash_as_windows(self):
        """카드를 만드는 동안 부모 없는 글자가 보이지 않는다. 그러면 화면에 작은 창이 번쩍인다."""
        shown = []

        class Watch(QObject):
            def eventFilter(self, widget, event):
                if event.type() == QEvent.Show and isinstance(widget, QLabel) and widget.isWindow():
                    shown.append(widget.text())
                return False

        watch = Watch()
        QApplication.instance().installEventFilter(watch)
        self.addCleanup(QApplication.instance().removeEventFilter, watch)
        w, _, _ = self.builds_window(builds=[("oneui-9-6", 6), ("oneui-9-5", 5)])
        w.show_builds()
        self.assertEqual(shown, [])

    def test_update_menu_runs_apart_from_the_steps(self):
        """'단말 업데이트' 메뉴는 Worker(mode update)를 바로 띄운다. 도는 동안 'ROM 빌드'는 꺼지고, 마치면 설치 화면과 대화상자다."""
        w, _, _ = self.builds_window(builds=[("oneui-9-5", 5)])
        self.assertEqual(w.update_button.text(), "단말 업데이트")
        with mock.patch.object(gui, "Worker") as worker, \
                mock.patch.object(gui_dialogs.MessageDialog, "exec", return_value=0) as shown:
            w.update_button.click()
            self.assertEqual(worker.call_args.args[2], "update")
            self.assertEqual((w.step_title.text(), w.step_sub.text()), (gui.core.step_title("update"), gui.core.step_detail("update")))
            w.update_button.click()  # 다시 눌러도 한 번만 돌고 표시가 남는다
            self.assertEqual(worker.call_count, 1)
            self.assertTrue(w.update_button.isChecked() and w.update_button.isEnabled() and w.step_index.isHidden())
            self.assertFalse(w.menu_button.isChecked() or w.menu_button.isEnabled())
            w.server = None
            w.show()
            w.on_finished("done", gui.t("main.finished_update"))
        self.assertIs(w.work_stack.currentWidget(), w.work_view)
        self.assertFalse(w.update_button.isChecked() or w.menu_button.isChecked())
        self.assertTrue(w.update_button.isEnabled() and w.menu_button.isEnabled())
        self.assertIn(gui.t("main.finished_update"), w.log.toPlainText())
        self.assertLessEqual(shown.call_count, 2)

    def test_start_page_mode_choice(self):
        """시작 화면에서 '단말에 설치'(기본)나 'ROM만 빌드'를 고른다. ROM만 빌드면 'ROM 빌드' 메뉴를 연다."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saved = i18n.SETTINGS
        i18n.SETTINGS = Path(tmp.name) / "settings.json"
        self.addCleanup(setattr, i18n, "SETTINGS", saved)
        w, _ = self.state_window(None)
        page = w.start_page
        w.resize(w.minimumSize())  # 창을 가장 작게 줄여도 카드의 글이 눌려 겹치지 않는다
        w.show()
        QApplication.processEvents()
        for card_ in page.mode_cards.values():
            self.assertGreaterEqual(card_.height(), card_.heightForWidth(card_.width()))
            self.assertLessEqual(card_.label.geometry().bottom(), card_.meta.geometry().top())
        self.assertTrue(page.mode_cards["install"].radio.isChecked())
        self.assertEqual(page.mode_cards["build"].label.text(), "ROM만 빌드")
        self.assertEqual(page.mode_cards["install"].meta.text(), "처음이라면 이것을 골라요. 백업부터 설치까지 5단계예요")
        QTest.mouseClick(page.mode_cards["build"], Qt.LeftButton)
        self.assertEqual(page.mode(), "build")
        self.assertFalse(page.mode_cards["install"].radio.isChecked())
        page.folder.setText(str(Path(tmp.name) / "out"))
        with mock.patch.object(gui.folders, "set_tools_dir"):
            page.start_button.click()
        self.assertIs(w.stack.currentWidget(), w.main_page)
        self.assertIs(w.work_stack.currentWidget(), w.builds_page)
        self.assertTrue(w.menu_button.isChecked())

    def test_reset_button_clears_progress(self):
        """'초기화'는 쉬는 중에만 눌린다. 진행 기록을 지울지 묻고(기본 아니요) 예면 체크포인트를 지우고 시작 화면으로 간다."""
        w, state = self.state_window({"output_dir": "/tmp/out", "next": "unlock", "step_dump": "done"})
        self.assertEqual(w.reset_button.text(), "초기화")
        self.assertTrue(w.reset_button.isEnabled())
        asked = []

        def answer(choice):
            def fake_exec(dialog):
                asked.append((dialog.kind, dialog.title.text(), dialog.default_button() is dialog.buttons["no"]))
                dialog.choice = choice
                return 0
            return fake_exec
        w.worker = object()
        w.update_buttons()
        self.assertFalse(w.reset_button.isEnabled())
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")):
            w.on_reset()  # 진행 중에는 아무것도 하지 않는다
        self.assertEqual(asked, [])
        w.worker = None
        w.update_buttons()
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("no")):
            w.reset_button.click()
        self.assertEqual(asked, [("warning", "진행 기록을 지울까요?", True)])
        self.assertTrue(state.exists())
        self.assertIs(w.stack.currentWidget(), w.main_page)
        with mock.patch.object(gui_dialogs.MessageDialog, "exec", answer("yes")):
            w.reset_button.click()
        self.assertFalse(state.exists())
        self.assertIs(w.stack.currentWidget(), w.start_page)

    def test_stage_follows_the_state(self):
        """단말 그림은 쉬는 중, 진행, 할 일, 완료, 멈춤을 따라간다. 할 일은 안내문에 나온 물건을 움직이고, 작업이 나아가면 진행으로 돌아간다."""
        w, _ = self.state_window({"output_dir": "/tmp/out", "next": "dump", "step_setup": "done"})
        self.assertEqual((w.stage.kind, w.stage.big), ("idle", "2"))
        with mock.patch.object(gui, "Worker"), mock.patch.object(gui_dialogs.MessageDialog, "exec", return_value=0):
            w.start("next")
            self.assertEqual(w.stage.kind, "run")
            w.on_task_start("읽기", 60, "file")
            w.on_log("12V 어댑터를 뽑았다 다시 꽂아 주세요.", "notice")
            self.assertEqual((w.stage.kind, w.stage.action), ("act", "power"))
            self.assertEqual(w.pulse_timer.isActive(), gui_theme.motion_allowed())
            w.on_task("읽기", 0.4, 10, 20, "")
            self.assertEqual((w.stage.kind, w.stage.big, w.stage.level), ("run", "40%", 0.4))
            w.on_finished("step", "마쳤어요")
            self.assertEqual((w.stage.kind, w.stage.title.text()), ("done", "마쳤어요"))
            self.assertFalse(w.pulse_timer.isActive())
            w.start("next")
            w.on_finished("stopped", "멈췄어요")
        self.assertEqual(w.stage.kind, "fail")
        for kind in gui_stage.KINDS:  # 움직임을 켜도 끄도 그려진다
            for now in (None, 1.0):
                w.stage.show_state(kind, "제목", "글", level=0.5, big="50%")
                w.stage.advance(now)
                self.assertFalse(w.stage.grab().isNull())

    def test_log_opens_while_running(self):
        """쉬는 중에는 이 단계에서 하는 일, 진행 중과 멈춘 뒤에는 기록을 보인다. '기록 보기'로 언제든 바꾼다."""
        w, _ = self.state_window({"output_dir": "/tmp/out", "next": "dump", "step_setup": "done"})
        self.assertFalse(w.log_open)
        self.assertEqual("\n".join(label.text() for label in w.about.lines), gui.t("steps.dump.about"))
        w.log_button.click()
        self.assertIs(w.detail.currentWidget(), w.log)
        w.log_button.click()
        self.assertIsNot(w.detail.currentWidget(), w.log)
        with mock.patch.object(gui, "Worker"), mock.patch.object(gui_dialogs.MessageDialog, "exec", return_value=0):
            for status, opened in (("step", False), ("error", True)):
                w.start("next")
                self.assertTrue(w.log_open)
                self.assertFalse(w.task_card.isHidden())
                w.on_finished(status, "x")
                self.assertEqual(w.log_open, opened)
                self.assertTrue(w.task_card.isHidden())

    def test_notice_is_not_cut(self):
        """창을 가장 작게 줄여도 '지금 할 일'의 글이 다 보인다."""
        w = self.window
        w.stack.setCurrentWidget(w.main_page)
        w.continue_pending = False
        w.resize(w.minimumSize())
        w.show()
        w.task_card.show()
        w.show_log(True)
        w.on_log(gui.t("session_pick.fastboot.notice"), "notice")
        for _ in range(3):
            QApplication.processEvents()
        self.assertGreaterEqual(w.notice_text.height(), w.notice_text.heightForWidth(w.notice_text.width()))
        self.assertTrue(w.notice.rect().contains(w.notice_text.geometry()))

    def test_choose_two_line_options(self):
        """줄바꿈이 있는 선택지는 굵은 첫 줄과 흐린 둘째 줄(choiceMeta)로 보인다. 줄 어디를 눌러도 고른다."""
        d = gui_dialogs.ChooseDialog(self.window, "설치할 빌드", ["oneui-9-6\n버전 6", "한 줄"], 0)
        d.show()
        self.app.processEvents()
        two, one = d.rows
        self.assertEqual((two.label.text(), two.label.objectName()), ("oneui-9-6", "choiceTitle"))
        self.assertEqual((two.meta.text(), two.meta.objectName()), ("버전 6", "choiceMeta"))
        self.assertTrue(two.meta.isVisibleTo(d))
        self.assertEqual(two.radio.accessibleName(), "oneui-9-6, 버전 6")
        self.assertEqual((one.label.text(), one.label.objectName()), ("한 줄", ""))
        self.assertFalse(one.meta.isVisibleTo(d))
        QTest.mouseClick(one, Qt.LeftButton)
        self.assertEqual(d.group.checkedId(), 1)
        d.close()

    def test_long_choices_are_not_cut(self):
        d = gui_dialogs.ChooseDialog(self.window, "어떻게 설치할까요?", ["긴 설명 " * 30, "제목\n" + "긴 설명 " * 30], 0)
        d.show()
        for _ in range(3):
            self.app.processEvents()
        for row in d.rows:
            for label in filter(QLabel.text, (row.label, row.meta)):
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        d.close()

    def test_options_labels_line_up_with_dropdowns(self):
        """드롭다운은 같은 폭이고, 라벨은 드롭다운의 세로 가운데에 있다."""
        dialog = gui_dialogs.OptionsDialog(self.window, "ROM", FIELDS)
        dialog.show()
        self.app.processEvents()
        combos = list(dialog.combos.values())
        self.assertTrue(all(isinstance(c, gui_widgets.Combo) for c in combos))
        self.assertEqual(len({c.width() for c in combos}), 1)
        self.assertGreaterEqual(min(c.height() for c in combos), 40)
        for combo in combos:
            label = next(lb for lb in dialog.findChildren(QLabel) if lb.buddy() is combo)
            self.assertLessEqual(abs(label.geometry().center().y() - combo.geometry().center().y()), 1)
        dialog.close()

    def test_words_are_readable(self):
        """글자와 바탕의 대비는 4.5:1 이상이다. 파란 버튼의 흰 글자만 토스의 색을 따라 3:1 이상이다."""
        def light(color):
            parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            return sum(w * (c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4) for w, c in zip((.2126, .7152, .0722), parts))
        pairs = [(ink, ground, 4.5) for ink in ("ink", "muted") for ground in ("bench", "panel", "well", "sunken")]
        pairs += [("ink", "hover", 4.5), ("ink", "accent_soft", 4.5), ("ink", "amber_soft", 4.5), ("ink", "selection", 4.5), ("amber_ink", "amber_soft", 4.5),
                  *((ink, f"stage_{kind}", 4.5) for ink in ("ink", "muted") for kind in gui_stage.KINDS),
                  ("on_accent", "accent", 3), ("on_red", "red", 3), ("red_ink", "red_soft", 4.5), ("red_ink", "panel", 4.5), ("accent", "bench", 3)]
        pairs += [("accent_ink", ground, 4.5) for ground in ("bench", "well", "panel", "accent_soft")]
        for name, tk in gui_theme.THEMES.items():
            for ink, ground, least in pairs:
                a, b = sorted((light(tk[ink]), light(tk[ground])))
                self.assertGreaterEqual((b + .05) / (a + .05), least, f"{name}: {ground} 위의 {ink}")

    def test_font_comes_with_the_program(self):
        self.assertEqual(gui_theme.ui_font().families()[0], "Pretendard Variable")

    def test_app_icon_is_drawn(self):
        icon = gui_theme.app_icon()
        self.assertFalse(icon.isNull())
        image = gui_theme.app_pixmap(32).toImage()
        self.assertEqual(image.pixelColor(16, 2).name(), gui_theme.MARK_COLORS["body"].lower())  # 파랑 바탕
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)  # 둥근 모서리 밖은 투명


if __name__ == "__main__":
    unittest.main()
