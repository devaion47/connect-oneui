"""창 화면 (PySide6). NpayConnect.sh(macOS)와 NpayConnect.ps1(Windows)이 터미널 없이 `python -m app.gui`로 띄운다.

흐름(core.Flow)은 작업 스레드에서 돈다. 질문은 신호로 메인 스레드에 넘겨 대화상자로 묻고, 답이 올 때까지
작업 스레드가 기다린다. 화면 갱신도 모두 신호로 넘긴다.

화면: 시작 화면(언어, 할 일, 폴더) → 본 화면. 본 화면은 위쪽 탭(설치, 단말 업데이트, ROM 빌드), 왼쪽 단말 그림(gui_stage),
오른쪽 작업 영역(진행 화면, 빌드 목록)이다.

테마(색 토큰, 글꼴, 스타일시트)는 gui_theme, 작은 부품은 gui_widgets, 대화상자는 gui_dialogs에 있다.

창이 켜져 있는 동안 app.session의 세션 서버를 열어 터미널(app.cli)이 상태를 보고, 질문에 답하고,
시작·멈춤을 할 수 있게 한다. 터미널이 답하면 열려 있던 대화상자는 닫힌다.
문구는 app/locales의 main·dialog·guide 화면에 있다. 창에서 언어를 바꾸면 work/settings.json에 남긴다.
"""
import json
import math
import os
import re
import signal
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from . import archive, core, env, folders, runner, session, toolchain
from .gui_dialogs import (
    ChoiceRow, ChooseDialog, ChooseManyDialog, MessageDialog, OptionsDialog, PathDialog, TextDialog, check_answer,
    describe_question, yes_no_buttons,
)
from .gui_stage import DeviceStage, action_of
from .gui_theme import SIZE_SMALL, THEMES, TOKENS, app_icon, app_pixmap, apply_theme, motion_allowed, ui_font
from .gui_widgets import (
    CURRENT_ROLE, STATE_ROLE, STEP_ROLE, AboutPanel, HintLabel, LogView, NameLabel, NoticePanel, StepStrip, TabButton, card,
    insert_linked, make_button, named_label, open_folder, progress_bar, state_label, wrap_label,
)
from .i18n import LANGUAGES, language, set_language, t
from .ui import UI, Abort, Cancelled

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
LOG_FILE = core.ROOT / "work" / "gui.log"
LOGS_DIR = core.ROOT / "work" / "logs"  # 창 기록. 시리얼 같은 단말 정보가 들어갈 수 있어 저장소 밖(gitignore)에 둔다.


def step_words(step):
    """문구의 {number}, {title} 자리표시자에 넣을 단계 번호(1부터)와 제목."""
    return {"number": core.STEP_NAMES.index(step) + 1, "title": core.step_title(step)}


# ------------------------------------------------------------------ 작업 스레드

class Bridge(QObject):
    """작업 스레드 → 메인 스레드 신호."""
    log = Signal(str, str)
    steps = Signal(object, object)
    overall = Signal(float, int, float, float, float)
    task_start = Signal(str, float, str)
    task = Signal(str, object, float, object, str)
    task_done = Signal(str, float, bool)
    busy = Signal(bool)
    copy = Signal(str)
    request = Signal(object)


class RemoteBridge(QObject):
    """세션 서버 스레드 → 메인 스레드. call은 {"op", "args", "event", "reply"}를 넘긴다."""
    call = Signal(object)


class GuiUI(UI):
    is_tty = False

    def __init__(self, bridge, cancel_event):
        self.bridge = bridge
        self.cancel_event = cancel_event

    def say(self, text): self.bridge.log.emit(text, "say")
    def warn(self, text): self.bridge.log.emit(text, "warn")
    def notice(self, text): self.bridge.log.emit(text, "notice")
    def heading(self, text): self.bridge.log.emit(text, "heading")
    def output(self, text): self.bridge.log.emit(text, "output")

    def _ask(self, kind, **payload):
        req = {"kind": kind, "event": threading.Event(), "result": None, **payload}
        self.bridge.request.emit(req)
        req["event"].wait()
        if req.get("cancelled"):
            raise Cancelled()
        return req["result"]

    def ask(self, question, default=True, danger=False, labels=None):
        return self._ask("ask", question=question, default=default, danger=danger, labels=labels)
    def choose(self, question, options, default=None):
        return self._ask("choose", question=question, options=options, default=default)
    def choose_many(self, question, choices, default):
        return self._ask("choose_many", question=question, choices=list(choices), default=list(default))
    def ask_value(self, question, default=""): return self._ask("value", question=question, default=default)
    def ask_path(self, question, default="", kind="dir"):
        return self._ask("path", question=question, default=default, path_kind=kind)
    def options(self, title, fields): return self._ask("options", title=title, fields=list(fields))

    def password(self, prompt):
        try:
            return self._ask("password", question=prompt)
        except Cancelled:
            return None

    def steps(self, states, current): self.bridge.steps.emit(states, current)
    def overall(self, fraction, step_index, elapsed, step_eta, total_eta):
        self.bridge.overall.emit(fraction, step_index, elapsed, step_eta, total_eta)
    def task_start(self, label, expect, kind): self.bridge.task_start.emit(label, float(expect), kind)
    def task(self, label, fraction, elapsed, eta, detail): self.bridge.task.emit(label, fraction, elapsed, eta, detail)
    def task_done(self, label, elapsed, ok): self.bridge.task_done.emit(label, elapsed, ok)
    def busy(self, cancellable): self.bridge.busy.emit(cancellable)
    def cancel_requested(self): return self.cancel_event.is_set()
    def copy(self, text): self.bridge.copy.emit(text)


class Worker(QThread):
    """mode: next(창의 '다음', 체크포인트의 다음 단계 하나만), resume·restart·from(끝까지), setup(의존성 점검),
    build('ROM 빌드' 메뉴의 새 빌드, 상태 built로 끝난다), update('단말 업데이트' 메뉴).
    next는 그 단계 하나를 마치면 상태 step으로, 마지막 단계까지 마치면 done으로 끝난다."""
    finished_with = Signal(str, str)  # 상태(step, done, stopped, error), 메시지

    def __init__(self, bridge, cancel_event, mode, start=None):
        super().__init__()
        self.bridge, self.cancel_event, self.mode, self.start_step = bridge, cancel_event, mode, start

    def run(self):
        ui = GuiUI(self.bridge, self.cancel_event)
        flow = core.Flow(ui, core.STATE_PATH)
        job = f".{self.mode}" if self.mode in core.JOBS else ""
        try:
            env.refresh()
            if self.mode == "setup":
                flow.setup()
                self.finished_with.emit("done", t("main.finished_setup"))
                return
            if self.mode == core.BUILD:
                flow.run_build()
                self.finished_with.emit("built", t("main.finished_build"))
                return
            if self.mode == core.UPDATE:
                flow.run_update()
                self.finished_with.emit("done", t("main.finished_update"))
                return
            start = flow.plan_start(self.mode, self.start_step)
            if start is None:
                self.finished_with.emit("done", t("main.finished_already"))
                return
            single = self.mode == "next"
            flow.run_flow(start, single=single)
            if single and flow.next_step() != "finished":
                self.finished_with.emit("step", t("main.finished_step", **step_words(start)))
                return
            self.finished_with.emit("done", t("main.finished_all"))
        except Cancelled:
            self.finished_with.emit("stopped", t(f"main.finished_stopped{job}"))
        except Abort as exc:
            self.finished_with.emit("stopped", t(f"main.finished_aborted{job}", reason=exc))
        except Exception as exc:  # 예상하지 못한 오류도 창에 보여 주고 체크포인트는 남긴다.
            log_failure("worker")
            self.finished_with.emit("error", f"{type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ 창

STAGE_WIDTH = 272  # 왼쪽 단말 그림의 폭


def cta_button(text, kind=""):
    """화면 맨 아래의 큰 버튼."""
    button = make_button(text, kind)
    button.setProperty("cta", "true")
    button.setMinimumHeight(56)
    return button


def plain_scroll():
    """테두리와 바탕이 없는 세로 스크롤 영역. (영역, 안쪽 위젯)을 돌려준다."""
    scroll = QScrollArea()
    scroll.setObjectName("plain")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setFocusPolicy(Qt.NoFocus)
    inner = QWidget()
    inner.setObjectName("plainInner")
    scroll.setWidget(inner)
    return scroll, inner


class StartPage(QWidget):
    """처음 여는 화면. 언어, 산출물·백업 폴더, 도구 폴더, 할 일(단말에 설치 / 단말 업데이트 / ROM만 빌드)을 고르고 '시작'을 누르면
    본 화면으로 간다. ROM만 빌드를 고르면 'ROM 빌드' 메뉴를 연다."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        whole = QHBoxLayout(self)
        whole.setContentsMargins(24, 24, 32, 24)
        whole.setSpacing(32)
        self.stage = DeviceStage()
        self.stage.setFixedWidth(STAGE_WIDTH)
        whole.addWidget(self.stage)
        side = QVBoxLayout()
        side.setSpacing(16)
        whole.addLayout(side, 1)
        self.scroll, inner = plain_scroll()  # 창이 낮으면 칸을 누르지 않고 넘겨 보게 한다
        side.addWidget(self.scroll, 1)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)
        self._add_language_switch(lay)
        self.title = wrap_label("", "startTitle")
        lay.addWidget(self.title)
        self.lead = wrap_label("", "startLead")
        lay.addWidget(self.lead)
        lay.addSpacing(16)
        self._add_mode_choice(lay)
        lay.addSpacing(16)
        self.folder_label, self.folder, self.browse = self._add_folder_field(
            lay, core.State(core.STATE_PATH).get("output_dir") or folders.default_output_dir(), "start.folder")
        # 도구와 만드는 중인 큰 이미지를 둘 폴더. 기본은 OS 임시 폴더다.
        # NPAY_TEMP로 정했으면 그 값을 보여 주기만 한다.
        lay.addSpacing(12)
        self.tools_label, self.tools, self.tools_browse = self._add_folder_field(lay, str(toolchain.TEMP), "start.tools")
        self.tools.setEnabled(not os.environ.get("NPAY_TEMP"))
        self.tools_browse.setEnabled(self.tools.isEnabled())
        self.tools_help = wrap_label("", "help")
        lay.addWidget(self.tools_help)
        lay.addStretch(1)
        self.error = wrap_label("", "danger")
        self.error.hide()
        side.addWidget(self.error)
        self.start_button = cta_button("", "primary")
        self.start_button.setDefault(True)
        self.start_button.clicked.connect(self.accept)
        self.folder.returnPressed.connect(self.accept)
        side.addWidget(self.start_button)
        self.retranslate()

    def _add_mode_choice(self, lay):
        """할 일 고르기: '단말에 설치', '단말 업데이트', 'ROM만 빌드' 줄. 기본은 단말에 설치다."""
        self.mode_label = named_label("fieldLabel")
        lay.addWidget(self.mode_label)
        self.mode_group = QButtonGroup(self)
        self.mode_cards = {}
        for mode in ("install", core.UPDATE, core.BUILD):
            card_ = ChoiceRow("", "mode")
            self.mode_group.addButton(card_.radio)
            self.mode_cards[mode] = card_
            lay.addWidget(card_)
        self.mode_cards["install"].radio.setChecked(True)

    def mode(self):
        return next(mode for mode, card_ in self.mode_cards.items() if card_.radio.isChecked())

    def _add_language_switch(self, lay):
        """언어 고르기: 오른쪽 위의 세그먼트 버튼. 누르면 바로 그 언어로 바꾼다."""
        self.language_switch = card("segmented")
        seg = QHBoxLayout(self.language_switch)
        seg.setContentsMargins(3, 3, 3, 3)
        seg.setSpacing(2)
        self.language_group = QButtonGroup(self)
        self.language_buttons = {}
        for code in LANGUAGES:
            button = make_button(t(f"common.language.{code}"), "segment")
            button.setCheckable(True)
            self.language_group.addButton(button)
            self.language_buttons[code] = button
            button.clicked.connect(lambda _=False, c=code: self.window.set_language(c))
            seg.addWidget(button)
        lay.addWidget(self.language_switch, 0, Qt.AlignRight)

    def _add_folder_field(self, lay, text, title_key):
        """라벨, 폴더 칸, '폴더 고르기' 버튼. 버튼으로 고른 폴더를 칸에 쓴다. (라벨, 칸, 버튼)을 돌려준다."""
        label = named_label("fieldLabel")
        lay.addWidget(label)
        row = QHBoxLayout()
        row.setSpacing(8)
        edit = QLineEdit(text)
        edit.setMinimumHeight(46)
        row.addWidget(edit, 1)
        browse = make_button("")
        browse.clicked.connect(lambda _=False: self._pick_folder(edit, title_key))
        row.addWidget(browse)
        lay.addLayout(row)
        return label, edit, browse

    def showEvent(self, event):
        # 첫 포커스를 '시작'에 둔다. 언어 칸에 두면 포커스 테두리 때문에 고른 언어가 헷갈린다.
        super().showEvent(event)
        self.start_button.setFocus()

    def retranslate(self):
        self.stage.show_state("idle", t("stage.start"), t("stage.start_text"), glyph="home")
        self.title.setText(t("start.title"))
        self.lead.setText(t("start.lead"))
        self.mode_label.setText(t("start.mode"))
        for mode, card_ in self.mode_cards.items():
            card_.set_text(t(f"start.mode_{mode}"))
        self.language_switch.setAccessibleName(t("start.language"))
        for code, button in self.language_buttons.items():
            button.setChecked(code == language())
        self.folder_label.setText(t("start.folder"))
        self.folder.setAccessibleName(t("start.folder"))
        self.browse.setText(t("dialog.path_folder"))
        self.tools_label.setText(t("start.tools"))
        self.tools.setAccessibleName(t("start.tools"))
        self.tools_browse.setText(t("dialog.path_folder"))
        self.tools_help.setText(t("start.tools_env") if os.environ.get("NPAY_TEMP") else t("start.tools_help"))
        self.start_button.setText(t("start.start_button"))

    def _pick_folder(self, edit, title_key):
        chosen = QFileDialog.getExistingDirectory(self, t(title_key), edit.text())
        if chosen:
            edit.setText(chosen)

    def accept(self):
        try:
            picked = folders.check_output_dir(self.folder.text())
            tools = None if os.environ.get("NPAY_TEMP") else folders.check_tools_dir(self.tools.text())
        except core.Abort as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self.error.hide()
        # 지금 쓰는 폴더 그대로면 건드리지 않는다(기억만 해 둔 위치를 '고른 폴더'로 바꾸지 않게).
        current = toolchain
        if not os.environ.get("NPAY_TEMP"):
            target = (tools or current.default_temp_root()).resolve()
            if target != current.TEMP.resolve() or (tools is None and current.CHOSEN):
                folders.set_tools_dir(tools)
        set_language(language(), persist=True)
        core.State(core.STATE_PATH).set("output_dir", str(picked))  # 체크포인트 파일이 생겨 다음부터는 바로 본 화면이다
        self.window.show_main()
        self.window.refresh_idle()
        self.window.show_builds() if self.mode() == core.BUILD else self.window.show_install()
        if self.mode() == core.UPDATE:
            self.window.start(core.UPDATE)


class MainWindow(QMainWindow):
    def __init__(self, serve=False):
        super().__init__()
        app = QApplication.instance()
        if app is not None and not app.property("npay_theme"):
            apply_theme(app)
        self.setWindowIcon(app_icon())
        self.resize(1180, 820)
        self.setMinimumSize(920, 640)
        self.bridge = Bridge()
        self.remote = RemoteBridge()
        self.cancel_event = threading.Event()
        self.worker = None
        self.cancellable = True
        self.current_task = None
        self.current_kind = ""
        self.events = session.EventLog()
        self.window_log = WindowLog()
        self.pending = None  # 열려 있는 질문 {id, req, dialog, remote}
        self.question_seq = 0
        self.server = None
        self._snapshot_lock = threading.Lock()
        self.snapshot = {"steps": {}, "current": None, "overall": None, "task": None, "notice": ""}
        self.guide_shown = False
        self.flow_finished = False
        self.progress_value = 0.0  # 막대 값(0~1). 한 단계 안에서는 줄어들지 않는다.
        self.task_fraction = None
        self.download_info = ""  # 다운로드 중이면 막대 오른쪽에 쓸 "속도 · 남은 시간"
        self.continue_pending = True  # 창이 처음 뜰 때 한 번 '계속하시겠습니까?'를 묻는다
        self.continue_dialog = None
        self.building = ""  # 탭의 일이 도는 중이면 그 이름(core.JOBS, Worker의 mode와 같다)
        self.idle_target = None  # 쉬는 중에 '다음'이 할 단계
        self.run_clock = None  # 이번 실행(단계 하나나 빌드)을 시작한 시각
        self.task_clock = None  # (지금 작업을 시작한 시각, 예상 초)
        self.task_value = 0.0  # 작업 카드 막대 값(0~1). 한 작업 안에서는 줄어들지 않는다.
        self.detail_info = ""  # 진행률을 아는 작업의 "크기 · 속도 · 남은 시간"
        self.last_done = None  # 쉬는 중 단말 그림 아래에 보일 (방금 마친 단계 문구, 걸린 시간)
        self.last_status = ""  # 이번에 마지막으로 끝난 일의 상태(Worker.finished_with)
        self.acting = False  # 사람이 할 일을 기다리는 중
        self.notice_action = ""  # 그 할 일의 안내문
        self.log_open = False  # 하는 일 대신 기록을 보이는 중
        self.last_step = None
        self._build()
        self._connect()
        self.retranslate()
        self.refresh_idle()
        self.action_button.setFocus()
        if serve:
            self.start_server()

    # 세션 서버
    def start_server(self):
        """터미널(app.cli)이 붙을 세션을 연다. 다른 창이 이미 열려 있으면 SessionBusy."""
        self.server = session.Server(self.handle_remote).start()

    def handle_remote(self, op, args):
        """세션 서버 스레드에서 불린다. 읽기는 스냅숏으로, 바꾸는 일은 메인 스레드로 넘겨 답을 기다린다."""
        if op == "status":
            with self._snapshot_lock:
                snap = json.loads(json.dumps(self.snapshot))
            pending = self.pending
            snap.update({"ok": True, "running": self.worker is not None, "cancellable": self.cancellable,
                         "question": pending["question"] if pending else None,
                         "next_seq": self.events.next_seq, "language": language()})
            return snap
        if op == "events":
            events, nxt = self.events.since(int(args.get("since", 0)))
            return {"ok": True, "events": events, "next": nxt}
        if op not in ("answer", "start", "stop"):
            return {"ok": False, "error": f"unknown op: {op}"}
        call = {"op": op, "args": args, "event": threading.Event(), "reply": None}
        self.remote.call.emit(call)
        if not call["event"].wait(30):
            return {"ok": False, "error": "timeout"}
        return call["reply"]

    def on_remote(self, call):
        op, args = call["op"], call["args"]
        try:
            if op == "answer":
                call["reply"] = self.remote_answer(args.get("id"), args.get("value"), bool(args.get("cancel")))
            elif op == "start":
                mode, step = args.get("mode", "resume"), args.get("step")
                if self.worker:
                    call["reply"] = {"ok": False, "error": "already running"}
                elif mode not in ("resume", "restart", "from", "setup", *core.JOBS) or (
                        mode == "from" and step not in core.STEP_NAMES):
                    call["reply"] = {"ok": False, "error": f"bad mode/step: {mode} {step}"}
                else:
                    self.on_log(t("main.remote_start", mode=mode + (f" {step}" if step else "")), "warn")
                    self.start(mode, step if mode == "from" else None)
                    call["reply"] = {"ok": True}
            elif op == "stop":
                if not self.worker:
                    call["reply"] = {"ok": False, "error": "not running"}
                elif not self.cancellable:
                    call["reply"] = {"ok": False, "error": t("main.stop_button.writing")}
                else:
                    self.on_log(t("main.remote_stop"), "warn")
                    if self.pending:  # 질문을 기다리는 중이면 그 질문을 멈춤으로 닫는다.
                        self.remote_answer(self.pending["id"], None, True)
                    self.on_stop()
                    call["reply"] = {"ok": True}
        except Exception as exc:
            call["reply"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            call["event"].set()

    def remote_answer(self, qid, value, cancel):
        pending = self.pending
        if not pending or pending["id"] != qid:
            return {"ok": False, "error": "no such question"}
        req = pending["req"]
        if cancel:
            req["cancelled"] = True
            self.on_log(t("main.remote_cancel"), "warn")
        else:
            try:
                req["result"] = check_answer(req, value)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            shown = "***" if req["kind"] == "password" else value
            self.on_log(t("main.remote_answer", answer=shown), "say")
        pending["remote"] = True
        dialog = pending.get("dialog")
        if dialog is not None:
            dialog.done(0)
        return {"ok": True}

    def _update_snapshot(self, **changes):
        with self._snapshot_lock:
            self.snapshot.update(changes)

    # 화면 구성
    def _build(self):
        # 위에는 이름과 탭(설치, 단말 업데이트, ROM 빌드), 그 아래 얇은 구분선. 가운데는 왼쪽에 상태를 보이는 단말 그림,
        # 오른쪽에 작업 영역이다. 작업 영역은 진행 화면(설치 단계와 빌드 중)과 빌드 목록 두 장이다.
        central = QWidget()
        page = QVBoxLayout(central)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(0)
        page.addLayout(self._build_top())
        line = card("rule")
        line.setFixedHeight(1)
        page.addWidget(line)
        root = QHBoxLayout()
        root.setContentsMargins(24, 20, 32, 24)
        root.setSpacing(32)
        page.addLayout(root, 1)
        self.stage = DeviceStage()
        self.stage.setFixedWidth(STAGE_WIDTH)
        root.addWidget(self.stage)
        self.work_stack = QStackedWidget()
        self.work_view = self._build_work_view()
        self.builds_page = self._build_builds_page()
        self.work_stack.addWidget(self.work_view)
        self.work_stack.addWidget(self.builds_page)
        root.addWidget(self.work_stack, 1)

        # 체크포인트가 없으면 시작 화면(언어, 산출물 폴더, 할 일)을 먼저 보여 준다.
        self.start_page = StartPage(self)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.start_page)
        self.stack.addWidget(central)
        self.stack.setCurrentWidget(central if core.STATE_PATH.exists() else self.start_page)
        self.main_page = central
        self.setCentralWidget(self.stack)

        # 움직임은 진행 중이거나 할 일이 있을 때의 단말 그림과 지금 단계의 고리뿐이다.
        self.pulse_timer = QTimer(self)
        self.pulse_timer.setInterval(50)
        self.pulse_timer.timeout.connect(self._pulse)
        # 실행 중에는 1초마다 남은 시간과 막대를 다시 계산한다.
        self.tick_timer = QTimer(self)
        self.tick_timer.setInterval(1000)
        self.tick_timer.timeout.connect(self._tick)
        self.step_clock = None  # (이 단계를 시작한 시각, 이 단계 예상 초)

    def _build_top(self):
        """위쪽 줄: 앱 표시와 이름, 탭 셋('설치', '단말 업데이트', 'ROM 빌드'), 오른쪽 끝에 '초기화'."""
        top = QHBoxLayout()
        top.setContentsMargins(24, 0, 24, 0)
        top.setSpacing(4)
        mark = QLabel()
        mark.setPixmap(app_pixmap(28, self.devicePixelRatioF() or 1.0))
        mark.setFixedSize(28, 28)
        top.addWidget(mark)
        top.addSpacing(6)
        self.brand_label = named_label("brand")
        top.addWidget(self.brand_label)
        top.addSpacing(24)
        self.install_button, self.update_button, self.menu_button = TabButton(), TabButton(), TabButton()
        self.install_button.setChecked(True)
        self.install_button.clicked.connect(lambda _=False: self.show_install())
        self.update_button.clicked.connect(lambda _=False: self.on_update())
        self.menu_button.clicked.connect(lambda _=False: self.show_builds())
        for tab in (self.install_button, self.update_button, self.menu_button):
            top.addWidget(tab)
        top.addStretch(1)
        self.reset_button = make_button("", "link")
        top.addWidget(self.reset_button)
        return top

    def _build_work_view(self):
        """진행 화면: 단계 표시, 큰 제목과 설명, '지금 할 일', 작업 카드, 하는 일이나 기록, 아래 버튼 줄. 설치 단계와 ROM 빌드가 같이 쓴다."""
        view = QWidget()
        lay = QVBoxLayout(view)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.step_list = StepStrip(core.STEP_NAMES)
        lay.addWidget(self.step_list)
        lay.addSpacing(12)
        caption = QHBoxLayout()
        caption.setSpacing(8)
        self.step_index = named_label("stepIndex")
        self.overall_label = named_label("overallInfo")
        self.overall_pct = named_label("overallInfo")
        caption.addWidget(self.step_index)
        caption.addStretch(1)
        self.overall_bar = progress_bar("overall", 6)
        self.overall_bar.setFixedWidth(120)
        caption.addWidget(self.overall_label)
        caption.addWidget(self.overall_bar)
        caption.addWidget(self.overall_pct)
        lay.addLayout(caption)
        lay.addSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.step_title = wrap_label("", "stepTitle")
        head.addWidget(self.step_title, 1)
        self.eta_label = named_label("eta")
        head.addWidget(self.eta_label, 0, Qt.AlignRight | Qt.AlignVCenter)
        lay.addLayout(head)
        lay.addSpacing(4)
        self.step_sub = wrap_label("", "stepSub")
        lay.addWidget(self.step_sub)
        lay.addSpacing(18)

        middle = QVBoxLayout()  # 숨긴 것은 간격도 차지하지 않는다
        middle.setSpacing(16)
        self.notice = NoticePanel()
        self.notice_text = self.notice.text
        self.notice.hide()
        middle.addWidget(self.notice)
        middle.addWidget(self._build_task_card())
        lay.addLayout(middle)
        lay.addSpacing(12)
        lay.addLayout(self._build_detail(), 1)
        lay.addSpacing(16)
        lay.addLayout(self._build_buttons())
        return view

    def _build_detail(self):
        """작업 카드 아래: 이 단계에서 하는 일(쉬는 중)이나 기록(진행 중, 멈춘 뒤). 오른쪽 '기록 보기'로 언제든 바꾼다."""
        lay = QVBoxLayout()
        lay.setSpacing(8)
        row = QHBoxLayout()
        self.log_label = named_label("sectionLabel")
        row.addWidget(self.log_label)
        row.addStretch(1)
        self.log_button = make_button("", "link")
        self.log_button.clicked.connect(lambda _=False: self.show_log(not self.log_open))
        row.addWidget(self.log_button)
        lay.addLayout(row)
        self.log = LogView()
        self.log.setObjectName("log")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(20000)
        self.log.setFont(ui_font(SIZE_SMALL + 1))
        about, inner = plain_scroll()
        self.about = AboutPanel()
        QVBoxLayout(inner).addWidget(self.about)
        inner.layout().setContentsMargins(0, 0, 0, 0)
        self.detail = QStackedWidget()
        self.detail.addWidget(about)
        self.detail.addWidget(self.log)
        self.detail.setMinimumHeight(64)  # 할 일이 길면 기록이 자리를 내준다
        lay.addWidget(self.detail, 1)
        return lay

    def show_log(self, on):
        self.log_open = on
        self._update_detail()

    def _update_detail(self):
        step = self.building or (None if self.flow_finished and not self.worker else
                                 core.STEP_NAMES[self.last_step] if self.last_step is not None else self.idle_target)
        self.about.set_lines(t(f"steps.{step}.about") if step else t("main.finished_about"))
        self.detail.setCurrentIndex(1 if self.log_open else 0)
        self.log_label.setText(t("main.section_log") if self.log_open else t("main.section_about") if step else t("main.section_after"))
        self.log_button.setText(t("main.log_hide") if self.log_open else t("main.log_show"))

    def _build_task_card(self):
        """작업 카드(실행 중에만): 왼쪽에 지금 작업(없으면 단계) 이름, 오른쪽에 다운로드면 속도·남은 시간, 진행률을 아는 작업이면
        크기·속도·남은 시간, 아니면 경과 시간. 아래 막대는 작업 진행률(모르면 경과 / 예상, 최대 90%)이다."""
        self.task_card = QWidget()
        self.task_card.hide()
        lay = QVBoxLayout(self.task_card)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.task_label = named_label("taskLabel")
        self.task_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row.addWidget(self.task_label, 1)
        self.task_info = named_label("taskInfo")
        row.addWidget(self.task_info)
        lay.addLayout(row)
        self.task_bar = progress_bar("", 10)
        lay.addWidget(self.task_bar)
        return self.task_card

    def _build_buttons(self):
        """아래 버튼 둘(TDS의 BottomCTA): 왼쪽 회색 '이전', 나머지 폭을 다 쓰는 파란 '다음'. '다음'은 쉬는 중에 체크포인트의 다음 단계
        하나를 하고 멈춘다. 진행 중에는 같은 버튼이 '멈춤'(연빨강)이 된다. 기기에 쓰는 중이라 못 누르면 위에 이유를 적는다.
        위쪽의 '초기화'와 '이전'은 쉬는 중에만 눌린다. 이전은 체크포인트의 다음 단계를 하나 앞으로 옮기고(기기에는 쓰지 않는다),
        초기화는 진행 기록을 지울지 묻고 시작 화면으로 간다."""
        lay = QVBoxLayout()
        lay.setSpacing(8)
        self.stop_hint = HintLabel(Qt.AlignHCenter)
        lay.addWidget(self.stop_hint)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.back_button = cta_button("")
        self.back_button.setMinimumWidth(112)
        buttons.addWidget(self.back_button)
        self.action_button = cta_button("", "primary")
        self.next_text = ""  # 쉬는 중에 버튼에 쓸 '다음: N. 제목'
        buttons.addWidget(self.action_button, 1)
        lay.addLayout(buttons)
        return lay

    def _build_builds_page(self):
        """'ROM 빌드' 메뉴: 만든 빌드 카드 목록(이름, 태그, 판·옵션·시각, '폴더'), 빌드 폴더 경로, 아래 '새로 빌드'."""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(0)
        self.builds_title = named_label("stepTitle")
        lay.addWidget(self.builds_title)
        lay.addSpacing(4)
        self.builds_sub = wrap_label("", "stepSub")
        lay.addWidget(self.builds_sub)
        lay.addSpacing(20)
        scroll, inner = plain_scroll()
        self.builds_list = QVBoxLayout(inner)
        self.builds_list.setContentsMargins(0, 0, 0, 0)
        self.builds_list.setSpacing(8)
        lay.addWidget(scroll, 1)
        lay.addSpacing(16)
        self.new_build_button = cta_button("", "primary")
        self.new_build_button.clicked.connect(lambda _=False: self.start("build"))
        lay.addWidget(self.new_build_button)
        self.build_cards = []
        return page

    def retranslate(self):
        """지금 언어로 고정 문구를 다시 쓴다. 기록에 이미 쓴 줄은 그대로 둔다."""
        self.setWindowTitle(t("main.window_title"))
        self.brand_label.setText(t("main.brand"))
        self.overall_label.setText(t("main.section_progress"))
        self.overall_bar.setAccessibleName(t("main.section_progress"))
        self.install_button.setText(t("main.install_tab"))
        self.update_button.setText(core.step_title(core.UPDATE))
        self.menu_button.setText(t("main.builds_menu"))
        self.notice.setAccessibleName(t("main.section_notice"))
        self.notice.title.setText(t("main.section_notice"))
        self.task_bar.setAccessibleName(t("main.section_task"))
        self.log.setAccessibleName(t("main.section_log"))
        self.reset_button.setText(t("main.reset_button"))
        self.builds_title.setText(t("main.builds_menu"))
        self.builds_sub.setText(t("main.builds_sub"))
        self.new_build_button.setText(t("main.builds_new"))
        if self.building:
            self._show_build_head()
        self.start_page.retranslate()
        self._update_detail()
        self.update_buttons()

    def _connect(self):
        b = self.bridge
        b.log.connect(self.on_log)
        b.steps.connect(self.on_steps)
        b.overall.connect(self.on_overall)
        b.task_start.connect(self.on_task_start)
        b.task.connect(self.on_task)
        b.task_done.connect(self.on_task_done)
        b.busy.connect(self.on_busy)
        b.copy.connect(self.on_copy)
        b.request.connect(self.on_request)
        self.remote.call.connect(self.on_remote)
        self.action_button.clicked.connect(self.on_action)
        self.back_button.clicked.connect(self.on_back)
        self.reset_button.clicked.connect(self.on_reset)
        try:  # OS의 다크·라이트 전환을 따른다.
            QGuiApplication.styleHints().colorSchemeChanged.connect(self.on_scheme_changed)
        except AttributeError:
            pass

    def set_language(self, code):
        if code == language():
            return
        set_language(code, persist=True)
        guide_only = self.guide_shown and self.log.document().blockCount() <= len(t("guide.usage").splitlines()) + 2
        self.retranslate()
        self.refresh_idle() if not self.worker else self.step_list.viewport().update()
        if self.last_overall and not self.building:
            self.on_overall(*self.last_overall)
        if guide_only:
            self.log.clear()
            self.on_log(t("guide.usage"), "say")

    def on_scheme_changed(self, *_):
        if os.environ.get("NPAY_THEME", "").lower() in THEMES:
            return
        apply_theme(QApplication.instance())
        self.step_list.viewport().update()
        for part in (self.notice, self.about, self.stage, self.start_page.stage, self.install_button, self.update_button, self.menu_button):
            part.update()

    # 대기 화면
    last_overall = None

    def _idle_flow(self):
        """쉬는 중에 체크포인트를 읽는 흐름. 단계를 실행하지 않는다."""
        return core.Flow(GuiUI(self.bridge, self.cancel_event), core.STATE_PATH)

    def refresh_idle(self):
        flow = self._idle_flow()
        target = flow.plan_start("next")  # '다음'이 할 단계. 체크포인트가 없으면 1단계, 다 끝났으면 None
        self.flow_finished = target is None
        self.idle_target = target
        states = {s: {"done": "done", "skipped": "skipped"}.get(flow.step_status(s), "pending") for s in core.STEP_NAMES}
        self.on_steps(states, target, idle=True)
        if self.flow_finished:
            self.last_overall = None
            self.progress_value = 1.0
            self._show_steps(True)
            self.step_index.hide()
            self.step_title.setText(t("main.finished_all"))
            self.step_sub.setText(t("main.finished_sub"))
            self.eta_label.setText(t("main.finished_at", when=flow.state.get("finished_at")))
            self._update_progress()
            self.next_text = t("main.restart_button")  # 다 마치면 '처음으로'가 된다
        else:
            self._show_steps(True)
            flow.report_overall(target)
            self.next_text = t("main.next_button", **step_words(target))
        self.task_card.hide()
        self._update_detail()
        if not self.log.toPlainText().strip():
            self.on_log(t("guide.usage"), "say")
            self.guide_shown = True
        self.refresh_builds(flow)
        self.update_buttons()

    def _show_steps(self, on):
        """단계 표시와 전체 진행률. 단계가 아닌 일(업데이트, 빌드)이 도는 동안은 숨긴다."""
        for part in (self.step_list, self.step_index, self.overall_label, self.overall_bar, self.overall_pct):
            part.setVisible(on)

    def _update_stage(self):
        """왼쪽 단말 그림을 지금 상태로 바꾼다: 진행, 할 일, 완료, 멈춤, 쉬는 중, 빌드 목록."""
        show = self.stage.show_state
        if self.worker and self.acting:
            show("act", t("stage.act"), t("stage.act_text"), action=action_of(self.notice_action))
        elif self.worker:
            clock = self.task_clock if self.current_task else self._run_clock()
            seconds = int(time.monotonic() - clock[0]) if clock else 0
            known = self.task_fraction is not None
            big = f"{self.task_fraction * 100:.0f}%" if known else f"{seconds // 60:02d}:{seconds % 60:02d}"
            alone = self.building == core.BUILD or (not self.building and self.last_step == 0)  # 단말을 쓰지 않는 일
            text = "stage.write_text" if not self.cancellable else "stage.alone_text" if alone else "stage.run_text"
            show("run", t("stage.run"), t(text), level=self.task_value,
                 big=big, small="" if known else t("stage.elapsed"))
        elif self.work_stack.currentWidget() is self.builds_page:
            show("idle", t("stage.builds", count=self.menu_button.count), glyph="layers")
        elif self.last_status in ("stopped", "error"):
            show("fail", t(f"main.finished_title.{self.last_status}"), t("stage.fail_text"), glyph="alert")
        elif self.flow_finished:
            show("done", t("main.finished_title"), t("stage.done_text"), glyph="home")
        elif self.last_done:
            show("done", *self.last_done, glyph="check")
        elif self.idle_target:
            words = step_words(self.idle_target)
            show("idle", t("stage.idle"), t("main.task_ready"), big=str(words["number"]), small=words["title"])

    def _motion(self, on):
        """단말 그림과 지금 단계의 고리를 움직인다. 움직임을 끄면 멈춘 그림이다."""
        if on and motion_allowed():
            self.pulse_timer.start()
        else:
            self.pulse_timer.stop()
            self.step_list.itemDelegate().level = 1.0
            self.stage.advance(None)

    def update_buttons(self):
        """쉬는 중이면 '다음', 진행 중이면 '멈춤'으로 버튼 하나의 글자, 색, 활성 여부를 바꾼다.
        설치 단계가 도는 동안은 'ROM 빌드' 메뉴를, 빌드가 도는 동안은 설치 버튼(초기화, 이전)을 끈다."""
        button = self.action_button
        running = self.worker is not None
        if running:
            enabled = self.cancellable and not self.cancel_event.is_set()
            text, kind = t("main.stop_button"), "danger"
        else:
            enabled, text, kind = True, self.next_text, "primary"
        # 포커스가 있던 버튼을 끄면 Qt가 포커스를 엉뚱한 곳으로 넘긴다. 기록으로 옮겨 둔다.
        if not enabled and QApplication.focusWidget() is button:
            self.log.setFocus()
        button.setText(text)
        button.setEnabled(enabled)
        if button.objectName() != kind:
            button.setObjectName(kind)
            button.style().unpolish(button)
            button.style().polish(button)
        self.back_button.setText(t("main.back_button"))
        self.back_button.setEnabled(not running and self.back_target() is not None)
        self.reset_button.setEnabled(not running)
        self.install_button.setEnabled(not self.building)
        self.menu_button.setEnabled(not running or self.building == core.BUILD)
        self.update_button.setEnabled(not running or self.building == core.UPDATE)
        self.new_build_button.setEnabled(not running)
        self.menu_button.setAccessibleName(t("main.builds_menu.count", count=self.menu_button.count))
        writing = running and not self.cancellable
        button.setToolTip(t("main.stop_button.writing") if writing else "")
        self.stop_hint.setText(t("main.stop_button.writing") if writing else "")
        self._update_stage()

    def on_action(self):
        if self.worker:
            self.on_stop()
        elif self.flow_finished:
            self.reset_to_start()
        else:
            self.show_install()
            self.start("next")

    def on_reset(self):
        """'초기화': 쉬는 중에만. 진행 기록을 지울지 묻고(기본 '아니요') 예면 시작 화면으로 간다."""
        if not self.worker:
            self.reset_to_start()

    def on_update(self):
        """'단말 업데이트' 메뉴: 바로 시작한다. 첫 질문이 하는 일을 알리고 그만둘 수 있게 한다. 도는 중이면 표시만 되돌린다."""
        if self.worker:
            self._mark_menu(self.building)
        else:
            self.start(core.UPDATE)

    def _mark_menu(self, name):
        """위쪽 탭에서 지금 보는 것(core.JOBS의 이름)을 표시한다. 빈 글이면 설치 단계를 보는 중이다."""
        self.install_button.setChecked(not name)
        self.update_button.setChecked(name == core.UPDATE)
        self.menu_button.setChecked(name == core.BUILD)

    # 'ROM 빌드' 메뉴
    def refresh_builds(self, flow=None):
        """빌드 목록과 탭의 숫자를 산출물 폴더의 builds/에서 다시 읽는다."""
        flow = flow or self._idle_flow()
        root = flow.out_root()
        rows = archive.releases(root)
        self.menu_button.set_count(len(rows))
        self.menu_button.setAccessibleName(t("main.builds_menu.count", count=len(rows)))
        while self.builds_list.count():
            widget = self.builds_list.takeAt(0).widget()
            if widget:
                widget.setParent(None)  # 바로 떼어 낸다(deleteLater만 하면 이벤트 루프 전까지 남아 보인다)
                widget.deleteLater()
        installed = flow.state.get("installed_release")
        self.build_cards = [self._build_card(path, manifest, when, str(path) == installed) for path, manifest, when in rows]
        for card_ in self.build_cards:
            self.builds_list.addWidget(card_)
        if not rows:
            self.builds_list.addWidget(wrap_label(t("main.builds_empty"), "muted"))
        self.builds_list.addSpacing(4)
        self.builds_folder = wrap_label(t("main.builds_folder", path=root), "muted")
        self.builds_list.addWidget(self.builds_folder)
        self.builds_list.addStretch(1)

    def _build_card(self, path, manifest, when, installed):
        """빌드 한 장: 이름과 태그('마지막으로 설치함'), 버전·만든 시각, '폴더' 버튼."""
        box = card("buildCard")
        box.path = path
        row = QHBoxLayout(box)
        row.setContentsMargins(16, 14, 16, 14)
        row.setSpacing(14)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(8)
        box.name = NameLabel("buildName", path.name, box)
        top.addWidget(box.name)
        tags = [("tag", t("main.builds_installed"))] if installed else []
        box.tags = [text for _, text in tags]
        for name, text in tags:
            top.addWidget(named_label(name, text), 0, Qt.AlignVCenter)
        top.addStretch(1)
        texts.addLayout(top)
        meta = core.Flow.release_choice(path, manifest, when).partition("\n")[2]
        box.meta = wrap_label(meta, "buildMeta")
        texts.addWidget(box.meta)
        row.addLayout(texts, 1)
        box.folder = make_button(t("main.builds_open"))
        box.folder.clicked.connect(lambda _=False, p=path: open_folder(p))
        row.addWidget(box.folder, 0, Qt.AlignVCenter)
        return box

    def show_builds(self):
        """'ROM 빌드' 메뉴를 연다. 설치 단계가 도는 동안은 열지 않고, 빌드가 도는 동안은 빌드 진행 화면을 그대로 둔다."""
        if self.worker and not self.building:
            self.menu_button.setChecked(False)
            return
        self._mark_menu(self.building or core.BUILD)
        self.stack.setCurrentWidget(self.main_page)
        if self.building:
            self.work_stack.setCurrentWidget(self.work_view)
            return
        self.refresh_builds()
        self.work_stack.setCurrentWidget(self.builds_page)
        self._update_stage()
        if self.new_build_button.isEnabled():
            self.new_build_button.setFocus()

    def show_install(self):
        """설치 단계 진행 화면으로 돌아온다. 빌드가 도는 동안은 빌드 화면을 그대로 둔다."""
        self._mark_menu(self.building)
        if self.building:
            return
        self.work_stack.setCurrentWidget(self.work_view)
        self._update_stage()

    def _show_build_head(self):
        """빌드하는 중 진행 화면의 머리: 단계 표시 없이 하는 일과 설명."""
        self._show_steps(False)
        self.step_title.setText(core.step_title(self.building))
        self.step_sub.setText(t("main.builds_running_sub") if self.building == core.BUILD else core.step_detail(self.building))

    def back_target(self):
        """'이전'이 체크포인트의 다음으로 둘 단계. 1단계거나 시작 전이면 None."""
        state = core.State(core.STATE_PATH)
        nxt = state.get("next")
        if nxt == "finished":
            return core.STEP_NAMES[-1]
        if nxt not in core.STEP_NAMES:
            return None
        current = self._idle_flow().plan_start("next")
        index = core.STEP_NAMES.index(current)
        return core.STEP_NAMES[index - 1] if index > 0 else None

    def on_back(self):
        """체크포인트의 다음 단계를 하나 앞으로 옮긴다. 그 단계의 완료 표시만 지우고, 받아 둔 파일과
        하위 단계 기록은 남겨서 다시 하면 끝난 부분은 확인만 하고 넘어간다. 기기에 쓰는 단계면 한 번 더 묻는다."""
        target = self.back_target()
        if self.worker or target is None:
            return
        words = step_words(target)
        if target in core.WRITE_STEPS and not self.message(
                "warning", t("main.back_write_title"), t("main.back_write_text", **words), ask=True,
                default_yes=False):
            return
        if self.worker:  # 묻는 사이 터미널에서 시작했으면 그대로 둔다
            return
        state = core.State(core.STATE_PATH)
        state.delete(f"step_{target}", "finished_at")
        state.set("next", target)
        self.on_log(t("main.back_done", **words), "say")
        self.refresh_idle()

    # 실행
    def show_main(self):
        self.stack.setCurrentWidget(self.main_page)
        self.focus_default()

    def focus_default(self):
        """첫 포커스는 '다음'(못 누르면 기록)에 둔다."""
        (self.action_button if self.action_button.isEnabled() else self.log).setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if self.stack.currentWidget() is self.main_page:
            self.focus_default()
        if self.continue_pending:  # 창이 그려진 뒤에 묻는다
            self.continue_pending = False
            QTimer.singleShot(0, self.ask_continue)

    def ask_continue(self):
        """진행 중인 체크포인트가 있으면 '계속하시겠습니까?'를 묻는다. 예는 다음 단계를 바로 시작하고,
        아니요는 한 번 더 확인한 뒤 체크포인트와 세션 기록을 지우고 시작 화면으로 간다(받아 둔 백업·빌드 파일은 그대로).
        Esc나 닫기, 확인에서 아니요는 아무것도 하지 않는다."""
        if self.worker or core.State(core.STATE_PATH).get("next") not in core.STEP_NAMES:
            return
        target = self._idle_flow().plan_start("next")
        dialog = MessageDialog(self, "question", t("main.continue_title"),
                               t("main.continue_text", **step_words(target)), yes_no_buttons(), default="yes")
        self.continue_dialog = dialog
        try:
            dialog.exec()
        finally:
            self.continue_dialog = None
        if dialog.choice == "yes":
            self.start("next")
        elif dialog.choice == "no" and not self.worker:
            self.reset_to_start()

    def reset_to_start(self):
        """진행 기록을 지울지 한 번 더 묻고(기본 '아니요'), 예면 체크포인트와 세션 기록을 지우고 시작 화면으로 간다.
        받아 둔 백업·빌드 파일은 그대로다. '계속하시겠습니까?'의 아니요와 다 마친 뒤의 '처음으로'가 쓴다."""
        # 완료한 단계 기록이 한 번에 사라지므로 기본을 '아니요'로 두고 묻는다.
        if not self.message("warning", t("main.discard_title"), t("main.discard_text"), ask=True,
                            default_yes=False) or self.worker:
            return
        core.State(core.STATE_PATH).clear()
        self.last_done = None
        self.last_status = ""
        self.log_open = False
        self.log.clear()
        self.events.clear()  # 터미널 attach에 지운 기록이 다시 나오지 않게
        self.notice.hide()
        self._update_snapshot(notice="")
        self.refresh_idle()
        self.stack.setCurrentWidget(self.start_page)

    def message(self, kind, title, text, ask=False, default_yes=True):
        """알림(확인 하나) 또는 예/아니요 질문. 질문이면 '예'를 눌렀는지 돌려준다."""
        if ask:
            buttons, default, escape = yes_no_buttons(), "yes" if default_yes else "no", "no"
        else:
            buttons, default, escape = [("ok", t("common.ok"))], "ok", "ok"
        dialog = MessageDialog(self, kind, title, text, buttons, default=default, escape=escape)
        dialog.exec()
        return dialog.choice == "yes"

    def start(self, mode, step=None):
        """mode build는 'ROM 빌드' 메뉴의 새 빌드, update는 '단말 업데이트' 메뉴, 나머지는 설치 단계다(next는 '다음')."""
        if self.continue_dialog is not None:  # 터미널에서 시작하면 열려 있던 '계속' 질문은 닫는다
            self.continue_dialog.done(0)
        self.show_main()
        if self.worker:
            return
        self.cancel_event.clear()
        self.cancellable = True
        self.step_clock = None
        self.run_clock = time.monotonic()
        self.last_done = None
        self.last_status = ""
        self.acting = False
        self._clear_task(None, "")
        self.notice.hide()
        self._update_snapshot(notice="")
        self.building = mode if mode in core.JOBS else ""
        if self.building:
            self.show_builds()
            self.work_stack.setCurrentWidget(self.work_view)
            self._show_build_head()
        else:
            self.show_install()
        self.worker = Worker(self.bridge, self.cancel_event, mode, step)
        self.worker.finished_with.connect(self.on_finished)
        self.worker.start()
        self.tick_timer.start()
        self.eta_label.setText("")
        self.task_card.show()
        self.show_log(True)
        self._motion(True)
        self._update_task()
        self.update_buttons()

    def on_stop(self):
        if self.worker and self.cancellable:
            self.cancel_event.set()
            self.update_buttons()
            self.on_log(t("main.stopping"), "warn")

    def on_finished(self, status, message):
        """한 단계를 마치면(step) 기록에 한 줄만 남기고, 빌드를 마치면(built) 빌드 목록으로 돌아간다.
        전부 완료, 멈춤, 오류일 때만 대화상자를 띄운다."""
        self.worker.wait()
        self.worker = None
        self.last_status = status
        self.acting = False
        self.log_open = status in ("stopped", "error")  # 멈췄으면 까닭이 적힌 기록을 그대로 보여 준다
        self.notice.hide()
        was_building, self.building = self.building, ""
        self.tick_timer.stop()
        if status == "step" and self.run_clock is not None:
            self.last_done = (message, t("main.task_finished", duration=runner.fmt_dur(time.monotonic() - self.run_clock)))
        self._clear_task(None, "")
        self.step_clock = None
        self.run_clock = None
        self._update_snapshot(task=None)
        self.on_log(message, "heading" if status in ("step", "done", "built") else "warn")
        self.events.add("finished", f"{status}: {message}")
        self.refresh_idle()
        if was_building == core.UPDATE:
            self.show_install()
        elif was_building:
            self.show_builds()
        if status in ("step", "built") or not (self.server is None or self.isVisible()):
            return
        kind, title = {"done": ("info", "main.finished_title"), "stopped": ("warning", "main.finished_title.stopped"),
                       "error": ("danger", "main.finished_title.error")}[status]
        self.message(kind, t(title), message)

    def closeEvent(self, event):
        if self.worker:
            if not self.cancellable:
                self.message("warning", t("main.close_busy_title"), t("main.close_busy_text"))
                event.ignore()
                return
            if not self.message("question", t("main.close_title"), t("main.close_question"), ask=True,
                                default_yes=False):
                event.ignore()
                return
            self.cancel_event.set()
            if self.pending:
                self.remote_answer(self.pending["id"], None, True)
            self.worker.wait(15000)
        self.stop_server()
        event.accept()

    def stop_server(self):
        if self.server:
            self.server.close()
            self.server = None

    # 신호 처리
    def on_log(self, text, kind):
        self.events.add(kind, text)
        self.window_log.write(kind, text)
        if kind == "output":
            self.append_output(text)
            return
        if kind == "notice":
            self.notice.set_text(text)
            self.notice.show()
            self._update_snapshot(notice=text)
            self.acting, self.notice_action = True, text
            self._update_stage()
        fmt = QTextCharFormat()
        color = {"warn": "red_ink", "notice": "amber_ink", "heading": "accent_ink"}.get(kind)
        if color:
            fmt.setForeground(QColor(TOKENS[color]))
        if kind == "heading":
            fmt.setFontWeight(QFont.Bold)
        cursor = self.log.textCursor()
        cursor.movePosition(QTextCursor.End)
        if self.log.document().lastBlock().text():
            cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
        prefix = t(f"main.log_prefix.{kind}") if kind in ("warn", "notice", "heading") else ""
        insert_linked(cursor, prefix + text, fmt)
        cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()
        if kind != "say" or text != t("guide.usage"):
            self.guide_shown = False

    def append_output(self, text):
        """명령 출력을 붙인다. \\r은 같은 줄을 다시 쓰는 진행 막대라 마지막 줄을 바꾼다.
        Windows 프로그램의 줄 끝 \\r\\n은 줄바꿈이다(진행 줄로 보면 그 줄이 지워진다)."""
        text = ANSI.sub("", text).replace("\r\n", "\n")
        cursor = self.log.textCursor()
        cursor.movePosition(QTextCursor.End)
        plain = QTextCharFormat()
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if i:
                cursor.insertBlock(QTextBlockFormat(), plain)
            if "\r" in line:
                line = line.rsplit("\r", 1)[1]
                cursor.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
            insert_linked(cursor, line, plain)
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()

    def on_steps(self, states, current, idle=False):
        if self.building:  # 빌드는 설치 단계가 아니다. 단계 표시는 쉬는 중 그대로('다음' 단계 표시) 둔다.
            states, current, idle = {**states, **{s: "pending" for s, v in states.items() if v == "running"}}, \
                self.idle_target, True
        shown = {}
        for i in range(self.step_list.count()):
            item = self.step_list.item(i)
            step = item.data(STEP_ROLE)
            state = states.get(step, "pending")
            if idle and step == current:
                state = "next"
            shown[step] = state
            item.setData(STATE_ROLE, state)
            item.setData(CURRENT_ROLE, step == current)
            title = core.step_title(step)
            # 그리기는 StepDelegate가 한다. 글자는 화면 읽기 프로그램과 도움말용이다.
            item.setText(f"{i + 1}. {title}")
            item.setToolTip(f"{title} — {core.step_detail(step)}")
            item.setData(Qt.AccessibleTextRole, f"{i + 1}. {title}, {state_label(state) or t('main.state_pending')}")
        self._update_snapshot(steps=shown, current=current)
        self.step_list.viewport().update()
        self._motion("running" in shown.values() or self.worker is not None)

    def _pulse(self):
        """지금 단계의 고리를 1.6초 주기로 은은하게 밝혔다 줄이고(그 칸만 다시 그린다) 단말 그림을 움직인다."""
        if self.stage.moving():
            self.stage.advance(time.monotonic())
        delegate = self.step_list.itemDelegate()
        delegate.level = 0.5 + 0.5 * math.cos(time.monotonic() * 2 * math.pi / 1.6)
        for i in range(self.step_list.count()):
            item = self.step_list.item(i)
            if item.data(STATE_ROLE) == "running":
                self.step_list.viewport().update(self.step_list.visualItemRect(item))

    def _tick(self):
        """실행 중 1초마다: 전체 진행, 작업 카드, 남은 시간을 다시 계산한다."""
        self._update_progress()
        self._update_task()

    def _update_progress(self):
        """제목 위의 전체 진행 막대. 단계를 시작할 때의 전체 비율에 이 단계 몫(단계 예상 / 전체 예상)만큼 더한다.
        단계 안의 진행은 작업 진행도, 모르면 지난 시간 / 예상(최대 0.9)이다. 한 단계 안에서는 줄어들지 않는다.
        빌드 중에는 설치 단계가 움직이지 않으므로 쉬는 중의 값 그대로다."""
        value = self.progress_value
        if self.last_overall:
            fraction, _, _, step_eta, total_eta = self.last_overall
            value = fraction
            if self.worker and self.step_clock:
                total = total_eta / (1 - fraction) if fraction < 1 else 0
                share = step_eta / total if total else 0
                if self.task_fraction is not None:
                    inner = self.task_fraction
                elif self.step_clock[1]:
                    inner = min(0.9, (time.monotonic() - self.step_clock[0]) / self.step_clock[1])
                else:
                    inner = 0.0
                value = max(self.progress_value, min(1.0, fraction + share * max(0.0, min(inner, 1.0))))
        self.progress_value = value
        self.overall_bar.setValue(round(value * 1000))
        self.overall_pct.setText(f"{value * 100:.0f}%")

    def _run_clock(self):
        """(시작 시각, 예상 초): 빌드면 빌드 전체, 설치면 이 단계."""
        if self.building:
            return (self.run_clock, core.JOBS[self.building]) if self.run_clock else None
        return self.step_clock

    def _update_task(self):
        """작업 카드(실행 중)와 오른쪽 위 남은 시간. 작업이 없으면 단계(빌드) 이름과 그 경과 시간을 쓴다."""
        if not self.worker:
            return
        now = time.monotonic()
        clock = self.task_clock if self.current_task else self._run_clock()
        if self.task_fraction is not None:
            inner = self.task_fraction
        elif clock and clock[1]:
            inner = min(0.9, (now - clock[0]) / clock[1])
        else:
            inner = 0.0
        self.task_value = max(self.task_value, max(0.0, min(inner, 1.0)))
        self.task_bar.setValue(round(self.task_value * 1000))
        if not self.current_task:
            if self.building:
                label = core.step_title(self.building)
            else:
                label = core.step_title(core.STEP_NAMES[self.last_overall[1]]) if self.last_overall else ""
            self.task_label.setText(label)
            self.task_label.setToolTip(label)
        elapsed = t("main.task_elapsed", duration=runner.fmt_dur(now - clock[0])) if clock else ""
        self.task_info.setText(self.download_info or self.detail_info or elapsed)
        run = self._run_clock()
        left = run[1] - (now - run[0]) if run and run[1] else 0
        self.eta_label.setText(t("main.eta_remaining", duration=runner.fmt_dur(math.ceil(left))) if left >= 1 else "")
        self._update_stage()

    def on_overall(self, fraction, index, elapsed, step_eta, total_eta):
        if self.building:  # 빌드 중에는 설치 단계의 머리를 바꾸지 않는다
            return
        new_step = self.last_step != index
        self.last_overall = (fraction, index, elapsed, step_eta, total_eta)
        count = len(core.STEP_NAMES)
        step = core.STEP_NAMES[index]
        self.step_index.setText(t("main.step_index", number=index + 1, count=count))
        self._show_steps(True)
        self.step_title.setText(core.step_title(step))
        self.step_sub.setText(core.step_detail(step))
        if self.worker and (self.step_clock is None or new_step):
            self.step_clock = (time.monotonic(), step_eta)
        if new_step or not self.worker:
            self.progress_value = fraction
        self.last_step = index
        self._update_detail()
        self._update_progress()
        if self.worker:
            self._update_task()
        else:  # 쉬는 중에는 이 단계의 예상 시간
            self.eta_label.setText(t("main.task_expect", duration=runner.fmt_dur(step_eta)) if step_eta else "")
        self._update_snapshot(overall={"fraction": fraction, "step_index": index, "step_count": count,
                                       "elapsed": elapsed, "step_eta": step_eta, "total_eta": total_eta})

    def _clear_task(self, label, tooltip):
        """작업 카드를 비운다: 작업 진행도와 다운로드·크기 글자를 지우고, 막대를 처음부터 다시 채운다."""
        self.current_task = label
        self.task_fraction = None
        self.task_value = 0.0
        self.download_info = ""
        self.detail_info = ""
        self.task_clock = None
        self.task_info.setToolTip(tooltip)

    def on_task_start(self, label, expect, kind):
        self._clear_task(label, "")
        self.task_clock = (time.monotonic(), expect)
        self.current_kind = kind
        self.task_label.setText(label)
        self.task_label.setToolTip(label)
        info = t("main.task_expect", duration=runner.fmt_dur(expect)) if expect else ""
        self._update_snapshot(task={"label": label, "fraction": None, "info": info})
        self._update_progress()
        self._update_task()

    def on_task(self, label, fraction, elapsed, eta, detail):
        if label != self.current_task:
            self.on_task_start(label, 0, "")
        self.task_fraction = fraction
        if fraction is not None:  # 사람이 할 일을 마쳐 작업이 나아가기 시작했다
            self.acting = False
        remaining = eta is not None and t("main.task_remaining", duration=runner.fmt_dur(eta))
        if self.current_kind == "download":
            # 다운로드: 파일 이름은 왼쪽 라벨, 오른쪽에는 속도와 남은 시간만.
            self.download_info = " · ".join(p for p in (detail, remaining) if p)
            self._update_snapshot(task={"label": label, "fraction": fraction, "info": self.download_info})
        else:
            # 진행률·경과·남은 시간 전체는 툴팁과 세션 status에 싣는다.
            parts = [t("main.task_elapsed", duration=runner.fmt_dur(elapsed))]
            if fraction is not None:
                parts.insert(0, f"{fraction * 100:.1f}%")
            if detail:
                parts.append(detail)
            if remaining:
                parts.append(remaining)
            self.task_info.setToolTip(", ".join(parts))
            self._update_snapshot(task={"label": label, "fraction": fraction, "info": " · ".join(parts)})
            # 진행률을 아는 작업이면 오른쪽에 크기·속도·남은 시간을 쓴다. 모르면 경과 시간이다.
            self.detail_info = " · ".join(p for p in (detail, remaining) if p) if fraction is not None else ""
        self._update_progress()
        self._update_task()

    def on_task_done(self, label, elapsed, ok):
        info = t("main.task_finished" if ok else "main.task_finished.failed", duration=runner.fmt_dur(elapsed))
        self._clear_task(None, info)
        self._update_snapshot(task={"label": label, "fraction": 1.0 if ok else None, "info": info})
        self._update_progress()
        self._update_task()

    def on_copy(self, text):
        QGuiApplication.clipboard().setText(text)

    def on_busy(self, cancellable):
        self.cancellable = cancellable
        self.update_buttons()

    def _dialog(self, req):
        """질문 종류에 맞는 대화상자와, 확인했을 때 값을 읽는 함수를 돌려준다."""
        kind = req["kind"]
        if kind == "ask":
            # 위험 질문(기기에 쓰기 등)은 빨간 삼각형과 빨간 문장. Esc는 '아니요'다.
            danger = bool(req.get("danger"))
            d = MessageDialog(self, "danger" if danger else "question",
                              t("dialog.warning_title" if danger else "dialog.ask_title"), req["question"],
                              yes_no_buttons(req.get("labels"), danger), default="yes" if req["default"] else "no",
                              escape="no")
            return d, lambda: (d.choice == "yes", False)
        if kind == "choose":
            d = ChooseDialog(self, req["question"], req["options"], req["default"])
            return d, lambda: (d.group.checkedId(), d.result() != QDialog.Accepted)
        if kind == "choose_many":
            d = ChooseManyDialog(self, req["question"], req["choices"], req["default"])
            return d, lambda: (d.multi.selected(), d.result() != QDialog.Accepted)
        if kind == "options":
            d = OptionsDialog(self, req["title"], req["fields"])
            return d, lambda: (d.result_values(), d.result() != QDialog.Accepted)
        if kind == "value":
            d = TextDialog(self, t("dialog.value_title"), req["question"], req["default"])
            return d, lambda: (d.edit.text(), d.result() != QDialog.Accepted)
        if kind == "path":
            d = PathDialog(self, req["question"], req["default"], req["path_kind"])
            return d, lambda: (d.path(), d.result() != QDialog.Accepted)
        if kind == "password":
            d = TextDialog(self, t("dialog.password_title"), req["question"], password=True)
            return d, lambda: (d.edit.text(), d.result() != QDialog.Accepted)
        raise ValueError(kind)

    def on_request(self, req):
        self.question_seq += 1
        pending = {"id": self.question_seq, "req": req, "dialog": None, "remote": False,
                   "question": describe_question(self.question_seq, req)}
        try:
            dialog, read = self._dialog(req)
            pending["dialog"] = dialog
            self.pending = pending
            self.events.add("question", json.dumps(pending["question"], ensure_ascii=False))
            dialog.exec()
            if not pending["remote"]:
                result, cancelled = read()
                if cancelled:
                    req["cancelled"] = True
                else:
                    req["result"] = result
        finally:
            self.pending = None
            req["event"].set()


class WindowLog:
    """창에 붙는 기록을 work/logs/window-<날짜-시각>.log에도 남긴다. 창은 터미널 없이 떠서 화면이 유일한 기록이었다.
    첫 기록 때 이름을 정하고, 최근 KEEP개만 둔다. Windows는 열어 둔 파일이 있는 폴더를 지우지 못하므로 쓸 때마다 열고 닫는다.
    파일에 쓰지 못해도 창은 그대로 동작한다."""
    KEEP = 20

    def __init__(self):
        self.path = None
        self.failed = False
        self.at_line_start = True

    def _start(self):
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self.path = LOGS_DIR / f"window-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}.log"
        self.path.touch()
        for old in sorted(LOGS_DIR.glob("window-*.log"))[:-self.KEEP]:
            old.unlink(missing_ok=True)

    def write(self, kind, text):
        if self.failed:
            return
        text = ANSI.sub("", text).replace("\r\n", "\n")
        if kind != "output":  # 안내·경고는 시각과 종류를 붙여 한 줄로 쓴다
            lead = "" if self.at_line_start else "\n"
            text = f"{lead}[{time.strftime('%H:%M:%S')} {kind}] {text}\n"
        if not text:
            return
        try:
            if not self.path:
                self._start()
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(text)
            self.at_line_start = text.endswith("\n")
        except OSError:
            self.failed = True


def log_failure(where):
    """창 밖으로 보이지 않는 오류를 work/gui.log에 남긴다(실행기가 터미널 없이 띄우므로)."""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {where}\n{traceback.format_exc()}\n")
    except OSError:
        pass


def main():
    try:
        app = QApplication(sys.argv)
        app.setApplicationName(t("main.window_title"))
        app.setWindowIcon(app_icon())
        apply_theme(app)
        window = MainWindow()
        try:
            window.start_server()
        except session.SessionBusy as busy:
            window.message("warning", t("main.session_busy_title"), t("main.session_busy_text", pid=busy.args[0]))
            return 1
        except OSError as exc:
            log_failure("session")
            window.on_log(t("main.session_unavailable", error=exc), "warn")
        app.aboutToQuit.connect(window.stop_server)
        # kill(SIGTERM)이나 Ctrl-C로 끝나도 세션 파일을 지우도록 Qt 이벤트 루프를 빠져나가게 한다.
        # Python 신호 처리기는 이벤트 루프가 Python 코드로 돌아올 때만 불리므로 타이머로 깨운다.
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: app.quit())
        wake = QTimer()
        wake.start(500)
        wake.timeout.connect(lambda: None)
        window.show()
        return app.exec()
    except Exception:
        log_failure("main")
        raise


if __name__ == "__main__":
    sys.exit(main())
