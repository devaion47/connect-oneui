"""창의 대화상자: 알림·예/아니요(MessageDialog), 하나 고르기, 여러 개 고르기, 빌드 옵션, 경로, 한 줄 입력.
세션(app.session)으로 질문을 옮기는 describe_question과 터미널의 답을 확인하는 check_answer도 여기 있다."""
from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QRadioButton, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from .gui_theme import TOKENS, message_pixmap
from .gui_widgets import CheckBox, Combo, dialog_button, make_button, named_label, shorten_temp_paths, wrap_label
from .i18n import t


def yes_no_buttons(labels=None, danger=False):
    """예/아니요 질문의 버튼 줄. 왼쪽 '아니요', 오른쪽 '예'. 문구가 언어를 따르므로 부를 때마다 만든다.
    labels=(예, 아니요)면 그 글을 쓰고, 위험 질문(기기에 쓰기 등)의 '예'는 '진행하기'다."""
    yes, no = labels or (t("common.proceed") if danger else t("common.yes"), t("common.no"))
    return [("no", no), ("yes", yes)]


class BaseDialog(QDialog):
    def __init__(self, parent, title, width):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(28, 28, 28, 24)
        self.layout_.setSpacing(12)

    def showEvent(self, event):
        """폭이 정해진 뒤 글의 줄바꿈에 맞춰 높이를 다시 잡는다. 처음 높이는 줄바꿈을 몰라 글이 잘리거나 벌어진다."""
        super().showEvent(event)
        if self.layout().hasHeightForWidth():
            self.resize(self.width(), self.layout().totalHeightForWidth(self.width()))

    def add_ok_cancel(self, cancel_text=None):
        """아래 버튼 줄(폭을 똑같이 나눈다): 왼쪽 '멈춤'(cancel_text로 바꿀 수 있다), 오른쪽 '확인'(파랑, 기본). '확인' 버튼을 돌려준다.
        운영체제마다 순서가 바뀌지 않게 QDialogButtonBox 대신 직접 놓는다."""
        row = QHBoxLayout()
        row.setSpacing(8)
        self.cancel_button = dialog_button(make_button(cancel_text or t("common.stop")))
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        ok = dialog_button(make_button(t("common.ok"), "primary"))
        ok.setAutoDefault(False)
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        row.addWidget(self.cancel_button)
        row.addWidget(ok)
        self.layout_.addSpacing(8)
        self.layout_.addLayout(row)
        return ok


class MessageDialog(BaseDialog):
    """알림과 예/아니요 질문. 제목 줄(아이콘 + 제목), 본문, 버튼 줄. kind는 info, question, warning, danger.
    buttons는 [(이름, 문구)]이고, 누른 버튼의 이름이 choice에 남는다(Esc나 닫기는 escape 이름, 없으면 None).
    danger는 본문이 빨강이고 기본이 아닌 '예'를 빨간 외곽선으로 둔다. 기본 버튼은 파랑(primary)이다."""

    ICON = 28

    def __init__(self, parent, kind, title, text, buttons, default=None, escape=None, width=480):
        super().__init__(parent, title, width)
        self.kind, self.choice, self.escape = kind, None, escape
        head = self._add_head(parent, title)
        self.text = wrap_label(text, "messageDanger" if kind == "danger" else "message")
        self.text.setContentsMargins(self.ICON + 12, 0, 0, 0)  # 본문은 제목 글자와 줄을 맞춘다
        self.text.setVisible(bool(text))
        self.layout_.addWidget(self.text)
        self.setAccessibleName(title)
        self.setAccessibleDescription(shorten_temp_paths(text))
        self._add_choice_buttons(buttons, default or buttons[0][0])
        # 폭을 고정하고 줄바꿈 라벨의 높이를 그 폭으로 미리 잰다. 재지 않으면 Qt가 좁은 폭으로 재서 위아래가 뜬다.
        self.setFixedWidth(width)
        inner = width - self.layout_.contentsMargins().left() - self.layout_.contentsMargins().right()
        for label, room in ((self.title, inner - self.ICON - head.spacing()), (self.text, inner)):
            label.ensurePolished()
            label.setFixedHeight(label.heightForWidth(room))

    def _add_head(self, parent, title):
        """제목 줄: 종류 아이콘과 제목."""
        head = QHBoxLayout()
        head.setSpacing(12)
        self.icon = QLabel()
        ratio = parent.devicePixelRatioF() if parent is not None else 1.0
        self.icon.setPixmap(message_pixmap(self.ICON, self.kind, ratio or 1.0))
        self.icon.setFixedSize(self.ICON, self.ICON)
        head.addWidget(self.icon, 0, Qt.AlignVCenter)
        self.title = wrap_label(title, "question")
        head.addWidget(self.title, 1, Qt.AlignVCenter)
        self.layout_.addLayout(head)
        return head

    def _add_choice_buttons(self, buttons, default):
        """버튼 줄. buttons 순서대로 폭을 똑같이 나눈다(운영체제마다 순서가 바뀌지 않게 직접 놓는다).
        기본 버튼이 포커스와 Enter를 받는다. danger면 '예'(진행하기)가 빨간 면이고 기본(아니요)은 회색 면,
        아니면 기본 버튼이 파랑(primary)이다."""
        row = QHBoxLayout()
        row.setSpacing(8)
        self.buttons = {}
        for name, label in buttons:
            button = dialog_button(make_button(label))
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, n=name: self._pick(n))
            if self.kind == "danger" and name == "yes":
                button.setObjectName("dangerSolid")
            elif name == default and self.kind != "danger":
                button.setObjectName("primary")
            self.buttons[name] = button
            row.addWidget(button)
        self.buttons[default].setDefault(True)
        self.buttons[default].setFocus()
        self.layout_.addSpacing(8)
        self.layout_.addLayout(row)

    def default_button(self):
        return next(b for b in self.buttons.values() if b.isDefault())

    def _pick(self, name):
        self.choice = name
        self.accept()

    def reject(self):
        """Esc와 닫기 단추. escape로 정한 버튼을 누른 것으로 본다."""
        self.choice = self.escape
        super().reject()


class ChoiceRow(QFrame):
    """줄바꿈되는 선택지 한 줄. 줄 어디를 눌러도 라디오가 눌린다. 라디오가 키보드 포커스를 받는다.
    text에 줄바꿈이 있으면 첫 줄은 굵은 제목, 나머지는 그 아래 흐린 작은 글(choiceMeta)이다.
    name은 QSS 선택자(choice, 시작 화면의 mode), align은 라디오의 세로 위치다."""

    def __init__(self, text, name="choice", align=Qt.AlignVCenter):
        super().__init__()
        self.setObjectName(name)
        self.setCursor(Qt.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 14, 16, 14)
        row.setSpacing(12)
        self.radio = QRadioButton()
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.meta = named_label("choiceMeta")
        self.meta.setWordWrap(True)
        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(2)
        texts.addWidget(self.label)
        texts.addWidget(self.meta)
        if align & Qt.AlignTop:  # 옆 카드가 더 높아도 글이 위에 붙어 있게
            texts.addStretch(1)
        row.addWidget(self.radio, 0, align)
        row.addLayout(texts, 1)
        self.set_text(text)
        self.radio.toggled.connect(lambda on: self._mark("checked", on))
        self.radio.installEventFilter(self)

    def set_text(self, text):
        first, _, meta = str(text).partition("\n")
        self.label.setText(first)
        self.label.setObjectName("choiceTitle" if meta else "")
        self.label.style().unpolish(self.label)
        self.label.style().polish(self.label)
        self.meta.setText(meta)
        self.meta.setVisible(bool(meta))
        self.radio.setAccessibleName(", ".join(p for p in (first, meta) if p))

    def resizeEvent(self, event):
        """줄이 바뀐 글이 위아래로 잘리지 않게 한다. 대화상자는 처음 크기를 정할 때 줄바꿈을 모른다."""
        super().resizeEvent(event)
        for label in (self.label, self.meta):
            label.setMinimumHeight(label.heightForWidth(label.width()) if label.text() else 0)

    def _mark(self, name, on):
        self.setProperty(name, "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.FocusIn, QEvent.FocusOut):
            self._mark("focused", event.type() == QEvent.FocusIn)
        return False

    def mousePressEvent(self, event):
        self.radio.click()
        self.radio.setFocus()


class ChooseDialog(BaseDialog):
    """하나 고르기. 선택지는 카드 줄(ChoiceRow)이고, 두 줄짜리 선택지(설치할 빌드 등)는 이름과 설명으로 나뉜다."""

    def __init__(self, parent, question, options, default):
        super().__init__(parent, t("dialog.choose_title"), 560)
        layout = self.layout_
        layout.addWidget(wrap_label(question, "question"))
        layout.addSpacing(6)
        rows = QVBoxLayout()
        rows.setSpacing(8)
        self.group = QButtonGroup(self)
        self.rows = []
        for i, option in enumerate(options):
            row = ChoiceRow(option)
            self.group.addButton(row.radio, i)
            rows.addWidget(row)
            self.rows.append(row)
            if default == i:
                row.radio.setChecked(True)
        layout.addLayout(rows)
        self.ok = self.add_ok_cancel()
        self.ok.setEnabled(default is not None)
        self.group.idClicked.connect(lambda _: self.ok.setEnabled(True))

    def showEvent(self, event):
        super().showEvent(event)
        if self.group.checkedButton():  # 고른 줄과 포커스가 다르면 무엇이 골라졌는지 헷갈린다
            self.group.checkedButton().setFocus()


class CheckDelegate(QStyledItemDelegate):
    """체크 목록 한 줄. Fusion의 체크 상자는 다크 테마에서 테두리가 묻혀 직접 그린다.
    줄 어디를 눌러도, 스페이스를 눌러도 체크가 바뀐다."""

    def paint(self, painter, option, index):
        tk = TOKENS
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect).adjusted(1, 1, -1, -1)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        if selected or hovered:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(tk["accent_soft"] if selected else tk["hover"]))
            painter.drawRoundedRect(r, 4, 4)
        checked = index.data(Qt.CheckStateRole) in (Qt.Checked, Qt.Checked.value)
        box = QRectF(r.left() + 8, r.center().y() - 9, 18, 18)
        if checked:
            painter.setPen(QPen(QColor(tk["accent"]), 1.5))
            painter.setBrush(QColor(tk["accent"]))
            painter.drawRoundedRect(box, 3, 3)
            painter.setPen(QPen(QColor(tk["on_accent"]), 2.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            path = QPainterPath(QPointF(box.left() + 4.5, box.top() + 9.5))
            path.lineTo(box.left() + 7.8, box.top() + 12.8)
            path.lineTo(box.left() + 13.5, box.top() + 5.8)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)
        else:
            painter.setPen(QPen(QColor(tk["edge"]), 1.5))
            painter.setBrush(QColor(tk["panel"]))
            painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        if option.state & QStyle.State_HasFocus and option.widget is not None and option.widget.hasFocus():
            painter.setPen(QPen(QColor(tk["accent"]), 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(r, 4, 4)
        painter.setPen(QColor(tk["ink"]))
        painter.setFont(option.font)
        text = QRectF(box.right() + 10, r.top(), r.right() - box.right() - 14, r.height())
        painter.drawText(text, Qt.AlignVCenter | Qt.AlignLeft,
                         painter.fontMetrics().elidedText(index.data(Qt.DisplayRole) or "", Qt.ElideRight,
                                                          int(text.width())))
        painter.restore()

    def editorEvent(self, event, model, option, index):
        toggle = (event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton
                  and option.rect.contains(event.position().toPoint())) or \
            (event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Space, Qt.Key_Select))
        if toggle:
            checked = index.data(Qt.CheckStateRole) in (Qt.Checked, Qt.Checked.value)
            model.setData(index, Qt.Unchecked if checked else Qt.Checked, Qt.CheckStateRole)
            return True
        return event.type() == QEvent.MouseButtonPress  # 누를 때 기본 체크 처리가 한 번 더 뒤집지 않게


class MultiSelect(QWidget):
    """여러 개 고르기: 검색 칸, 체크 목록, 고른 개수. 하나 이상 골라야 한다. 값은 choices 순서로 돌려준다."""

    changed = Signal()
    ROW = 32

    def __init__(self, choices, default, label="", summary=True):
        super().__init__()
        self.values = [v for v, _ in choices]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(t("dialog.multi_search"))
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName(f"{label} {t('dialog.multi_search')}".strip())
        lay.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("multi")
        self.list.setItemDelegate(CheckDelegate(self.list))
        self.list.setMouseTracking(True)
        self.list.setCursor(Qt.PointingHandCursor)
        self.list.setAccessibleName(label)
        self.list.setUniformItemSizes(True)
        # 줄이 잘려 보이지 않게 6줄(32px) + 안쪽 여백 4px·테두리 1px 높이로 둔다.
        self.list.setFixedHeight(self.ROW * 6 + 10)
        for value, text in choices:
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, value)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
            item.setCheckState(Qt.Checked if value in default else Qt.Unchecked)
            item.setSizeHint(QSize(0, self.ROW))
            self.list.addItem(item)
        lay.addWidget(self.list)
        self.count = named_label("help")
        self.count.setVisible(summary)
        lay.addWidget(self.count)
        self.search.textChanged.connect(self._filter)
        self.list.itemChanged.connect(lambda _: self._update())
        self.list.itemActivated.connect(self._toggle)
        self._update()

    def _toggle(self, item):
        item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)

    def _filter(self, text):
        needle = text.strip().casefold()
        for i in range(self.list.count()):
            item = self.list.item(i)
            hay = f"{item.text()} {item.data(Qt.UserRole)}".casefold()
            item.setHidden(bool(needle) and needle not in hay)

    def selected(self):
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]

    def set_selected(self, values):
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in values else Qt.Unchecked)

    def _update(self):
        chosen = self.selected()
        if chosen:
            first = next(self.list.item(i).text() for i in range(self.list.count())
                         if self.list.item(i).data(Qt.UserRole) == chosen[0])
            self.count.setText(t("dialog.multi_count", count=len(chosen)) + ", " + t("dialog.multi_first", name=first))
        else:
            self.count.setText(t("dialog.multi_count.none"))
        self.changed.emit()


class ChooseManyDialog(BaseDialog):
    def __init__(self, parent, question, choices, default):
        super().__init__(parent, t("dialog.choose_many_title"), 560)
        self.layout_.addWidget(wrap_label(question, "question"))
        self.multi = MultiSelect(choices, default, question)
        self.layout_.addWidget(self.multi)
        ok = self.add_ok_cancel()
        self.multi.changed.connect(lambda: ok.setEnabled(bool(self.multi.selected())))
        ok.setEnabled(bool(self.multi.selected()))


class OptionsDialog(BaseDialog):
    """여러 선택(UI.options)을 한 화면에서 묻는다. 하나 고르기는 드롭다운, 여러 개 고르기(multi)는 체크 목록."""

    def __init__(self, parent, title, fields):
        super().__init__(parent, title, 560)
        layout = self.layout_
        layout.setSpacing(0)
        layout.addWidget(wrap_label(title, "question"))
        layout.addSpacing(16)
        self.combos = {}
        self.multis = {}
        # 라벨과 드롭다운을 한 표에 두어 라벨 폭을 맞추고, 라벨을 드롭다운 가운데 높이에 둔다.
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        self.checks = {}
        for f in fields:
            if getattr(f, "check", False):
                self._add_check(grid, f)
            elif not getattr(f, "multi", False):
                self._add_combo(grid, f)
        layout.addLayout(grid)
        for f in fields:
            if getattr(f, "multi", False):
                self._add_multi(f)
        layout.addSpacing(12)
        self.ok = self.add_ok_cancel()
        self._validate()

    def _add_combo(self, grid, f):
        """하나 고르기: 표의 한 줄에 라벨과 드롭다운."""
        combo = Combo()
        combo.setAccessibleName(f.label)
        for value, text in f.choices:
            combo.addItem(text, value)
        combo.setCurrentIndex(max(0, [v for v, _ in f.choices].index(f.default)))
        label = named_label("field", f.label)
        label.setBuddy(combo)
        row = grid.rowCount()
        grid.addWidget(label, row, 0, Qt.AlignLeft | Qt.AlignVCenter)
        grid.addWidget(combo, row, 1)
        self.combos[f.key] = combo

    def _add_check(self, grid, f):
        """켜고 끄기: 표의 한 줄에 라벨과 체크박스(켠 쪽 글)."""
        box = CheckBox(f.choices[1][1])
        box.setAccessibleName(f.label)
        box.setChecked(f.default == f.choices[1][0])
        label = named_label("field", f.label)
        label.setBuddy(box)
        row = grid.rowCount()
        grid.addWidget(label, row, 0, Qt.AlignLeft | Qt.AlignVCenter)
        grid.addWidget(box, row, 1)
        self.checks[f.key] = (box, f.choices[0][0], f.choices[1][0])

    def _add_multi(self, f):
        """여러 개 고르기: 표 아래에 라벨과 체크 목록."""
        self.layout_.addSpacing(20)
        self.layout_.addWidget(named_label("field", f.label))
        multi = MultiSelect(f.choices, f.default, f.label, summary=False)
        multi.changed.connect(self._validate)
        self.layout_.addWidget(multi)
        self.multis[f.key] = multi

    def _validate(self):
        if hasattr(self, "ok"):
            self.ok.setEnabled(all(m.selected() for m in self.multis.values()))

    def result_values(self):
        result = {key: combo.currentData() for key, combo in self.combos.items()}
        result.update({key: on if box.isChecked() else off for key, (box, off, on) in self.checks.items()})
        result.update({key: multi.selected() for key, multi in self.multis.items()})
        return result


class PathDialog(BaseDialog):
    def __init__(self, parent, question, default, kind):
        super().__init__(parent, t("dialog.path_title"), 680)
        layout = self.layout_
        layout.addWidget(wrap_label(question, "question"))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.edit = QLineEdit(default)
        row.addWidget(self.edit, 1)
        if kind in ("dir", "dir_or_zip"):
            row.addWidget(self._button(t("dialog.path_folder"),
                                       lambda: QFileDialog.getExistingDirectory(self, question, self.edit.text())))
        if kind == "dir_or_zip":
            row.addWidget(self._button(t("dialog.path_zip"), lambda: QFileDialog.getOpenFileName(
                self, question, self.edit.text(), t("dialog.path_zip_filter"))[0]))
        if kind == "file":
            row.addWidget(self._button(t("dialog.path_file"),
                                       lambda: QFileDialog.getOpenFileName(self, question, self.edit.text())[0]))
        layout.addLayout(row)
        self.add_ok_cancel()

    def path(self):
        """고른 경로. Windows 탐색기의 '경로로 복사'가 앞뒤에 붙이는 큰따옴표는 뺀다."""
        return self.edit.text().strip().strip('"')

    def _button(self, text, pick):
        button = make_button(text)

        def clicked():
            chosen = pick()
            if chosen:
                self.edit.setText(chosen)
        button.clicked.connect(clicked)
        return button


class TextDialog(BaseDialog):
    """한 줄 입력(값, 관리자 암호). QInputDialog 대신 써서 터미널에서 답하면 닫을 수 있게 한다."""

    def __init__(self, parent, title, question, default="", password=False):
        super().__init__(parent, title, 520)
        self.layout_.addWidget(wrap_label(question, "question"))
        self.edit = QLineEdit(default)
        if password:
            self.edit.setEchoMode(QLineEdit.Password)
        self.layout_.addWidget(self.edit)
        self.add_ok_cancel(cancel_text=t("common.cancel") if password else None)


def describe_question(qid, req):
    """세션 status에 실을 질문. 대화상자에 보이는 정보를 JSON으로 옮길 수 있게 바꾼다."""
    kind = req["kind"]
    q = {"id": qid, "kind": kind, "text": req.get("question") or req.get("title") or req.get("detail") or "",
         "default": None, "options": None, "fields": None, "expected": None, "path_kind": None}
    if kind == "ask":
        q["default"] = bool(req["default"])
        q["danger"] = bool(req.get("danger"))
    elif kind == "choose":
        q["options"], q["default"] = list(req["options"]), req["default"]
    elif kind == "choose_many":
        q["fields"] = [{"key": "value", "label": req["question"], "choices": [list(c) for c in req["choices"]],
                        "default": list(req["default"]), "help": "", "multi": True}]
        q["default"] = list(req["default"])
    elif kind == "options":
        q["fields"] = [{"key": f.key, "label": f.label, "choices": [list(c) for c in f.choices],
                        "default": list(f.default) if getattr(f, "multi", False) else f.default, "help": f.help,
                        "multi": bool(getattr(f, "multi", False)), "check": bool(getattr(f, "check", False))}
                       for f in req["fields"]]
    elif kind in ("value", "path"):
        q["default"] = req.get("default", "")
        q["path_kind"] = req.get("path_kind")
    return q


def check_answer(req, value):
    """터미널의 답을 질문 종류에 맞게 확인해 흐름에 넘길 값으로 바꾼다. 맞지 않으면 ValueError."""
    kind = req["kind"]
    if kind == "ask":
        if not isinstance(value, bool):
            raise ValueError("ask: true 또는 false")
        return value
    if kind == "choose":
        if not isinstance(value, int) or not 0 <= value < len(req["options"]):
            raise ValueError(f"choose: 0~{len(req['options']) - 1}")
        return value
    if kind == "choose_many":
        allowed = [v for v, _ in req["choices"]]
        if not isinstance(value, list) or not value or any(v not in allowed for v in value):
            raise ValueError("choose_many: 하나 이상의 value 목록")
        return [v for v in allowed if v in value]
    if kind == "options":
        if not isinstance(value, dict):
            raise ValueError("options: {key: value}")
        result = {}
        for f in req["fields"]:
            allowed = [v for v, _ in f.choices]
            got = value.get(f.key, f.default)
            if getattr(f, "multi", False):
                if not isinstance(got, list) or not got or any(v not in allowed for v in got):
                    raise ValueError(f"{f.key}: 하나 이상의 value 목록")
                result[f.key] = [v for v in allowed if v in got]
            else:
                if got not in allowed:
                    raise ValueError(f"{f.key}: {allowed}")
                result[f.key] = got
        return result
    if not isinstance(value, str):
        raise ValueError(f"{kind}: 문자열")
    return value.strip() if kind == "path" else value
