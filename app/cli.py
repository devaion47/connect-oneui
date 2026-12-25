"""터미널 화면. 에이전트가 표준 입력으로 답을 넘겨도 동작한다.

실행: macOS·Linux는 `work/mtk-venv/bin/python -m app.cli [--lang ko|en] [명령]`,
Windows는 `work\\mtk-venv\\Scripts\\python.exe -m app.cli ...` (Python 환경은 실행기 NpayConnect.sh/.ps1이 만든다).
명령과 설명은 `python -m app.cli help`가 지금 언어로 보여 준다.

창(GUI) 세션이 켜져 있으면 흐름을 따로 시작하지 않고 그 세션에 붙는다(app/session.py). 같은 체크포인트를
두 흐름이 함께 고치지 않게 하기 위해서다.
"""
import os
import subprocess
import sys
import time

from . import core, env, folders, i18n, runner
from .i18n import t
from .ui import UI, Abort, Cancelled

COLOR = sys.stdout.isatty()
SCRIPTS = ("import_firmware", "build_rom", "enter_fastboot", "brom_unlock", "stock_backup", "install_rom")
FLOW_COMMANDS = ("resume", "restart", "from", "setup", "build", "update")
COMMANDS = ("resume", "restart", "from", "status", "setup", "build", "update", "attach", "answer", "stop")
YES, NO = ("y", "yes", "ㅛ"), ("n", "no", "ㅜ")  # ㅛ·ㅜ는 한글 자판에서 y·n 자리


def paint(code, text):
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def bar(fraction, width=20):
    filled = int(fraction * width)
    return "█" * filled + "░" * (width - filled)


def print_aborted(reason):
    print(paint("31", t("cli.aborted")) + reason, file=sys.stderr)


def parse_numbers(text, count):
    """'1, 3,5' → [0, 2, 4]. 범위 밖이나 숫자가 아니면 None."""
    picked = []
    for part in text.replace(" ", "").split(","):
        if not part.isdigit() or not 1 <= int(part) <= count:
            return None
        if int(part) - 1 not in picked:
            picked.append(int(part) - 1)
    return sorted(picked)


def task_parts(kind, fraction, elapsed, eta, detail):
    """작업 한 줄의 조각. 다운로드는 파일 이름이 라벨이라 막대, 속도, 남은 시간만 쓰고,
    다른 작업은 막대와 퍼센트, 지난 시간, 자세한 글, 남은 시간을 쓴다."""
    remaining = t("cli.task_eta", duration=runner.fmt_dur(eta)) if eta is not None else ""
    tail = [p for p in (detail, remaining) if p]
    if kind == "download":
        return ([bar(fraction, 10)] if fraction is not None else []) + tail
    lead = [f"{bar(fraction, 10)} {fraction * 100:.0f}%"] if fraction is not None else []
    return lead + [t("cli.task_elapsed", duration=runner.fmt_dur(elapsed))] + tail


class TerminalUI(UI):
    is_tty = sys.stdin.isatty()

    def __init__(self):
        self.task_info = {}
        self.inline = False

    def _end_inline(self):
        """고쳐 쓰던 진행 줄이 있으면 줄을 바꿔 그 줄을 남긴다."""
        if self.inline:
            sys.stdout.write("\n")
            self.inline = False

    def _line(self, text):
        self._end_inline()
        print(text, flush=True)

    def say(self, text):
        self._line(text)

    def warn(self, text):
        self._line(paint("33", t("cli.warn_prefix")) + text)

    def notice(self, text):
        self._line(paint("1;33", t("cli.notice_prefix")) + text.replace("\n", "\n  "))

    def heading(self, text):
        self._line("\n" + paint("1", "== " + text))

    def output(self, text):
        sys.stdout.write(text)
        sys.stdout.flush()

    def _input(self, prompt):
        self._end_inline()
        try:
            return input(prompt)
        except EOFError:
            print()
            return None

    def ask(self, question, default=True, danger=False, labels=None):
        if danger:
            self.warn(question)
            question = t("cli.danger_confirm")
        while True:
            answer = self._input(f"{question} [{'Y/n' if default else 'y/N'}] ")
            if answer is None or answer.strip() == "":
                return default
            if answer.strip().lower() in YES:
                return True
            if answer.strip().lower() in NO:
                return False

    def choose(self, question, options, default=None):
        for i, option in enumerate(options, 1):
            first, *rest = str(option).split("\n")  # 둘째 줄부터는 번호 아래로 들여 쓴다
            print(f"  {i}) {first}" + "".join(f"\n     {line}" for line in rest))
        while True:
            hint = f" [{default + 1}]" if default is not None else ""
            answer = self._input(f"{question}{hint}: ")
            if answer is None or answer.strip() == "":
                if default is not None:
                    return default
                if answer is None:
                    raise Abort(t("cli.input_ended"))
                continue
            if answer.strip().isdigit() and 1 <= int(answer) <= len(options):
                return int(answer) - 1
            print(t("cli.choose_range", count=len(options)))

    def choose_many(self, question, choices, default):
        values = [v for v, _ in choices]
        for i, (value, text) in enumerate(choices, 1):
            print(f"  {i:>3}) {'[x]' if value in default else '[ ]'} {text}")
        default_numbers = ",".join(str(values.index(v) + 1) for v in values if v in default)
        while True:
            answer = self._input(t("cli.choose_many_prompt", question=question, default=default_numbers))
            if answer is None or answer.strip() == "":
                return [v for v in values if v in default]
            picked = parse_numbers(answer, len(choices))
            if picked:
                return [values[i] for i in picked]
            print(t("cli.choose_many_invalid", count=len(choices)))

    def ask_value(self, question, default=""):
        answer = self._input(f"{question}{f' [{default}]' if default else ''}: ")
        return default if not answer else answer.strip()

    def password(self, prompt):
        import getpass
        try:
            return getpass.getpass(prompt + ": ")
        except EOFError:
            return None

    def overall(self, fraction, step_index, elapsed, step_eta, total_eta):
        self._line(paint("36", t("cli.overall", bar=bar(fraction), percent=f"{fraction * 100:3.0f}",
                                 index=step_index + 1, count=len(core.STEPS), elapsed=runner.fmt_dur(elapsed),
                                 step_eta=runner.fmt_dur(step_eta), total_eta=runner.fmt_dur(total_eta))))

    def task_start(self, label, expect, kind):
        # 명령은 30초(오래 걸리면 60초)마다 한 줄씩, 파일 작업은 한 줄을 고쳐 쓰며 보여 준다.
        interval = 60 if expect >= 1800 else 30
        self.task_info[label] = {"kind": kind, "interval": interval, "last": time.monotonic(), "step": -1}
        if kind == "command":
            text = t("cli.task_start", label=label)
            if expect:
                text += t("cli.task_expect", duration=runner.fmt_dur(expect))
            self._line(paint("36", text))

    def task(self, label, fraction, elapsed, eta, detail):
        info = self.task_info.get(label)
        if not info:
            return
        parts = task_parts(info["kind"], fraction, elapsed, eta, detail)
        self._show_task(info, f"  ⏱ {label} · " + " · ".join(parts), fraction)

    def _show_task(self, info, text, fraction):
        """파일 작업과 다운로드는 터미널이면 0.5초마다 한 줄을 고쳐 쓰고, 아니면(파이프) 10%마다 한 줄씩 쓴다.
        명령은 task_start에서 정한 간격(30초, 오래 걸리면 60초)마다 한 줄씩 쓴다."""
        now = time.monotonic()
        if info["kind"] in ("file", "download") and sys.stdout.isatty():
            if now - info["last"] >= 0.5:
                info["last"] = now
                sys.stdout.write("\r\033[K" + paint("36", text))
                sys.stdout.flush()
                self.inline = True
        elif info["kind"] in ("file", "download"):
            step = int((fraction or 0) * 10)
            if step != info["step"]:
                info["step"] = step
                self._line(text)
        elif now - info["last"] >= info["interval"]:
            info["last"] = now
            self._line(paint("36", text))

    def task_done(self, label, elapsed, ok):
        self.task_info.pop(label, None)
        key = "cli.task_done" if ok else "cli.task_done.failed"
        self._line(paint("36" if ok else "31", t(key, label=label, duration=runner.fmt_dur(elapsed))))


# ------------------------------------------------------------------ 로컬 흐름

def step_mark(flow, step, start):
    """단계 목록 앞의 표시. start 앞은 지난 단계, start는 여기부터, 뒤는 표시 없음."""
    order = core.STEP_NAMES
    if step == start:
        return t("cli.mark_here")
    if start in order and order.index(step) > order.index(start):
        return ""
    return {"done": t("cli.mark_done"), "skipped": t("cli.mark_skipped")}.get(flow.step_status(step),
                                                                             t("cli.mark_passed"))


def print_steps(flow, start):
    for i, step in enumerate(core.STEP_NAMES, 1):
        mark = step_mark(flow, step, start)
        print(f"  {i}. {step:<8} {f'[{mark}] ' if mark else ''}{core.step_title(step)} — {core.step_detail(step)}")


def show_status(flow):
    if not flow.state.path.exists():
        print(t("cli.status_none"))
        return
    nxt = flow.next_step()
    print(t("cli.status_header", path=flow.state.path))
    if nxt == "finished":
        print(t("cli.status_finished", when=flow.state.get("finished_at")))
        return
    print(t("cli.status_session", value=flow.session or t("cli.unset")))
    print(t("cli.status_serial", value=flow.serial or t("cli.unset.serial")))
    print(t("cli.status_release", value=flow.release or t("cli.unset")))
    print(t("cli.status_backup_zip", value=flow.state.get("backup_zip") or ""))
    print_steps(flow, nxt)
    flow.report_overall(nxt or core.STEP_NAMES[0])


def run_script(name, args):
    """app/scripts/<name>.py를 사용자의 현재 폴더에서 그대로 실행한다."""
    env.refresh()
    argv = [sys.executable, str(core.ROOT / "app" / "scripts" / f"{name}.py"), *args]
    # macOS는 BROM 단계의 USB 접근에 root가 필요하다. check는 기기에 접근하지 않는다.
    if name == "brom_unlock" and args[:1] and args[0] in ("probe", "backup", "unlock", "logs") \
            and env.IS_MAC and os.geteuid() != 0:
        argv = ["sudo", *argv]
    return subprocess.call(argv)


def local_start(flow, ui, command, args):
    """로컬 흐름을 시작할 단계. resume인데 이미 다 마친 흐름에서 처음부터 다시 하지 않기로 하면 None."""
    if command == "restart":
        print(t("cli.restart_notice"))
        return flow.plan_start("restart")
    if command == "from":
        return flow.plan_start("from", args[0] if args else None)
    start = flow.plan_start("resume")
    if start is None:
        print(t("cli.finished_before", when=flow.state.get("finished_at")))
        if not ui.ask(t("cli.ask_restart"), False):
            return None
        return flow.plan_start("restart")
    if flow.state.path.exists() and start != core.STEP_NAMES[0]:
        print(paint("1", t("cli.resume_notice")) + t("cli.resume_hint"))
    return start


def print_leftovers(flow):
    """멈춘 뒤 남은 것: 이어 갈 체크포인트 단계와 지우지 않은 푼 백업 폴더."""
    nxt = flow.next_step()
    if nxt and nxt != "finished":
        print(t("cli.checkpoint_left", step=nxt))
    if flow.session_unzipped and flow.session_unzipped.is_dir():
        print(t("cli.unzipped_left", path=flow.session_unzipped))


def run_local(command, args):
    ui = TerminalUI()
    flow = core.Flow(ui)
    env.refresh()
    try:
        if command == "status":
            show_status(flow)
            return 0
        if command == "setup":
            return 0 if flow.setup() else 1
        if command == "build":
            flow.run_build()
            return 0
        if command == "update":
            flow.run_update()
            return 0
        start = local_start(flow, ui, command, args)
        if start is None:
            return 0
        print(paint("1", t("cli.title")))
        print_steps(flow, start)
        print(t("cli.steps_hint"))
        flow.run_flow(start)
        return 0
    except (Abort, Cancelled) as exc:
        print_aborted(str(exc) or t("cli.stopped"))
    except KeyboardInterrupt:
        print("\n" + paint("33", t("cli.stopped")))
    print_leftovers(flow)
    return 1


# ------------------------------------------------------------------ 창(GUI) 세션

def connect_session():
    """켜져 있는 창 세션의 클라이언트. 없으면 None. PySide6 없는 Python에서도 불러올 수 있어야 한다."""
    try:
        from . import session
    except ImportError:
        return None
    return session.connect()


def call(client, op, **kw):
    reply = client.call(op, **kw)
    if isinstance(reply, dict) and reply.get("error"):
        raise Abort(t("cli.session_error", error=reply["error"]))
    return reply or {}


def print_session_status(status):
    print(paint("1", t("cli.session_status_header")))
    running = status.get("running")
    print("  " + t("cli.session_running" if running else "cli.session_idle"))
    states = status.get("steps") or {}
    current = status.get("current")
    for i, step in enumerate(core.STEP_NAMES, 1):
        state = states.get(step, "pending")
        mark = "▶" if step == current else " "
        print(f"  {mark} {i}. {core.step_title(step)} [{t(f'cli.state.{state}')}]")
    overall = status.get("overall")
    if isinstance(overall, dict) and overall.get("fraction") is not None:
        print("  " + t("cli.session_overall", percent=f"{overall['fraction'] * 100:.0f}"))
    task = status.get("task")
    if isinstance(task, dict) and task.get("label"):
        print("  ⏱ " + " · ".join(str(x) for x in (task.get("label"), task.get("info")) if x))
    if status.get("notice"):
        print("  " + t("cli.notice_prefix") + str(status["notice"]))
    question = status.get("question")
    if question:
        print("  " + t("cli.session_question", question=describe_question(question)))
        for i, option in enumerate(question.get("options") or [], 1):
            print(f"    {i}) " + option.replace("\n", "\n       "))


def describe_question(q):
    return q.get("text") or q.get("expected") or q.get("kind", "")


def question_fields(q):
    """세션 질문의 fields([{key, label, choices, default, help, multi}])를 Option 목록으로."""
    from .ui import Option
    return [Option(f["key"], f["label"], [tuple(c) for c in f["choices"]], f["default"], f.get("help") or "",
                   bool(f.get("multi")), bool(f.get("check"))) for f in q.get("fields") or []]


def answer_interactively(ui, q):
    """창이 묻고 있는 질문을 터미널에서 묻고 answer로 보낼 값을 만든다 (형식은 app/session.py 참고)."""
    kind, text = q.get("kind"), q.get("text", "")
    if kind == "ask":
        return ui.ask(text, bool(q.get("default", True)), danger=bool(q.get("danger")))
    if kind == "choose":
        return ui.choose(text, q.get("options") or [], q.get("default"))
    if kind == "choose_many":
        field = question_fields(q)[0]
        return ui.choose_many(text, field.choices, field.default)
    if kind == "options":
        return ui.options(text, question_fields(q))
    if kind in ("value", "path"):
        return ui.ask_value(text, q.get("default") or "")
    if kind == "password":
        return ui.password(text) or ""
    raise Abort(t("cli.session_unknown_question", kind=kind))


def show_event(ui, event):
    """세션 기록 한 건을 터미널에 쓴다. 질문은 attach가 status에서 받아 묻는다."""
    kind, text = event.get("kind"), event.get("text", "")
    if kind == "question":
        return
    getattr(ui, kind if kind in ("output", "warn", "notice", "heading") else "say")(text)


def attach(client, since=0):
    """세션의 기록을 since번부터 따라가며 보여 주고, 질문이 오면 터미널에서 답한다. 창의 작업이 끝나면 끝난다.
    Ctrl-C면 떨어지고 창의 작업은 계속된다."""
    ui = TerminalUI()
    print(t("cli.session_attached"))
    answered = set()
    try:
        while True:
            status = call(client, "status")
            reply = call(client, "events", since=since)
            for event in reply.get("events", []):
                show_event(ui, event)
            since = reply.get("next", since)
            q = status.get("question")
            if q and q.get("id") not in answered:
                value = answer_interactively(ui, q)
                answered.add(q.get("id"))
                call(client, "answer", id=q.get("id"), value=value)
            elif not status.get("running") and not reply.get("events"):
                print(t("cli.session_finished"))
                return 0
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n" + t("cli.session_detached"))
        return 0
    except (EOFError, OSError):
        print(t("cli.session_lost"), file=sys.stderr)
        return 1


def send_answer(client, args):
    """`answer <값>`: 창이 묻고 있는 질문에 답한다."""
    if not args:
        print(t("cli.answer_usage"), file=sys.stderr)
        return 2
    q = call(client, "status").get("question")
    if not q:
        print(t("cli.session_no_question"))
        return 1
    call(client, "answer", id=q.get("id"), value=parse_answer(q, " ".join(args)))
    print(t("cli.session_answered"))
    return 0


def start_remote(client, command, args):
    """흐름 명령은 새 흐름을 띄우지 않고 창에 시작을 부탁한다. 이미 돌고 있으면 그대로 둔다. 따라갈 기록의 첫 번호를 돌려준다."""
    print(t("cli.session_busy"))
    status = call(client, "status")
    if status.get("running"):
        print(t("cli.session_already_running"))
        return 0
    call(client, "start", mode=command, step=args[0] if args else None)
    print(t("cli.session_started", mode=command))
    return status.get("next_seq", 0)  # 앞서 끝난 작업의 기록은 다시 보여 주지 않는다


def run_remote(client, command, args):
    try:
        if command == "status":
            print_session_status(call(client, "status"))
            return 0
        if command == "stop":
            call(client, "stop")
            print(t("cli.session_stop"))
            return 0
        if command == "answer":
            return send_answer(client, args)
        return attach(client, start_remote(client, command, args) if command in FLOW_COMMANDS else 0)
    except Abort as exc:
        print_aborted(str(exc))
        return 1
    finally:
        client.close()


def parse_answer(q, text):
    """`answer <값>`의 글을 질문 종류에 맞는 값으로 바꾼다. choose는 1부터 센 번호, choose_many는 쉼표로 구분한 번호."""
    kind = q.get("kind")
    if kind == "ask":
        return text.strip().lower() in YES + ("1", "true")
    if kind == "choose":
        if not text.strip().isdigit():
            raise Abort(t("cli.answer_number"))
        return int(text) - 1
    if kind == "choose_many":
        choices = question_fields(q)[0].choices
        picked = parse_numbers(text, len(choices))
        if not picked:
            raise Abort(t("cli.answer_number"))
        return [choices[i][0] for i in picked]
    if kind == "options":
        raise Abort(t("cli.answer_use_attach"))
    return text


# ------------------------------------------------------------------ 입구

def take_language(args):
    """맨 앞의 `--lang ko`나 `--lang=ko`로 언어를 정하고, 나머지 인자를 돌려준다."""
    if args[:1] == ["--lang"] and len(args) > 1:
        i18n.set_language(args[1])
        return args[2:]
    if args[:1] and args[0].startswith("--lang="):
        i18n.set_language(args[0].split("=", 1)[1])
        return args[1:]
    return args


def main(argv=None):
    args = take_language(list(sys.argv[1:] if argv is None else argv))
    if args[:1] in (["-h"], ["--help"], ["help"]):
        print(t("cli.usage"))
        return 0
    if args and args[0] in SCRIPTS:
        return run_script(args[0], args[1:])
    command = args[0] if args else "resume"
    command = "restart" if command == "--restart" else command
    if command not in COMMANDS:
        print(t("cli.unknown_command", command=command, commands=" ".join(COMMANDS + SCRIPTS)), file=sys.stderr)
        return 2
    rest = args[1:]
    if command != "test":  # 테스트는 체크포인트를 건드리지 않아 세션과 함께 돌려도 된다.
        client = connect_session()
        if client is not None:
            return run_remote(client, command, rest)
    if command in ("attach", "answer", "stop"):
        print(t("cli.session_none"), file=sys.stderr)
        return 1
    return run_local(command, rest)


if __name__ == "__main__":
    sys.exit(main())
