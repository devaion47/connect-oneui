"""창의 작은 부품: 임시 폴더 경로 링크, 줄바꿈 라벨, 기록 칸, 버튼, 드롭다운, 단계 줄, 위쪽 탭,
이 단계에서 하는 일, '지금 할 일' 패널."""
import html
import os
import re
import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QTextCharFormat
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFrame, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QProgressBar, QPushButton,
    QSizePolicy, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from . import core
from .gui_theme import SIZE_BODY, SIZE_LEAD, SIZE_SMALL, TOKENS, paint_step_icon, ui_font
from .i18n import t

# 단계 목록(QListWidget) 항목의 데이터 역할. StepDelegate가 읽고 MainWindow가 쓴다.
STEP_ROLE, STATE_ROLE, CURRENT_ROLE, NUMBER_ROLE = Qt.UserRole, Qt.UserRole + 1, Qt.UserRole + 2, Qt.UserRole + 3


# ------------------------------------------------------------------ 임시 폴더 경로 링크

# OS 임시 폴더 아래 경로는 길고 읽기 어렵다. 화면에는 <임시 폴더>/…로 줄이고 누르면 그 폴더를 연다.
# 경로는 공백, 따옴표, 괄호, 한글(조사)에서 끝난다. 끝의 마침표와 쌍점은 문장 부호로 본다.
PATH_TAIL = r"(?P<rest>[/\\][^\s'\"<>()\[\]{},;\u3131-\u318e\uac00-\ud7a3]*)?(?![A-Za-z0-9_-])"


def temp_path_pattern():
    base = tempfile.gettempdir()
    prefixes = sorted({base.rstrip("/\\"), os.path.realpath(base).rstrip("/\\")}, key=len, reverse=True)
    flags = re.IGNORECASE if os.name == "nt" else 0
    return re.compile("(?:" + "|".join(map(re.escape, prefixes)) + ")" + PATH_TAIL, flags)


def split_temp_paths(text):
    """text를 (보일 글자, 열 경로 또는 None) 조각으로 나눈다. 임시 폴더 경로는 <임시 폴더>/…로 줄인다."""
    parts, last = [], 0
    for m in temp_path_pattern().finditer(text):
        rest = (m.group("rest") or "").rstrip(".:")
        end = m.end("rest") - (len(m.group("rest")) - len(rest)) if m.group("rest") else m.end()
        if m.start() > last:
            parts.append((text[last:m.start()], None))
        parts.append((t("main.temp_folder") + rest, text[m.start():end]))
        last = end
    if last < len(text):
        parts.append((text[last:], None))
    return parts


def shorten_temp_paths(text):
    return "".join(shown for shown, _ in split_temp_paths(text))


def open_folder(path):
    """경로가 파일이면 그 폴더를, 아직 없으면 있는 데까지 올라간 폴더를 연다."""
    folder = Path(path)
    while not folder.is_dir() and folder.parent != folder:
        folder = folder.parent
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


def linked_html(text):
    """QLabel용 HTML. 임시 폴더 경로만 링크로 바꾸고 나머지는 그대로 이스케이프한다."""
    out = []
    for shown, path in split_temp_paths(text):
        shown = html.escape(shown).replace("\n", "<br>")
        out.append(f'<a href="{html.escape(path)}" style="color:{TOKENS["accent_ink"]}">{shown}</a>' if path else shown)
    return "".join(out)


def set_linked_text(label, text):
    """라벨에 글자를 쓴다. 임시 폴더 경로가 있으면 <임시 폴더> 링크로 바꾸고, 누르면 그 폴더를 연다."""
    if any(path for _, path in split_temp_paths(text)):
        label.setTextFormat(Qt.RichText)
        label.setText(linked_html(text))
    else:
        label.setTextFormat(Qt.PlainText)
        label.setText(text)


# ------------------------------------------------------------------ 라벨, 기록, 버튼

def named_label(name, text=""):
    """QSS 선택자(objectName)를 붙인 한 줄 라벨."""
    label = QLabel(text)
    label.setObjectName(name)
    return label


def wrap_label(text, name=""):
    label = QLabel()
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
    label.linkActivated.connect(open_folder)
    set_linked_text(label, text)
    if name:
        label.setObjectName(name)
    if name == "question":  # 대화상자의 남는 높이를 질문이 가져가 위아래가 벌어지지 않게 한다
        policy = label.sizePolicy()
        policy.setVerticalPolicy(QSizePolicy.Fixed)
        label.setSizePolicy(policy)
    return label


class LogView(QPlainTextEdit):
    """설치 기록. <임시 폴더> 링크 위에서는 손가락 커서가 되고, 누르면(끌어 고르지 않았을 때) 그 폴더를 연다."""

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        link = self.anchorAt(event.position().toPoint())
        self.viewport().setCursor(Qt.PointingHandCursor if link else Qt.IBeamCursor)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        link = self.anchorAt(event.position().toPoint())
        if link and event.button() == Qt.LeftButton and not self.textCursor().hasSelection():
            open_folder(link)


def insert_linked(cursor, text, fmt):
    """기록에 text를 쓴다. 임시 폴더 경로는 <임시 폴더> 링크(파란 밑줄)로 쓴다."""
    for shown, path in split_temp_paths(text):
        if path:
            link = QTextCharFormat(fmt)
            link.setAnchor(True)
            link.setAnchorHref(path)
            link.setForeground(QColor(TOKENS["accent_ink"]))
            link.setFontUnderline(True)
            cursor.insertText(shown, link)
        else:
            cursor.insertText(shown, fmt)


class HintLabel(QLabel):
    """버튼 줄의 한 줄 안내. 창 폭을 밀어내지 않고, 좁으면 말줄임하고 전체 문장은 툴팁으로 보인다. 비면 숨긴다."""

    def __init__(self, align=Qt.AlignLeft):
        super().__init__()
        self.setObjectName("hint")
        self.setAlignment(align | Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.full = ""
        self.hide()

    def text(self):
        return self.full

    def setText(self, text):
        self.full = text
        self.setToolTip(text)
        self.setVisible(bool(text))
        self._elide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def _elide(self):
        self.ensurePolished()
        super().setText(self.fontMetrics().elidedText(self.full, Qt.ElideRight, max(self.width(), 0)))


class NameLabel(HintLabel):
    """뒤에 태그가 붙는 이름 한 줄. 이름만큼만 차지하고, 자리가 모자라면 말줄임한다."""

    def __init__(self, name, text, parent):
        super().__init__()
        self.setParent(parent)  # 부모가 없는 채로 글자를 넣으면 그 글자만 든 창이 잠깐 뜬다
        self.setObjectName(name)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.setText(text)

    def sizeHint(self):
        self.ensurePolished()
        return QSize(self.fontMetrics().horizontalAdvance(self.full) + 1, super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(0, super().minimumSizeHint().height())


def make_button(text, kind=""):
    button = QPushButton(text)
    if kind:
        button.setObjectName(kind)
    button.setCursor(Qt.PointingHandCursor)
    return button


def card(name="card"):
    frame = QFrame()
    frame.setObjectName(name)
    return frame


def progress_bar(name, height):
    """글자 없는 얇은 진행 막대(0~1000). name은 QSS 선택자(objectName)다."""
    bar = QProgressBar()
    if name:
        bar.setObjectName(name)
    bar.setRange(0, 1000)
    bar.setTextVisible(False)
    bar.setFixedHeight(height)
    return bar


def dialog_button(button):
    """대화상자 아래 버튼 줄의 버튼 모양: 손가락 커서, 누르기 쉬운 높이, 줄을 똑같이 나누는 폭."""
    button.setCursor(Qt.PointingHandCursor)
    button.setMinimumSize(104, 50)
    button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return button


class CheckBox(QCheckBox):
    """체크박스. Fusion의 체크 상자는 다크 테마에서 테두리가 묻혀 상자와 체크를 직접 그린다(체크 목록과 같은 모양)."""

    BOX = 16

    def __init__(self, text=""):
        super().__init__(text)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(self.BOX + 10 + fm.horizontalAdvance(self.text()) + 4, max(38, fm.height()))

    def minimumSizeHint(self):
        return QSize(self.BOX + 10, 38)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        tk = TOKENS
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(1, (self.height() - self.BOX) / 2, self.BOX, self.BOX)
        if self.isChecked():
            p.setPen(QPen(QColor(tk["accent"]), 1.5))
            p.setBrush(QColor(tk["accent"]))
            p.drawRoundedRect(box, 4, 4)
            p.setPen(QPen(QColor(tk["on_accent"]), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            path = QPainterPath(QPointF(box.left() + 4, box.top() + 8.5))
            path.lineTo(box.left() + 7, box.top() + 11.5)
            path.lineTo(box.left() + 12, box.top() + 5)
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        else:
            p.setPen(QPen(QColor(tk["edge"]), 1.5))
            p.setBrush(QColor(tk["panel"]))
            p.drawRoundedRect(box.adjusted(0.75, 0.75, -0.75, -0.75), 4, 4)
        if self.hasFocus():
            p.setPen(QPen(QColor(tk["accent"]), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box.adjusted(-2.5, -2.5, 2.5, 2.5), 6, 6)
        p.setPen(QColor(tk["ink"] if self.isEnabled() else tk["faint"]))
        p.setFont(self.font())
        text = QRectF(box.right() + 10, 0, self.width() - box.right() - 10, self.height())
        p.drawText(text, Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.text(), Qt.ElideRight, int(text.width())))
        p.end()


class Combo(QComboBox):
    """드롭다운. QSS의 기본 화살표는 어두운 바탕에서 묻혀 chevron을 직접 그린다."""

    def __init__(self):
        super().__init__()
        self.setItemDelegate(QStyledItemDelegate(self))  # 펼친 목록에 QSS의 항목 높이·여백이 먹게
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(46)

    def paintEvent(self, event):
        super().paintEvent(event)
        tk = TOKENS
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        active = self.hasFocus() or self.underMouse()
        color = tk["faint"] if not self.isEnabled() else tk["ink"] if active else tk["muted"]
        p.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        cx, cy = self.width() - 19.0, self.height() / 2.0
        chevron = QPainterPath(QPointF(cx - 5, cy - 2.5))
        chevron.lineTo(cx, cy + 2.5)
        chevron.lineTo(cx + 5, cy - 2.5)
        p.drawPath(chevron)
        p.end()


def state_label(state):
    return t(f"main.state_{state}") if state in ("done", "running", "failed", "skipped", "next") else ""


class StepDelegate(QStyledItemDelegate):
    """단계 한 칸(TDS의 ProgressStepper): 번호 원과 옆 단계로 이어지는 선, 그 아래 제목(좁으면 두 줄). 마친 단계는 번호 대신 체크다.
    고르는 목록이 아니라 선택·호버 표시가 없다. 색만으로 상태를 알리지 않도록 원의 모양과 제목 굵기도 다르다."""

    HEIGHT = 72
    ICON = 26  # 번호 원 지름

    def __init__(self, parent=None):
        super().__init__(parent)
        self.level = 1.0  # 진행 중 고리의 밝기(0~1). 창의 타이머가 바꾼다.

    def sizeHint(self, option, index):
        return index.data(Qt.SizeHintRole) or QSize(100, self.HEIGHT)

    def paint(self, painter, option, index):
        tk = TOKENS
        state = index.data(STATE_ROLE) or "pending"
        current = bool(index.data(CURRENT_ROLE))
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect)
        icon = QRectF(r.center().x() - self.ICON / 2, r.top() + 4, self.ICON, self.ICON)
        # 이어지는 선은 앞 단계를 마쳤으면 파랑이다. 반씩 그려서 옆 칸의 선과 만난다.
        gap, y = self.ICON / 2 + 8, icon.center().y()
        before = index.siblingAtRow(index.row() - 1)
        for there, passed, x1, x2 in (
                (before.isValid(), before.data(STATE_ROLE) in ("done", "skipped"), r.left(), icon.center().x() - gap),
                (index.siblingAtRow(index.row() + 1).isValid(), state in ("done", "skipped"), icon.center().x() + gap, r.right() + 1)):
            if there:
                painter.setPen(QPen(QColor(tk["accent" if passed else "rule"]), 2, Qt.SolidLine, Qt.FlatCap))
                painter.drawLine(QPointF(x1, y), QPointF(x2, y))
        if state in ("done", "failed", "skipped"):
            paint_step_icon(painter, icon, state)
        else:
            active = state in ("running", "next")
            if state == "running":
                ring = QColor(tk["accent"])
                ring.setAlphaF(0.12 + 0.22 * self.level)
                painter.setPen(Qt.NoPen)
                painter.setBrush(ring)
                painter.drawEllipse(icon.adjusted(-4, -4, 4, 4))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(tk["accent" if active else "sunken"]))
            painter.drawEllipse(icon)
            painter.setPen(QColor(tk["on_accent" if active else "muted"]))
            painter.setFont(ui_font(SIZE_SMALL, QFont.Bold))
            painter.drawText(icon, Qt.AlignCenter, str(index.data(NUMBER_ROLE) or ""))
        painter.setFont(ui_font(SIZE_SMALL, QFont.Bold if current else QFont.Medium))
        painter.setPen(QColor(tk["ink"] if current else tk["muted"]))
        text = QRectF(r.left() + 3, icon.bottom() + 7, r.width() - 6, r.bottom() - icon.bottom() - 7)
        painter.drawText(text, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, core.step_title(index.data(STEP_ROLE)))
        painter.restore()


class StepStrip(QListWidget):
    """설치 단계를 가로로 늘어놓은 줄. 폭을 단계 수로 똑같이 나눈다."""

    def __init__(self, steps):
        super().__init__()
        self.setObjectName("steps")
        self.setItemDelegate(StepDelegate(self))
        self.setFlow(QListWidget.LeftToRight)
        self.setWrapping(False)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFixedHeight(StepDelegate.HEIGHT)
        for number, step in enumerate(steps, 1):
            item = QListWidgetItem()
            item.setData(STEP_ROLE, step)
            item.setData(NUMBER_ROLE, number)
            self.addItem(item)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width() // max(self.count(), 1)
        for i in range(self.count()):
            self.item(i).setSizeHint(QSize(width, StepDelegate.HEIGHT))


class TabButton(QPushButton):
    """위쪽 탭(TDS의 Tab, 켜고 끄는 버튼). 켜지면 진한 글자 아래에 굵은 밑줄이 붙는다. count가 있으면 글자 뒤에 작은 숫자를 쓴다."""

    PAD, HEIGHT = 12, 60

    def __init__(self):
        super().__init__()
        self.count = 0
        self.setObjectName("tab")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def set_count(self, count):
        self.count = count
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        width = QFontMetrics(ui_font(SIZE_LEAD, QFont.Bold)).horizontalAdvance(self.text())  # 켜져도 폭이 바뀌지 않게
        if self.count:
            width += 6 + QFontMetrics(ui_font(SIZE_SMALL, QFont.Bold)).horizontalAdvance(str(self.count))
        return QSize(width + 2 * self.PAD, self.HEIGHT)

    minimumSizeHint = sizeHint

    def paintEvent(self, event):
        tk = TOKENS
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        on, enabled = self.isChecked(), self.isEnabled()
        if self.hasFocus():
            p.setPen(QPen(QColor(tk["accent"]), 2))
            p.drawRoundedRect(r.adjusted(2, 11, -2, -11), 10, 10)
        p.setFont(ui_font(SIZE_LEAD, QFont.Bold if on else QFont.DemiBold))
        p.setPen(QColor(tk["faint"] if not enabled else tk["ink"] if on or self.underMouse() else tk["muted"]))
        p.drawText(r.adjusted(self.PAD, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, self.text())
        if self.count:
            p.setFont(ui_font(SIZE_SMALL, QFont.Bold))
            p.setPen(QColor(tk["faint"] if not enabled else tk["accent_ink"]))
            p.drawText(r.adjusted(0, 0, -self.PAD, 0), Qt.AlignRight | Qt.AlignVCenter, str(self.count))
        if on:
            p.fillRect(QRectF(self.PAD, r.bottom() - 2, r.width() - 2 * self.PAD, 3), QColor(tk["ink"]))
        p.end()


class AboutPanel(QWidget):
    """이 단계에서 하는 일: 줄마다 작은 점과 글. 기록을 접었을 때 그 자리에 보인다."""

    def __init__(self):
        super().__init__()
        self.lines = []
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(12)
        self.lay.addStretch(1)

    def set_lines(self, text):
        for label in self.lines:
            label.setParent(None)
            label.deleteLater()
        self.lines = []
        for line in text.splitlines():
            label = QLabel(line, self)
            label.setObjectName("aboutLine")
            label.setWordWrap(True)
            label.setContentsMargins(20, 0, 0, 0)
            self.lay.insertWidget(len(self.lines), label)
            self.lines.append(label)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(TOKENS["edge"]))
        for label in self.lines:
            p.drawEllipse(QPointF(5, label.geometry().top() + label.fontMetrics().height() / 2), 2.5, 2.5)
        p.end()


class NoticePanel(QFrame):
    """'지금 할 일' 패널: 옅은 주황 바탕에 작은 제목과 큰 글. 무엇을 움직일지는 옆의 단말 그림이 함께 보여 준다."""

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 20)
        lay.setSpacing(6)
        self.title = named_label("noticeTitle")
        lay.addWidget(self.title)
        self.text = wrap_label("", "noticeText")
        self.text.setFont(ui_font(SIZE_LEAD, QFont.DemiBold))
        lay.addWidget(self.text)

    def set_text(self, text):
        set_linked_text(self.text, text)
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        """줄이 바뀐 글이 잘리지 않게 한다. 창이 낮으면 Qt가 줄바꿈 라벨의 높이를 줄여 버린다."""
        sides = self.layout().contentsMargins()
        height = self.text.heightForWidth(max(self.width() - sides.left() - sides.right(), 1))
        if height < 0:  # 아직 글이 없다
            return
        self.text.setMinimumHeight(height)
        self.setMinimumHeight(sides.top() + self.title.sizeHint().height() + self.layout().spacing() + height + sides.bottom())

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), 18, 18)
        p.fillPath(shape, QColor(TOKENS["amber_soft"]))
        p.end()
