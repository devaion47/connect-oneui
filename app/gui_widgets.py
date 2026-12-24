"""창의 작은 부품: 임시 폴더 경로 링크, 줄바꿈 라벨, 기록 칸, 버튼, 드롭다운, 단계 목록 그리기, 'ROM 빌드' 메뉴,
'지금 할 일' 패널."""
import html
import os
import re
import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPainterPath, QPen, QTextCharFormat
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QLabel, QPlainTextEdit, QProgressBar, QPushButton, QSizePolicy,
    QStyledItemDelegate, QVBoxLayout,
)

from . import core
from .gui_theme import SIZE_BODY, SIZE_LEAD, SIZE_SMALL, TOKENS, paint_alert, paint_step_icon, ui_font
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
    """단계 한 줄: 상태 아이콘, 번호, 제목. 설명은 툴팁으로만 보인다. 고르는 목록이 아니라 선택·호버 표시가 없다.
    지금 단계는 연파랑 알약 바탕에 파란색 굵은 제목이다('ROM 빌드' 메뉴를 보는 동안(menu)은 알약을 그리지 않는다).
    색만으로 상태를 알리지 않도록 아이콘 모양과 제목 굵기를 다르게 하고, 실패·건너뜀은 글자도 쓴다."""

    HEIGHT = 54  # 한 줄 높이. 알약은 PILL 높이로 가운데에 그린다.
    PILL = 46
    ICON = 20  # 상태 아이콘 지름

    def __init__(self, parent=None):
        super().__init__(parent)
        self.level = 1.0  # 진행 중 LED의 밝기(0~1). 창의 타이머가 바꾼다.
        self.menu = False  # 'ROM 빌드' 메뉴를 보는 중

    def sizeHint(self, option, index):
        return QSize(max(option.rect.width(), 160), self.HEIGHT)

    def paint(self, painter, option, index):
        tk = TOKENS
        state = index.data(STATE_ROLE) or "pending"
        current = bool(index.data(CURRENT_ROLE)) and not self.menu
        step = index.data(STEP_ROLE)
        number = index.data(NUMBER_ROLE) or 0

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        pad = (self.HEIGHT - self.PILL) / 2
        r = QRectF(option.rect).adjusted(0, pad, 0, -pad)
        if current:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(tk["accent_soft"]))
            painter.drawRoundedRect(r, 12, 12)
        icon = QRectF(r.left() + 10, r.center().y() - self.ICON / 2, self.ICON, self.ICON)
        paint_step_icon(painter, icon, state, self.level if state == "running" else 1.0)

        painter.setFont(ui_font(SIZE_SMALL, QFont.Bold if current else QFont.Normal))
        painter.setPen(QColor(tk["accent_ink"] if current else tk["muted"]))
        num = QRectF(icon.right() + 12, r.top(), 14, r.height())
        painter.drawText(num, Qt.AlignRight | Qt.AlignVCenter, str(number))

        # 진행·다음 단계는 알약과 파란색 아이콘으로 알리므로, 상태 글자는 실패와 건너뜀에만 쓴다.
        right = r.right() - 12
        word = state_label(state) if state in ("failed", "skipped") else ""
        if word:
            painter.setFont(ui_font(SIZE_SMALL))
            painter.setPen(QColor(tk["muted"]))
            w = painter.fontMetrics().horizontalAdvance(word)
            painter.drawText(QRectF(right - w, r.top(), w, r.height()), Qt.AlignRight | Qt.AlignVCenter, word)
            right -= w + 8

        left = num.right() + 12
        width = max(right - left, 10)
        painter.setFont(ui_font(SIZE_BODY, QFont.Bold if current else QFont.Medium))
        color = tk["accent_ink"] if current else tk["ink"] if state in ("done", "running", "failed") else tk["muted"]
        painter.setPen(QColor(color))
        title = painter.fontMetrics().elidedText(core.step_title(step), Qt.ElideRight, int(width))
        painter.drawText(QRectF(left, r.top(), width, r.height()), Qt.AlignLeft | Qt.AlignVCenter, title)
        painter.restore()


class RailMenu(QPushButton):
    """레일 맨 아래의 'ROM 빌드' 메뉴(켜고 끄는 버튼). 왼쪽 목록 표시, 글자, 오른쪽에 만든 빌드 수 배지.
    켜져 있으면 연파랑 알약에 파란색 글자다. 테마가 바뀌어도 맞도록 직접 그린다."""

    def __init__(self, text=""):
        super().__init__(text)
        self.setObjectName("railMenu")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(46)
        self.count = 0

    def set_count(self, count):
        self.count = count
        self.update()

    def paintEvent(self, event):
        tk = TOKENS
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        on, enabled = self.isChecked(), self.isEnabled()
        if on or (enabled and self.underMouse()):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(tk["accent_soft" if on else "hover"]))
            p.drawRoundedRect(r, 12, 12)
        if self.hasFocus():
            p.setPen(QPen(QColor(tk["accent"]), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 11, 11)
        color = QColor(tk["faint"] if not enabled else tk["accent_ink"] if on else tk["muted"])
        # 목록 표시: 둥근 네모 안에 가로줄 셋
        g = QRectF(10.75, r.center().y() - 8.25, 16.5, 16.5)
        p.setPen(QPen(color, 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(g, 4.5, 4.5)
        for dy in (-4, 0, 4):
            y = g.center().y() + dy
            p.drawLine(QPointF(g.left() + 4, y), QPointF(g.right() - 4, y))
        # 배지
        right = r.right() - 10
        if self.count or on:
            p.setFont(ui_font(SIZE_SMALL, QFont.Bold))
            text = str(self.count)
            w = max(p.fontMetrics().horizontalAdvance(text) + 16, 22)
            badge = QRectF(right - w, r.center().y() - 10, w, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(tk["panel" if on else "sunken"]))
            p.drawRoundedRect(badge, 10, 10)
            p.setPen(QColor(tk["accent_ink"] if on and enabled else tk["muted"]))
            p.drawText(badge, Qt.AlignCenter, text)
            right = badge.left() - 8
        p.setFont(ui_font(SIZE_BODY, QFont.Bold if on else QFont.Medium))
        p.setPen(color if on or not enabled else QColor(tk["muted"]))
        left = g.right() + 12
        p.drawText(QRectF(left, r.top(), right - left, r.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.text(), Qt.ElideRight, int(right - left)))
        p.end()


class NoticePanel(QFrame):
    """'지금 할 일' 패널. 연한 앰버 바탕(16px 모서리)에 왼쪽 위 경고 아이콘, 작은 제목, 본문을 둔다.
    아이콘은 테마가 바뀌어도 맞도록 직접 그리고, 제목 줄의 세로 가운데에 맞춘다."""

    ICON, PAD, GAP = 20, 16, 12

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(self.PAD + self.ICON + self.GAP, 14, 18, 16)
        lay.setSpacing(3)
        self.title = named_label("noticeTitle")
        lay.addWidget(self.title)
        self.text = wrap_label("", "noticeText")
        self.text.setFont(ui_font(SIZE_LEAD))
        lay.addWidget(self.text)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), 16, 16)
        p.fillPath(shape, QColor(TOKENS["amber_soft"]))
        y = self.title.geometry().center().y() - self.ICON / 2
        p.translate(self.PAD, y)
        paint_alert(p, self.ICON, "amber", "on_accent")
        p.end()
