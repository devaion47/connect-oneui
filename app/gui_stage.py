"""본 화면과 시작 화면 왼쪽의 단말 그림(DeviceStage). 지금 상태를 바탕색, 단말 화면, 카드 레일의 불빛, 전선으로 보여 준다.

실제 단말이 LED로 상태를 알리는 것처럼 창에서도 색은 상태를 뜻할 때만 쓴다: 파랑은 진행, 주황은 사람이 할 일, 초록은 완료,
빨강은 실패다. 색만으로 알리지 않도록 단말 화면의 그림과 아래 글도 상태마다 다르다.
"""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget

from .gui_theme import MARK_COLORS, SIZE_LEAD, SIZE_SMALL, TOKENS, ui_font
from .gui_widgets import named_label, wrap_label

KINDS = ("idle", "run", "act", "done", "fail")
# 사람이 할 일의 안내문에 나오는 말로 움직일 전선을 고른다. 앞의 것이 먼저다.
ACTIONS = (("power", ("어댑터", "adapter")), ("usb", ("usb", "케이블", "cable")), ("file", ("zip",)))


def action_of(text):
    """안내문이 가리키는 물건: power(전원 어댑터), usb(USB 케이블), file(받을 파일). 모르면 빈 글."""
    text = text.lower()
    return next((name for name, words in ACTIONS if any(word in text for word in words)), "")


class DeviceStage(QWidget):
    """단말 그림과 그 아래 상태 글. show_state()로만 바꾼다."""

    BODY = 0.60  # 단말의 가로 / 세로

    def __init__(self):
        super().__init__()
        self.kind, self.level, self.big, self.small, self.glyph, self.action = "idle", 0.0, "", "", "", ""
        self.phase = None  # 움직임의 시각(초). 움직임을 끄면 None이고 멈춘 그림을 그린다
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 28)
        lay.setSpacing(4)
        lay.addStretch(1)
        self.title = named_label("stageTitle")
        self.title.setWordWrap(True)
        self.title.setAlignment(Qt.AlignHCenter)
        self.text = wrap_label("", "stageText")
        self.text.setAlignment(Qt.AlignHCenter)
        lay.addWidget(self.title)
        lay.addWidget(self.text)

    def show_state(self, kind, title, text="", level=0.0, big="", small="", glyph="", action=""):
        """level은 단말 화면이 차오른 높이(0~1), big과 small은 화면의 글, glyph는 글 대신 그릴 표시(check, alert, down, layers, home)다."""
        self.kind, self.level, self.big, self.small, self.glyph, self.action = kind, level, big, small, glyph, action
        self.title.setText(title)
        self.text.setText(text)
        self.text.setVisible(bool(text))
        self.setAccessibleName(" ".join(part for part in (title, text) if part))
        self.update()

    def moving(self):
        return self.kind in ("run", "act")

    def advance(self, now):
        self.phase = now
        self.update()

    def paintEvent(self, event):
        tk = TOKENS
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(tk[f"stage_{self.kind}"]))
        p.drawRoundedRect(QRectF(self.rect()), 24, 24)
        top, bottom = 36.0, self.title.geometry().top() - 18.0
        room = QRectF(0, top, self.width(), max(bottom - top, 60.0))
        cord = min(64.0, room.height() * 0.17)  # 단말 아래로 나오는 전선의 자리
        height = min(room.height() - cord, (self.width() - 96) / self.BODY)
        body = QRectF(0, 0, height * self.BODY, height)
        body.moveCenter(QPointF(self.width() / 2, room.top() + (room.height() - cord) / 2))
        self._cords(p, body, room.bottom())
        self._body(p, body)
        p.end()

    def _wave(self, seconds):
        """0~1을 오가는 부드러운 움직임. 움직임을 끄면 0이다."""
        return 0.0 if self.phase is None else 0.5 - 0.5 * math.cos(self.phase * 2 * math.pi / seconds)

    def _cords(self, p, body, floor):
        """단말 아래의 전원(왼쪽)과 USB(오른쪽) 전선. 사람이 만질 것은 빠진 모양으로 그리고 위아래로 움직인다."""
        light = QColor(TOKENS[f"led_{self.kind}"])
        plain = QColor(TOKENS["stage_cord"])
        w = body.width()
        for name, x in (("power", body.left() + w * 0.32), ("usb", body.left() + w * 0.62)):
            hot = self.kind == "act" and self.action == name
            gap = (10 + 12 * (1 - self._wave(1.8))) if hot else 0
            color = light if hot else plain
            y = body.bottom() - 2 + gap
            plug = QRectF(x - w * 0.045, y, w * 0.09, w * 0.10)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            if name == "usb":
                p.drawRoundedRect(plug.adjusted(-w * 0.015, 0, w * 0.015, 0), 3, 3)
            else:
                p.drawRoundedRect(plug, plug.width() / 2, plug.width() / 2)
            p.setPen(QPen(color, max(3.0, w * 0.022), Qt.SolidLine, Qt.FlatCap))
            p.drawLine(QPointF(x, plug.bottom() - 1), QPointF(x, floor))

    def _body(self, p, body):
        """몸체, 카메라, 화면, 오른쪽 카드 레일. 레일의 두 홈이 상태 색으로 빛난다."""
        w = body.width()
        light = QColor(TOKENS[f"led_{self.kind}"])
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#23272F"))
        p.drawRoundedRect(body, w * 0.09, w * 0.09)
        screen = QRectF(body.left() + w * 0.055, body.top() + w * 0.055, w * 0.73, body.height() - w * 0.11)
        path = QPainterPath()
        path.addRoundedRect(screen, w * 0.05, w * 0.05)
        p.fillPath(path, QColor("#0E1116"))
        p.save()
        p.setClipPath(path)
        if self.level > 0:
            water = QRectF(screen)
            water.setTop(screen.bottom() - screen.height() * min(self.level, 1.0))
            shade = QLinearGradient(water.topLeft(), water.bottomLeft())
            shade.setColorAt(0, light)
            shade.setColorAt(1, light.darker(150))
            p.fillRect(water, shade)
        self._screen(p, screen, light)
        p.restore()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(MARK_COLORS["camera"]))
        for x in (0.42, 0.58):
            p.drawEllipse(QPointF(screen.left() + screen.width() * x, screen.top() + w * 0.045), w * 0.013, w * 0.013)
        x = (screen.right() + body.right()) / 2
        glow = QColor(light)
        if self.kind == "run":
            glow.setAlphaF(1.0 if self.phase is None else 0.45 + 0.55 * self._wave(1.6))
        p.setPen(QPen(glow, w * 0.03, Qt.SolidLine, Qt.RoundCap))
        for a, b in ((0.10, 0.50), (0.64, 0.84)):
            p.drawLine(QPointF(x, body.top() + body.height() * a), QPointF(x, body.top() + body.height() * b))

    def _screen(self, p, screen, light):
        white = QColor("#FFFFFF")
        w, c = screen.width(), screen.center()
        if self.kind == "act":
            self._hand(p, c, w, light)
            return
        if self.glyph:
            self._glyph(p, c, w, light)
            return
        size = int(w * (0.42 if len(self.big) <= 2 else 0.27))
        p.setPen(white)
        p.setFont(ui_font(size, QFont.Bold))
        middle = QRectF(screen.left(), c.y() - size * 0.75, w, size * 1.3)
        p.drawText(middle, Qt.AlignCenter, self.big)
        if self.small:
            p.setFont(ui_font(max(SIZE_SMALL, int(w * 0.075)), QFont.Medium))
            p.drawText(QRectF(screen.left() + 8, middle.bottom(), w - 16, w * 0.3), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, self.small)

    def _hand(self, p, c, w, light):
        """사람이 할 일: 빠졌다 꽂히는 전선 쪽을 가리키는 화살표. 파일이면 받는 표시, 모르면 느낌표."""
        r = w * 0.2
        move = r * 0.35 * self._wave(1.8)
        p.setPen(QPen(light, w * 0.055, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if not self.action:
            p.drawLine(QPointF(c.x(), c.y() - r), QPointF(c.x(), c.y() + r * 0.25))
            p.drawPoint(QPointF(c.x(), c.y() + r * 0.95))
            return
        tip = c.y() + r * 0.8 + move
        p.drawLine(QPointF(c.x(), c.y() - r + move), QPointF(c.x(), tip))
        for dx in (-0.62, 0.62):
            p.drawLine(QPointF(c.x() + r * dx, tip - r * 0.62), QPointF(c.x(), tip))
        if self.action == "file":
            p.drawLine(QPointF(c.x() - r, c.y() + r * 1.55), QPointF(c.x() + r, c.y() + r * 1.55))

    def _glyph(self, p, c, w, light):
        r = w * 0.2
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(light if self.level <= 0 else QColor("#FFFFFF"), w * 0.055, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.glyph == "check":
            path = QPainterPath(QPointF(c.x() - r, c.y()))
            path.lineTo(QPointF(c.x() - r * 0.25, c.y() + r * 0.75))
            path.lineTo(QPointF(c.x() + r * 1.05, c.y() - r * 0.75))
            p.drawPath(path)
        elif self.glyph == "alert":
            p.drawLine(QPointF(c.x(), c.y() - r), QPointF(c.x(), c.y() + r * 0.25))
            p.drawPoint(QPointF(c.x(), c.y() + r * 0.95))
        elif self.glyph == "down":
            p.drawLine(QPointF(c.x(), c.y() - r), QPointF(c.x(), c.y() + r))
            for dx in (-0.7, 0.7):
                p.drawLine(QPointF(c.x() + r * dx, c.y() + r * 0.3), QPointF(c.x(), c.y() + r))
        elif self.glyph == "layers":
            for i, dy in enumerate((-0.75, 0.0, 0.75)):
                p.drawLine(QPointF(c.x() - r, c.y() + r * dy), QPointF(c.x() + r * (1 - 0.35 * (i == 2)), c.y() + r * dy))
        else:  # home: 새 시스템의 홈 화면. 시계와 아이콘 자리
            p.setPen(QColor("#FFFFFF"))
            p.setFont(ui_font(int(w * 0.13), QFont.Bold))
            p.drawText(QRectF(c.x() - w / 2, c.y() - w * 0.52, w, w * 0.2), Qt.AlignCenter, "One UI 9")
            p.setPen(Qt.NoPen)
            for row in range(2):
                for col in range(4):
                    dot = QColor("#FFFFFF")
                    dot.setAlphaF(0.9 if (row, col) == (0, 0) else 0.22)
                    p.setBrush(dot)
                    s = w * 0.13
                    p.drawRoundedRect(QRectF(c.x() + (col - 2) * w * 0.2 + w * 0.035, c.y() + w * (0.12 + 0.21 * row), s, s), s * 0.32, s * 0.32)
