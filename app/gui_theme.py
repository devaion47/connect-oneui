"""창의 테마: 색 토큰(THEMES, TOKENS), 글꼴, 스타일시트·팔레트, 앱 표시와 아이콘 그리기.

모양은 Fusion 스타일 위에 THEMES의 색 토큰으로 만든 스타일시트를 얹는다. 그래서 macOS와 Windows에서 같게
보인다. OS의 색상 모드(다크·라이트)를 따르고, NPAY_THEME=dark|light로 정할 수도 있다.
TOKENS는 apply_theme()이 그 자리에서 내용만 바꾼다. 다른 모듈은 이 dict를 그대로 가져다 쓰고 다시 대입하지 않는다.
"""
import os
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QStyleFactory

# 색 토큰. 컴포넌트는 hex를 직접 쓰지 않고 이 이름만 쓴다. 토스 디자인 시스템(TDS)의 방식을 따른다: 흰 바탕, 선 대신 옅은 회색 면,
# 파랑 하나로 강조, 크고 굵은 제목, 크게 둥근 모서리. 토스의 로고와 전용 글꼴은 쓰지 않는다. 주황은 '지금 할 일', 빨강은 멈춤·위험·실패에만 쓴다.
# 글자 대비는 바탕 위 4.5:1 이상이다. 그래서 글자에는 면보다 진한 accent_ink·red_ink를 쓴다. 파란 버튼의 흰 글자만 TDS의 색을 그대로 따른다(3.7:1, 굵은 글자).
THEMES = {
    "light": {
        "bench": "#FFFFFF", "rail": "#F9FAFB", "panel": "#FFFFFF", "well": "#F9FAFB", "sunken": "#F2F4F6",
        "ink": "#191F28", "muted": "#5F6B7A", "faint": "#B0B8C1",
        "rule": "#E5E8EB", "edge": "#8B95A1", "hover": "#E5E8EB", "raised": "#FFFFFF",
        "accent": "#3182F6", "accent_hover": "#2272EB", "accent_pressed": "#1B64DA", "on_accent": "#FFFFFF",
        "accent_ink": "#1B64DA", "accent_ring": "#1957C2", "accent_soft": "#E8F3FF", "accent_line": "#90C2FF", "selection": "#C9E2FF",
        "amber": "#FE9800", "amber_soft": "#FFF3E0", "amber_ink": "#A64500",
        "red": "#E42939", "red_ink": "#D22030", "red_soft": "#FFEEEE", "on_red": "#FFFFFF",
    },
    "dark": {
        "bench": "#17171C", "rail": "#101013", "panel": "#202027", "well": "#101013", "sunken": "#2C2C35",
        "ink": "#ECECEE", "muted": "#A6A6AE", "faint": "#62626D",
        "rule": "#2C2C35", "edge": "#7E7E87", "hover": "#3C3C47", "raised": "#4D4D59",
        "accent": "#3485FA", "accent_hover": "#4593FC", "accent_pressed": "#2272EB", "on_accent": "#FFFFFF",
        "accent_ink": "#64A8FF", "accent_ring": "#C9E2FF", "accent_soft": "#1C2B42", "accent_line": "#2F5B99", "selection": "#26466F",
        "amber": "#FFA927", "amber_soft": "#33281A", "amber_ink": "#FFC259",
        "red": "#E42939", "red_ink": "#FB8890", "red_soft": "#3C2020", "on_red": "#FFFFFF",
    },
}
TOKENS = dict(THEMES["light"])  # apply_theme()가 고른 토큰으로 내용만 바꾼다. 다시 대입하지 않는다.


# ------------------------------------------------------------------ 글꼴

_FAMILIES = {}
FONT = Path(__file__).with_name("fonts") / "PretendardVariable.ttf"  # OFL 1.1(app/fonts/OFL.txt). 고치지 않고 그대로 넣는다


def families(*candidates):
    """설치된 글꼴만 남긴다. 없는 이름을 넘기면 Qt가 글꼴 목록 전체를 다시 훑느라 느려진다."""
    if candidates not in _FAMILIES:
        installed = set(QFontDatabase.families())
        _FAMILIES[candidates] = [f for f in candidates if f in installed]
    return _FAMILIES[candidates]


# 글자 크기 배율. 이 다섯 값만 쓴다.
SIZE_SMALL, SIZE_BODY, SIZE_LEAD, SIZE_HEAD, SIZE_HERO = 13, 15, 17, 22, 28


def load_font():
    """함께 넣은 글꼴을 이 프로그램에만 등록한다. 한 번만 하면 되고, 등록하면 찾아 둔 글꼴 이름은 다시 찾는다."""
    if "Pretendard Variable" not in QFontDatabase.families() and QFontDatabase.addApplicationFont(str(FONT)) >= 0:
        _FAMILIES.clear()


def ui_font(pixel=SIZE_BODY, weight=QFont.Normal):
    """Pretendard. 읽지 못하면 운영체제의 산세리프를 쓴다."""
    font = QFont()
    found = families("Pretendard Variable", "Pretendard", ".AppleSystemUIFont", "Segoe UI", "Apple SD Gothic Neo", "Malgun Gothic",
                     "Noto Sans CJK KR", "Noto Sans KR")
    if found:
        font.setFamilies(found)
    font.setPixelSize(pixel)
    font.setWeight(weight)
    return font


def detect_scheme():
    """OS의 색상 모드를 따른다. 라이트가 기본이고, OS가 다크라고 할 때만 다크를 쓴다."""
    forced = os.environ.get("NPAY_THEME", "").lower()
    if forced in THEMES:
        return forced
    try:
        if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark:
            return "dark"
    except AttributeError:  # Qt 6.5 이전
        pass
    return "light"


def motion_allowed():
    """진행 중 LED의 깜빡임. OS의 '동작 줄이기'나 NPAY_MOTION=off면 끈다."""
    if os.environ.get("NPAY_MOTION", "").lower() in ("off", "0", "no"):
        return False
    try:
        hints = QGuiApplication.styleHints()  # 이름에 묶어 두어야 accessibility()가 먼저 지워지지 않는다
        return hints.accessibility().motionPreference() != Qt.MotionPreference.ReducedMotion
    except (AttributeError, RuntimeError):  # Qt 6.10 이전
        return True


def stylesheet(tk):
    # 간격은 4의 배수. 모서리: 조작 요소 12px, 카드·기록 16px. 카드와 입력 칸은 선 없이 옅은 면으로 나눈다.
    # 포커스 테두리가 생겨도 크기가 바뀌지 않게 버튼과 입력 칸은 늘 2px 테두리(평소에는 투명)를 둔다.
    return f"""
QMainWindow {{ background: {tk['bench']}; }}
QDialog {{ background: {tk['panel']}; }}
QWidget {{ color: {tk['ink']}; }}
QToolTip {{ background: {tk['panel']}; color: {tk['ink']}; border: 1px solid {tk['edge']}; padding: 6px 8px; }}
QLabel#brand {{ font-size: {SIZE_BODY + 1}px; font-weight: 700; }}
QLabel#brandSub {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; }}
QLabel#startTitle {{ font-size: {SIZE_HERO}px; font-weight: 700; }}
QLabel#startLead {{ color: {tk['muted']}; font-size: {SIZE_LEAD}px; }}
QLabel#fieldLabel {{ font-weight: 700; color: {tk['ink']}; }}
QLabel#stepIndex {{ background: {tk['accent_soft']}; color: {tk['accent_ink']}; font-size: {SIZE_SMALL + 1}px; font-weight: 700;
    border-radius: 8px; padding: 4px 9px; }}
QLabel#stepTitle {{ font-size: {SIZE_HEAD + 2}px; font-weight: 700; }}
QLabel#stepSub {{ color: {tk['muted']}; }}
QLabel#eta {{ color: {tk['muted']}; font-size: {SIZE_SMALL + 1}px; font-weight: 600; }}
QLabel#sectionLabel {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; font-weight: 700; }}
QLabel#muted, QLabel#help, QLabel#hint {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; }}
QLabel#question {{ font-size: {SIZE_LEAD + 3}px; font-weight: 700; }}
QLabel#field {{ font-weight: 600; }}
QLabel#taskLabel {{ font-size: {SIZE_BODY + 1}px; font-weight: 700; }}
QLabel#noticeTitle {{ color: {tk['amber_ink']}; font-size: {SIZE_SMALL}px; font-weight: 700; }}
QLabel#taskInfo, QLabel#overallInfo {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; }}
QLabel#message {{ font-size: {SIZE_BODY}px; }}
QLabel#messageDanger {{ font-size: {SIZE_BODY}px; color: {tk['red_ink']}; font-weight: 600; }}
QLabel#danger {{ color: {tk['red_ink']}; }}
QLabel#badge {{ background: {tk['sunken']}; color: {tk['muted']}; font-size: {SIZE_SMALL}px; font-weight: 700;
    border-radius: 9px; padding: 1px 8px; }}
QLabel#tag {{ background: {tk['accent_soft']}; color: {tk['accent_ink']}; font-size: 12px; font-weight: 700; border-radius: 6px;
    padding: 2px 7px; }}
QLabel#tagGray {{ background: {tk['sunken']}; color: {tk['muted']}; font-size: 12px; font-weight: 700; border-radius: 6px;
    padding: 2px 7px; }}
QLabel#buildName {{ font-weight: 700; }}
QLabel#buildMeta {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; }}

QFrame#rail {{ background: {tk['rail']}; border: none; }}
QLabel#railLabel {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; }}
QFrame#panel {{ background: {tk['panel']}; border: 1px solid {tk['rule']}; }}
QFrame#taskCard, QFrame#buildCard {{ background: {tk['sunken']}; border: none; border-radius: 16px; }}
QFrame#buildCard QPushButton {{ background: {tk['raised']}; }}
QFrame#buildCard QPushButton:hover {{ background: {tk['hover']}; }}
QFrame#taskCard QLabel, QFrame#buildCard QLabel#buildName, QFrame#buildCard QLabel#buildMeta {{ background: transparent; }}
QFrame#rule {{ background: {tk['rule']}; border: none; }}
QScrollArea#builds {{ background: transparent; border: none; }}
QWidget#buildsInner {{ background: transparent; }}

QProgressBar {{ background: {tk['hover']}; border: none; border-radius: 3px; }}
QProgressBar::chunk {{ background: {tk['accent']}; border-radius: 3px; }}
QLabel#workInfo {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; }}

QPlainTextEdit#log {{ background: {tk['well']}; color: {tk['ink']}; border: 2px solid transparent;
    border-radius: 16px; padding: 12px 14px; selection-background-color: {tk['selection']}; selection-color: {tk['ink']}; }}

QListWidget#steps {{ background: transparent; border: none; outline: none; }}
QListWidget#multi {{ background: {tk['panel']}; border: 1px solid {tk['rule']}; border-radius: 12px;
    padding: 4px; outline: none; }}
QListWidget#multi:focus {{ border: 2px solid {tk['accent']}; padding: 3px; }}

QPushButton {{ background: {tk['sunken']}; color: {tk['ink']}; border: 2px solid transparent;
    border-radius: 12px; padding: 0 18px; min-height: 40px; font-weight: 600; }}
QPushButton:hover {{ background: {tk['hover']}; }}
QPushButton:pressed {{ background: {tk['rule']}; }}
QPushButton:focus {{ border-color: {tk['accent']}; }}
QPushButton:disabled {{ color: {tk['faint']}; background: {tk['sunken']}; }}
QPushButton#primary {{ background: {tk['accent']}; color: {tk['on_accent']}; font-weight: 700; }}
QPushButton#primary:hover {{ background: {tk['accent_hover']}; }}
QPushButton#primary:pressed {{ background: {tk['accent_pressed']}; }}
QPushButton#primary:focus {{ border-color: {tk['accent_ring']}; }}
QPushButton#primary:disabled {{ background: {tk['sunken']}; color: {tk['faint']}; }}
QPushButton#danger {{ background: {tk['red_soft']}; color: {tk['red_ink']}; font-weight: 700; }}
QPushButton#danger:hover {{ background: {tk['red_soft']}; border-color: {tk['red_soft']}; }}
QPushButton#danger:focus {{ border-color: {tk['red']}; }}
QPushButton#danger:disabled {{ color: {tk['faint']}; background: transparent; }}
QPushButton#dangerSolid {{ background: {tk['red']}; color: {tk['on_red']}; font-weight: 700; }}
QPushButton#dangerSolid:focus {{ border-color: {tk['ink']}; }}
QPushButton#ghostDanger {{ background: transparent; color: {tk['red_ink']}; }}
QPushButton#ghostDanger:hover {{ background: {tk['red_soft']}; }}
QPushButton#ghostDanger:disabled {{ color: {tk['faint']}; background: transparent; }}
QPushButton#railMenu {{ background: transparent; color: {tk['muted']}; text-align: left; padding: 0 10px; min-height: 40px;
    font-weight: 500; }}
QPushButton#railMenu:hover {{ background: {tk['hover']}; }}
QPushButton#railMenu:checked {{ background: {tk['accent_soft']}; color: {tk['accent_ink']}; font-weight: 700; }}
QFrame#segmented {{ background: {tk['sunken']}; border: none; border-radius: 12px; }}
QPushButton#segment {{ background: transparent; min-height: 30px; padding: 0 12px; border-radius: 9px; font-weight: 600;
    color: {tk['muted']}; }}
QPushButton#segment:hover {{ color: {tk['ink']}; }}
QPushButton#segment:checked {{ background: {tk['raised']}; color: {tk['ink']}; font-weight: 700; }}
QPushButton#segment:focus {{ border: 2px solid {tk['accent']}; }}

QLineEdit {{ background: {tk['sunken']}; color: {tk['ink']}; border: 2px solid transparent;
    border-radius: 12px; padding: 0 12px; min-height: 42px; selection-background-color: {tk['selection']};
    selection-color: {tk['ink']}; }}
QLineEdit:focus {{ border-color: {tk['accent']}; background: {tk['bench']}; }}
QLineEdit:disabled {{ color: {tk['muted']}; }}

QComboBox {{ background: {tk['sunken']}; color: {tk['ink']}; border: 2px solid transparent;
    border-radius: 12px; padding: 0 36px 0 12px; min-height: 42px; }}
QComboBox:focus, QComboBox:on {{ border-color: {tk['accent']}; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 36px; border: none; }}
QComboBox::down-arrow {{ image: none; width: 0; height: 0; border: none; }}
QComboBox QAbstractItemView {{ background: {tk['panel']}; color: {tk['ink']}; border: 1px solid {tk['edge']};
    padding: 4px; selection-background-color: {tk['selection']}; selection-color: {tk['ink']}; outline: 0; }}
QComboBox QAbstractItemView::item {{ min-height: 32px; padding: 0 8px; }}
QComboBox QAbstractItemView::item:hover {{ background: {tk['hover']}; }}

QFrame#choice, QFrame#mode {{ background: {tk['sunken']}; border: 2px solid transparent; border-radius: 16px; }}
QFrame#choice:hover, QFrame#mode:hover {{ background: {tk['hover']}; }}
QFrame#choice[checked="true"], QFrame#mode[checked="true"] {{ background: {tk['accent_soft']}; border-color: {tk['accent_line']}; }}
QFrame#choice[focused="true"], QFrame#mode[focused="true"] {{ border-color: {tk['accent']}; }}
QFrame#choice QLabel, QFrame#mode QLabel {{ background: transparent; border: none; }}
QLabel#choiceMeta {{ color: {tk['muted']}; font-size: {SIZE_SMALL}px; }}
QLabel#choiceTitle {{ font-weight: 700; }}
QRadioButton {{ background: transparent; spacing: 0; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 9px; border: 2px solid {tk['edge']};
    background: {tk['panel']}; }}
QRadioButton::indicator:checked {{ width: 8px; height: 8px; border: 5px solid {tk['accent']}; background: {tk['panel']}; }}
QCheckBox {{ spacing: 10px; min-height: 38px; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {tk['faint']}; border-radius: 3px; min-height: 32px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {tk['faint']}; border-radius: 3px; min-width: 32px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""


def palette(tk):
    p = QPalette()
    for role, key in [(QPalette.Window, "bench"), (QPalette.WindowText, "ink"), (QPalette.Base, "panel"),
                      (QPalette.AlternateBase, "well"), (QPalette.Text, "ink"), (QPalette.Button, "panel"),
                      (QPalette.ButtonText, "ink"), (QPalette.ToolTipBase, "panel"), (QPalette.ToolTipText, "ink"),
                      (QPalette.Highlight, "selection"), (QPalette.HighlightedText, "ink"),
                      (QPalette.PlaceholderText, "muted"), (QPalette.Link, "accent_ink"), (QPalette.Mid, "rule"),
                      (QPalette.Dark, "edge")]:
        p.setColor(role, QColor(tk[key]))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(tk["faint"]))
    return p


def apply_theme(app, scheme=None):
    scheme = scheme or detect_scheme()
    TOKENS.clear()
    TOKENS.update(THEMES[scheme])
    load_font()
    app.setStyle(QStyleFactory.create("Fusion"))
    app.setFont(ui_font())
    app.setPalette(palette(TOKENS))
    app.setStyleSheet(stylesheet(TOKENS))
    app.setProperty("npay_theme", scheme)
    return scheme


def theme():
    return TOKENS


# 앱 표시: Npay Connect 단말을 줄인 모양. 세로 몸체, 왼쪽 큰 화면과 위쪽 카메라 두 개, 오른쪽 레일의
# 긴 MSR 홈(파랑)과 그 아래 IC 카드 슬롯(초록), 아래쪽 가운데 홈. 홈 색은 카드 리더 LED(MSR 파랑, IC 초록)를 따른다.
MARK_COLORS = {"body": THEMES["light"]["accent"], "device": "#4A4F57", "screen": "#15171B",
               "camera": "#3A3F47", "msr": "#6E8CFF", "ic": "#2FC07A", "groove": "#2A2E34"}


def paint_app_mark(painter, size):
    """앱 표시. 외부 그림 파일 없이 그리고, 테마와 상관없이 같은 색이다. 작은 크기에서는 디테일을 뺀다."""
    s = float(size)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(MARK_COLORS["body"]))
    painter.drawRoundedRect(QRectF(0, 0, s, s), s * 0.22, s * 0.22)
    # 단말 몸체: 세로로 긴 둥근 사각형
    body = QRectF(s * 0.22, s * 0.12, s * 0.56, s * 0.76)
    painter.setBrush(QColor(MARK_COLORS["device"]))
    painter.drawRoundedRect(body, s * 0.07, s * 0.07)
    # 화면: 몸체 왼쪽의 대부분
    screen = QRectF(body.left() + s * 0.035, body.top() + s * 0.035, body.width() * 0.70, body.height() - s * 0.10)
    painter.setBrush(QColor(MARK_COLORS["screen"]))
    painter.drawRoundedRect(screen, s * 0.035, s * 0.035)
    # 오른쪽 레일: 위에서 내려오는 긴 MSR 홈과 그 아래 IC 슬롯
    rail_x = (screen.right() + body.right()) / 2
    groove = max(1.0, s * 0.035)
    painter.setPen(QPen(QColor(MARK_COLORS["msr"]), groove, Qt.SolidLine, Qt.FlatCap))
    painter.drawLine(QPointF(rail_x, body.top()), QPointF(rail_x, body.top() + body.height() * 0.48))
    if size >= 24:
        painter.setPen(QPen(QColor(MARK_COLORS["ic"]), groove, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(rail_x, body.top() + body.height() * 0.62),
                         QPointF(rail_x, body.top() + body.height() * 0.82))
    if size >= 32:  # 화면 위쪽 카메라 두 개
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(MARK_COLORS["camera"]))
        r = s * 0.018
        y = screen.top() + s * 0.045
        for fx in (0.38, 0.62):
            painter.drawEllipse(QPointF(screen.left() + screen.width() * fx, y), r, r)
    if size >= 48:  # 아래쪽 가운데 홈
        painter.setPen(QPen(QColor(MARK_COLORS["groove"]), s * 0.012, Qt.SolidLine, Qt.RoundCap))
        y = body.bottom() - s * 0.03
        painter.drawLine(QPointF(screen.center().x() - s * 0.04, y), QPointF(screen.center().x() + s * 0.04, y))


def app_pixmap(size, ratio=1.0):
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.scale(ratio, ratio)
    paint_app_mark(painter, size)
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


def app_icon():
    """창·작업 표시줄 아이콘."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(app_pixmap(size))
    return icon


def paint_alert(painter, s, fill, mark):
    """둥근 경고 표시(!). fill은 원, mark는 느낌표의 색 토큰 이름이다. '지금 할 일'과 경고 대화상자가 쓴다."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(TOKENS[fill]))
    painter.drawEllipse(QRectF(0, 0, s, s))
    painter.setPen(QPen(QColor(TOKENS[mark]), s * 0.11, Qt.SolidLine, Qt.RoundCap))
    painter.drawLine(QPointF(s / 2, s * 0.27), QPointF(s / 2, s * 0.54))
    painter.drawPoint(QPointF(s / 2, s * 0.73))
    painter.restore()


def paint_message_icon(painter, s, kind):
    """알림 대화상자의 아이콘. info 파랑 체크 원, question 파랑 물음표 원, warning 앰버 원,
    danger 연빨강 원에 빨간 느낌표."""
    if kind in ("warning", "danger"):
        paint_alert(painter, s, *(("amber", "on_accent") if kind == "warning" else ("red_soft", "red_ink")))
        return
    if kind == "info":
        paint_step_icon(painter, QRectF(0, 0, s, s), "done")
        return
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(TOKENS["accent"]))
    painter.drawEllipse(QRectF(0, 0, s, s))
    painter.setPen(QColor(TOKENS["on_accent"]))
    painter.setFont(ui_font(int(s * 0.68), QFont.Bold))
    painter.drawText(QRectF(0, 0, s, s), Qt.AlignCenter, "?")
    painter.restore()


def message_pixmap(size, kind, ratio=1.0):
    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.scale(ratio, ratio)
    paint_message_icon(painter, float(size), kind)
    painter.end()
    pixmap.setDevicePixelRatio(ratio)
    return pixmap

# ------------------------------------------------------------------ 상태 아이콘

def paint_step_icon(painter, rect, state, level=1.0):
    """단계 상태 아이콘(원). 완료 파랑 체크, 진행 파랑 테두리와 깜빡이는 점, 다음 파랑 테두리,
    실패 빨간 X, 건너뜀 회색 대시, 대기 회색 테두리. 색만이 아니라 모양으로도 상태가 갈린다."""
    tk = TOKENS
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    c = rect.center()
    radius = rect.width() / 2
    ring = rect.adjusted(1, 1, -1, -1)
    mark = QPen(QColor(tk["on_accent"]), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    if state in ("done", "failed"):
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(tk["accent" if state == "done" else "red"]))
        painter.drawEllipse(rect)
        painter.setPen(mark)
        if state == "done":
            path = QPainterPath(QPointF(c.x() - radius * 0.42, c.y() + radius * 0.02))
            path.lineTo(QPointF(c.x() - radius * 0.1, c.y() + radius * 0.34))
            path.lineTo(QPointF(c.x() + radius * 0.45, c.y() - radius * 0.32))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)
        else:
            d = radius * 0.36
            painter.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
            painter.drawLine(QPointF(c.x() - d, c.y() + d), QPointF(c.x() + d, c.y() - d))
    elif state in ("running", "next"):
        painter.setPen(QPen(QColor(tk["accent"]), 2.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(ring)
        if state == "running":
            dot = QColor(tk["accent"])
            dot.setAlphaF(0.35 + 0.65 * level)
            painter.setPen(Qt.NoPen)
            painter.setBrush(dot)
            painter.drawEllipse(c, radius * 0.42, radius * 0.42)
    elif state == "skipped":
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(tk["rule"]))
        painter.drawEllipse(rect)
        painter.setPen(QPen(QColor(tk["muted"]), 2.0, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(c.x() - radius * 0.4, c.y()), QPointF(c.x() + radius * 0.4, c.y()))
    else:  # 대기
        painter.setPen(QPen(QColor(tk["edge"]), 1.5))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(ring)
    painter.restore()
