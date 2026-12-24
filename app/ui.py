"""흐름(core)과 화면(cli, gui) 사이의 약속.

흐름은 이 클래스의 메서드로만 사용자와 주고받는다. 터미널과 창이 같은 흐름을 쓰도록 하기 위해서다.
"""


from collections import namedtuple

# options()의 한 항목. choices: [(value, 보이는 글), ...]. default는 그중 하나의 value이고,
# multi면 여러 개를 고르며 default는 value의 목록이다(돌려주는 값도 choices 순서의 목록).
# check면 choices는 [(끈 값, 글), (켠 값, 글)] 두 개이고, 창은 켠 쪽 글을 쓴 체크박스로 보여 준다.
Option = namedtuple("Option", "key label choices default help multi check", defaults=(False, False))


class Abort(Exception):
    """흐름을 멈춘다. 체크포인트는 남기고, 다시 실행하면 같은 단계부터 이어 간다."""


class Cancelled(Exception):
    """사용자가 멈춤을 눌렀다. Abort와 같이 체크포인트에서 이어 간다."""


class UI:
    """화면 구현의 기본형. 질문 메서드는 사용자가 답할 때까지 기다린다."""

    is_tty = False  # 터미널이면 sudo가 직접 암호를 묻는다. 창이면 password()로 받는다.

    # 알림
    def say(self, text): raise NotImplementedError
    def warn(self, text): raise NotImplementedError
    def notice(self, text):
        """사용자가 기기에서 직접 할 일(어댑터 다시 꽂기 등)."""
        raise NotImplementedError
    def heading(self, text): raise NotImplementedError
    def output(self, text):
        """실행 중인 명령의 출력. 진행 막대를 다시 그리는 \\r이 섞여 있다."""
        raise NotImplementedError

    # 질문
    def ask(self, question, default=True, danger=False, labels=None):
        """예/아니요. danger면 위험한 선택을 확인하는 경고로 보여 준다(창은 경고 대화상자).
        labels=(예 문구, 아니요 문구)면 창의 두 버튼에 그 글을 쓴다. 터미널은 그대로 y/n으로 묻는다."""
        raise NotImplementedError
    def choose(self, question, options, default=None):
        """options 중 하나를 골라 0부터 센 번호를 돌려준다. default가 None이면 반드시 고르게 한다."""
        raise NotImplementedError
    def ask_value(self, question, default=""): raise NotImplementedError
    def ask_path(self, question, default="", kind="dir"):
        """kind: dir, file, dir_or_zip"""
        return self.ask_value(question, default)
    def password(self, prompt):
        """관리자 암호. 취소하면 None."""
        raise NotImplementedError
    def options(self, title, fields):
        """여러 선택을 한 화면에서 묻는다. 창은 한 대화상자로, 터미널은 차례로 묻는다.
        fields: [Option, ...]. 돌려주는 값: {key: 고른 value}."""
        result = {}
        for f in fields:
            values = [v for v, _ in f.choices]
            question = f"{title} — {f.label}" + (f" ({f.help})" if f.help else "")
            if f.multi:
                result[f.key] = self.choose_many(question, f.choices, f.default)
            else:
                index = self.choose(question, [text for _, text in f.choices], values.index(f.default))
                result[f.key] = values[index]
        return result

    def choose_many(self, question, choices, default):
        """여러 개 고르기. choices: [(value, 글)], default: value 목록. 화면이 구현한다."""
        raise NotImplementedError

    def copy(self, text):
        """글을 클립보드에 넣는다. 터미널에는 클립보드가 없어 화면에 보이는 글로 충분하다."""

    # 진행 표시
    def steps(self, states, current):
        """단계 목록의 상태. states: {단계: done|skipped|running|failed|pending}"""
    def overall(self, fraction, step_index, elapsed, step_eta, total_eta): pass
    def task_start(self, label, expect, kind): pass
    def task(self, label, fraction, elapsed, eta, detail): pass
    def task_done(self, label, elapsed, ok): pass
    def busy(self, cancellable):
        """지금 하는 일을 멈출 수 있는지. 기기에 쓰는 중에는 False."""
    def cancel_requested(self):
        return False
