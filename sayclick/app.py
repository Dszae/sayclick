"""The orb at the top of the screen, its hotkeys and the marks it draws."""

import ctypes.wintypes as w
import html
import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import (QAbstractNativeEventFilter, QObject, QPoint, QPointF, QRect, QRectF, QSettings, Qt, QTimer, Signal,
                            Slot)
from PySide6.QtGui import QAction, QColor, QFontMetrics, QIcon, QPainter, QPalette, QPen, QPixmap, QRadialGradient
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSystemTrayIcon, QTextBrowser,
                               QVBoxLayout, QWidget)

from . import clipboard, conversation, safety, screen, store as files, teach
from .agent import CLAUDE, MODELS, QUICK_KEYS, SIGN_IN, Agent
from .conversation import NO_WORDS, STOP_WORDS, YES_WORDS, plain
from .history import History
from .library import Hub
from .tasks import DONE, FAILED, RUNNING, SKIPPED, STOPPED, WAITING, Task, TaskQueue
from .voice import LANGUAGES, Voice
from .workflows import Invalid, Library, Workflow, describe_step, fill

NAME = "SayClick"
TALK, ALLOW, REFUSE = 1, 3, 4
# With the Windows key, because apps and websites keep the other combinations for themselves.
TALK_KEYS = (0x4000 | 0x0002 | 0x0008, 0x5A)
EFFORTS = {"low": "Fast", "medium": "Balanced", "high": "Careful"}
AMBER = QColor("#d98e4a")

OUTCOMES = {"done": DONE, "failed": FAILED, "waiting": WAITING, "stopped": STOPPED}
MARKS = {DONE: "✓", FAILED: "!", STOPPED: "■", SKIPPED: "–", RUNNING: "▸", WAITING: "?"}
CALLED = re.compile(r"(?:hey |ok |okay )?say\s?click\b[,.!]?\s*", re.IGNORECASE)

STYLE = """
* { font-family: 'Segoe UI Variable Text', 'Segoe UI'; font-size: 13px; color: #ece9e2; }
#panel { background: #1d1f1e; border: 1px solid #3a3d3b; border-radius: 20px; }
#status { color: #a3a8a4; font-size: 12px; }
QTextBrowser { background: transparent; border: none; }
QLineEdit, QComboBox { background: #2a2d2b; border: 1px solid #434744; border-radius: 7px; padding: 8px 10px;
                       selection-background-color: #d98e4a; selection-color: #1d1f1e; }
QLineEdit:focus, QComboBox:focus { border-color: #d98e4a; }
QPushButton { background: #323633; border: 1px solid #434744; border-radius: 7px; padding: 7px 13px; }
QPushButton:hover { background: #3c413e; }
QPushButton:focus { border-color: #d98e4a; }
QPushButton:disabled { color: #757a76; }
QPushButton#primary { background: #d98e4a; border-color: #d98e4a; color: #1d1f1e; font-weight: 600; }
QPushButton#primary:hover { background: #e49d5c; }
QPushButton#primary:focus { border-color: #ece9e2; }
QPushButton#quiet { background: transparent; border-color: transparent; padding: 5px 8px; color: #a3a8a4; }
QPushButton#quiet:hover { color: #ece9e2; background: #2a2d2b; }
QPushButton#quiet:focus { border-color: #d98e4a; }
#card { background: #2f2a22; border: 1px solid #d98e4a; border-radius: 8px; }
QDialog, QMenu, #hub { background: #1d1f1e; }
QTabWidget::pane { border: none; }
QTabBar { background: transparent; qproperty-drawBase: 0; }
QTabBar::tab { background: transparent; color: #a3a8a4; padding: 8px 14px; border-bottom: 2px solid transparent; }
QTabBar::tab:hover { color: #ece9e2; }
QTabBar::tab:selected { color: #ece9e2; border-bottom-color: #d98e4a; }
QTabBar::tab:focus { color: #e9b483; }
QTreeWidget, QListWidget, QPlainTextEdit { background: #232624; border: 1px solid #343835; border-radius: 8px; padding: 4px;
                                           alternate-background-color: #232624; outline: none; }
QTreeWidget:focus, QListWidget:focus, QPlainTextEdit:focus { border-color: #d98e4a; }
QTreeWidget::item, QListWidget::item { padding: 6px 4px; border-radius: 5px; }
QTreeWidget::item:selected, QListWidget::item:selected { background: #3c413e; color: #ece9e2; }
QHeaderView::section { background: #232624; color: #a3a8a4; border: none; padding: 5px 4px; }
QScrollBar:vertical { background: transparent; width: 9px; } QScrollBar::handle:vertical { background: #4a4f4b; border-radius: 4px; min-height: 28px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
#problem { color: #ef9a86; }
#queue { color: #c9cdc8; }
QMenu::item { padding: 6px 22px; } QMenu::item:selected { background: #323633; }
"""


class Hotkeys(QAbstractNativeEventFilter):
    def __init__(self, handler):
        super().__init__()
        self.handler = handler

    def nativeEventFilter(self, _type, message):
        msg = w.MSG.from_address(int(message))
        if msg.message == 0x0312:
            self.handler(msg.wParam)
            return True, 0
        return False, 0

    @staticmethod
    def add(ident: int, key: int, mods: int = 0x4000) -> bool:
        return bool(screen.user32.RegisterHotKey(None, ident, mods, key))

    @staticmethod
    def remove(ident: int) -> None:
        screen.user32.UnregisterHotKey(None, ident)


class Bridge(QObject):
    """Carries worker-thread calls onto the UI thread."""
    event = Signal(str, str)
    question = Signal(str)
    dodge = Signal(int, int)
    finished = Signal(str)
    steps = Signal(list)   # Teach Mode saw something
    taught = Signal(list)  # Teach Mode finished


def keep_out_of_screenshots(widget: QWidget) -> None:
    screen.user32.SetWindowDisplayAffinity(w.HWND(int(widget.winId())), 0x11)


def signed_in() -> bool:
    try:
        out = subprocess.run([str(CLAUDE), "auth", "status"], capture_output=True, encoding="utf-8", timeout=20).stdout
        return bool(json.loads(out).get("loggedIn"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return True  # can't tell, so let the first task report the real problem


def paint_orb(p: QPainter, box: QRectF, glow: float = 1.0) -> None:
    ball = QRadialGradient(box.center() - QPointF(box.width() * 0.18, box.height() * 0.2), box.width() * 0.7)
    ball.setColorAt(0, QColor("#f7d3a8"))
    ball.setColorAt(0.45, AMBER)
    ball.setColorAt(1, QColor("#7a4215"))
    p.setOpacity(glow)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ball)
    p.drawEllipse(box)
    p.setOpacity(1)


class Orb(QWidget):
    """Shows what SayClick is doing. The green dot means the microphone is on, whatever else is going on."""
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedSize(40, 40)
        self.setAccessibleName("Microphone")
        self.setToolTip("Turn the microphone on or off")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.listening, self.mode, self.done = False, "idle", 0.0
        self.level = 0.0
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)

    def set(self, listening: bool, mode: str, done: float = 0.0):
        """Modes: idle, thinking, acting, speaking, asking, paused, teaching. `done` is the share of tasks finished."""
        self.listening, self.mode, self.done = listening, mode, done
        self._timer.start() if listening or mode in ("thinking", "acting", "speaking", "asking") else self._timer.stop()
        self.setAccessibleDescription(f"Microphone {'on' if listening else 'off'}, {mode}")
        self.update()

    def _tick(self):
        self.level *= 0.85
        self.update()

    def mousePressEvent(self, _event):
        self.clicked.emit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return):
            self.clicked.emit()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        now, c, r = time.monotonic(), QPointF(20, 20), 11.0
        if self.mode == "speaking":
            r += 1.5 + 1.5 * math.sin(now * 9)
        elif self.listening:
            r += 5 * self.level
        awake = self.listening or self.mode != "idle"
        paint_orb(p, QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), 1.0 if awake else 0.45)
        ring = QRectF(2, 2, 36, 36)
        p.setBrush(Qt.BrushStyle.NoBrush)

        def arc(color, start, length):
            p.setPen(QPen(QColor(color), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(ring, int(start * 16), int(length * 16))
        if self.mode == "thinking":
            arc("#d98e4a", -now * 360 % 360, 100)
        elif self.mode == "acting":  # how far through the list, or a steady turn when there's one task
            arc("#4a4f4b", 0, 360)
            arc("#d98e4a", 90 if self.done else -now * 180 % 360, -360 * self.done if self.done else 60)
        elif self.mode == "asking":
            p.setOpacity(0.55 + 0.45 * math.sin(now * 5))
            arc("#f7d3a8", 0, 360)
            p.setOpacity(1)
        elif self.mode == "teaching":
            arc("#e0604c", 0, 360)
        elif self.mode == "paused":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#1d1f1e"))
            p.drawRoundedRect(QRectF(15.5, 15, 3, 10), 1, 1)
            p.drawRoundedRect(QRectF(21.5, 15, 3, 10), 1, 1)
        if self.listening:
            p.setPen(QPen(QColor("#1d1f1e"), 2))
            p.setBrush(QColor("#6fbf73"))
            p.drawEllipse(QPointF(32, 32), 5, 5)


class Snip(QWidget):
    """Lets the user draw a box around part of the screen to ask about it."""
    chosen = Signal(list)

    def __init__(self):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(QApplication.primaryScreen().geometry())
        self.start = self.end = QPoint()
        self.show()
        keep_out_of_screenshots(self)
        self.activateWindow()

    def mousePressEvent(self, event):
        self.start = self.end = event.position().toPoint()

    def mouseMoveEvent(self, event):
        self.end = event.position().toPoint()
        self.update()

    def mouseReleaseEvent(self, _event):
        box, (sw, sh) = QRect(self.start, self.end).normalized(), screen.shot_size()
        self.close()
        if box.width() > 8 and box.height() > 8:
            fx, fy = sw / self.width(), sh / self.height()
            self.chosen.emit([max(0, int(box.left() * fx)), max(0, int(box.top() * fy)),
                              min(sw, int(box.right() * fx) + 1), min(sh, int(box.bottom() * fy) + 1)])

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 90))
        box = QRect(self.start, self.end).normalized()
        if box.width() > 1:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            p.fillRect(box, QColor(0, 0, 0, 1))  # not fully clear, or Windows would let the mouse through
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.setPen(QPen(AMBER, 2))
            p.drawRect(box)


class Mark(QWidget):
    """A ring and a label on the real screen, for "show me where". Clicks pass through it."""

    def __init__(self, x: int, y: int, text: str):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.text = text[:80]
        font = self.font()
        font.setPixelSize(15)
        self.setFont(font)
        wide = QFontMetrics(font).horizontalAdvance(self.text) + 24 if self.text else 0
        width, area = max(72, wide), QApplication.primaryScreen().geometry()
        ratio = QApplication.primaryScreen().devicePixelRatio()
        px, py = x / ratio, y / ratio
        self.above = py + 80 > area.height()  # no room underneath
        left = min(max(0, px - width / 2), max(0, area.width() - width))
        self.setGeometry(int(left), int(py - (70 if self.above else 36)), int(width), 106)
        self.ring = QPointF(px - int(left), 70 if self.above else 36)
        self.show()
        keep_out_of_screenshots(self)
        QTimer.singleShot(9000, self.close)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for color, width in (("#1d1f1e", 7), ("#f0a45c", 4)):  # dark edge, so it shows on any background
            p.setPen(QPen(QColor(color), width))
            p.drawEllipse(self.ring, 28, 28)
        if self.text:
            box = QRectF(0, 2 if self.above else 74, self.width(), 30)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#1d1f1e"))
            p.drawRoundedRect(box, 8, 8)
            p.setPen(QColor("#ece9e2"))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, self.text)


class Settings(QDialog):
    def __init__(self, parent, store: QSettings):
        super().__init__(parent)
        self.setWindowTitle(f"{NAME} settings")
        self.store = store
        self.model, self.effort = QComboBox(), QComboBox()
        for box, options, name, default in ((self.model, MODELS, "model", "sonnet"),
                                            (self.effort, EFFORTS, "effort", "low")):
            for value, label in options.items():
                box.addItem(label, value)
            box.setCurrentIndex(max(0, box.findData(store.value(name, default))))
        self.language = QComboBox()
        for value, label in LANGUAGES.items():
            self.language.addItem(label, value)
        self.language.setCurrentIndex(max(0, self.language.findData(store.value("language", "auto"))))
        self.boxes = {name: QCheckBox(label, checked=store.value(name, default, bool)) for name, label, default in (
            ("check_heard", "Let me correct what you heard before it runs", False),
            ("shots", "Send screenshots to Claude", True),
            ("keep_history", "Keep activity history after SayClick closes", False),
            ("clipboard", "Remember what I copy until SayClick closes", False))}
        self.speak = QCheckBox("Read answers aloud", checked=store.value("speak", True, bool))
        self.ask_all = QCheckBox("Ask before every click and keystroke", checked=store.value("ask_all", False, bool))
        note = QLabel("SayClick runs on your own Claude plan and counts toward its limits. Screenshots of your main "
                      "display go to Anthropic while a task runs. Without them, Claude only gets the names of windows, "
                      "buttons and text, and can do less. Voice is turned into text on this PC, but while the "
                      "microphone is on, the text of what it hears is sent too.", wordWrap=True,
                      objectName="status")
        form = QFormLayout(self)
        form.setSpacing(12)
        form.setContentsMargins(20, 20, 20, 20)
        form.addRow("Model", self.model)
        form.addRow("Pace", self.effort)
        form.addRow("I speak", self.language)
        for box in (self.speak, self.boxes["check_heard"], self.ask_all, self.boxes["shots"], self.boxes["keep_history"],
                    self.boxes["clipboard"]):
            form.addRow(box)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setFixedWidth(460)
        note.setMinimumHeight(note.heightForWidth(420))  # a form layout gives wrapped text too little room

    def accept(self):
        self.store.setValue("model", self.model.currentData())
        self.store.setValue("effort", self.effort.currentData())
        self.store.setValue("language", self.language.currentData())
        for name, box in self.boxes.items():
            self.store.setValue(name, box.isChecked())
        self.store.setValue("speak", self.speak.isChecked())
        self.store.setValue("ask_all", self.ask_all.isChecked())
        super().accept()


class Panel(QWidget):
    signed_in_changed = Signal(bool)

    def __init__(self, store: QSettings | None = None, folder: Path = files.FOLDER):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle(NAME)
        self.store = store or QSettings(NAME, NAME)
        self.agent: Agent | None = None
        self.running = False
        self.queue = TaskQueue()
        self.library = Library(folder / "library.json")
        self.activity = History(folder / "history.jsonl", self.store.value("keep_history", False, bool))
        self.clip = clipboard.Clipboard()
        self.hub: Hub | None = None
        self.focus = False
        self._region: list[int] | None = None
        self._need: tuple[Task, list[str]] | None = None   # a workflow waiting for a value
        self._done_actions: list = []                      # everything the last request did, for "save that as"
        self._last_task: Task | None = None
        self._heard = ""                                   # what Whisper made of the text being corrected
        self._teach_name = ""
        self._result = ""
        self._mode = "thinking"
        self.target = 0        # window to give the keyboard back to after typing here
        self.side = "center"
        self.marks: list[Mark] = []
        self._last_said = ""
        self._answer = threading.Event()
        self._allowed = False
        self._esc_down, self._esc_at = False, 0.0
        self._build()

        self.bridge = Bridge()
        self.bridge.event.connect(self.on_event)
        self.bridge.question.connect(self.show_question)
        self.bridge.dodge.connect(self.move_away)
        self.bridge.finished.connect(self.on_finished)
        self.recorder = teach.Recorder(self.bridge.steps.emit)
        self.bridge.steps.connect(self.on_steps)
        self.bridge.taught.connect(self.on_taught)
        self.signed_in_changed.connect(self.on_signed_in)

        self.voice = Voice()
        self.voice.heard.connect(self.on_heard)
        self.voice.failed.connect(lambda text: self.on_event("error", text))
        self.voice.listening.connect(lambda _: self.refresh())
        self.voice.level.connect(lambda v: setattr(self.orb, "level", max(self.orb.level, v)))
        self.speech = QTextToSpeech(self)
        # Its own voice would come back through the microphone as a request.
        self.speech.stateChanged.connect(self.on_speaking)

        self._esc_timer = QTimer(self, interval=25)
        self._esc_timer.timeout.connect(self.watch_escape)
        self._login_timer = QTimer(self, interval=3000)
        self._login_timer.timeout.connect(self.check_sign_in)
        self.apply_settings()

    def apply_settings(self):
        self.voice.set_language(self.store.value("language", "auto"))
        self.activity.set_keep(self.store.value("keep_history", False, bool))
        self.clip.set_on(self.store.value("clipboard", False, bool))
        self.update_names()

    def update_names(self):
        """Tell Whisper which names to expect: the user's own first, then their apps."""
        mine = [*self.library.words.values(), *(wf.name for wf in self.library.workflows),
                *(c.phrase for c in self.library.commands)]
        self.voice.names = [re.sub(r"\{\w+\}", "", name) for name in mine] + [
            a["Name"] for a in screen._apps if len(a["Name"]) < 25 and "uninstall" not in a["Name"].lower()][:40]

    def _build(self):
        self.panel = QFrame(self, objectName="panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)  # the capsule fits what it shows
        outer.addWidget(self.panel)
        self.panel.setFixedWidth(420)
        body = QVBoxLayout(self.panel)
        body.setContentsMargins(10, 4, 10, 4)
        body.setSpacing(8)

        top = QHBoxLayout()
        self.orb = Orb()
        self.orb.clicked.connect(self.toggle_voice)
        self.status = QLabel("")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.stop_button = self._button("Stop", self.stop, "quiet")
        self.stop_button.setToolTip("Or press Esc twice, say “stop”, or move the mouse")
        self.more = self._button("More", self.open_menu, "quiet")
        top.addWidget(self.orb)
        top.addWidget(self.status, 1)
        self.pause_button = self._button("Pause", self.toggle_pause, "quiet")
        top.addWidget(self.pause_button)
        top.addWidget(self.stop_button)
        top.addWidget(self.more)
        body.addLayout(top)

        self.reply = QLabel(wordWrap=True)
        self.reply.setTextFormat(Qt.TextFormat.PlainText)  # it can contain text from the screen
        self.reply.setContentsMargins(8, 0, 8, 8)
        body.addWidget(self.reply)

        self.tasks = QLabel(objectName="queue")
        self.tasks.setTextFormat(Qt.TextFormat.PlainText)
        self.tasks.setAccessibleName("Tasks")
        self.tasks.setContentsMargins(8, 0, 8, 6)
        body.addWidget(self.tasks)

        self.recover = self._row(("Try again", lambda: self.handle("try again"), "primary"),
                                 ("Skip", lambda: self.handle("skip"), ""),
                                 ("Clear list", self.cancel_all, "quiet"))
        self.teaching = self._row(("Finish teaching", self.finish_teaching, "primary"),
                                  ("Discard", self.discard_teaching, "quiet"))
        self.copy_row = self._row(("Copy result", self.copy_result, "primary"))
        self.learn_row = self._row(("Remember this fix", self.learn_word, ""))
        for part in (self.recover, self.teaching, self.copy_row, self.learn_row):
            body.addWidget(part)

        self.sign_in = self._button("Sign in to Claude", self.open_sign_in, "primary")
        body.addWidget(self.sign_in)

        self.card = QFrame(objectName="card")
        card = QVBoxLayout(self.card)
        self.question = QLabel(wordWrap=True)
        self.question.setTextFormat(Qt.TextFormat.PlainText)
        card.addWidget(self.question)
        row = QHBoxLayout()
        row.addWidget(self._button("Allow (F8)", lambda: self.answer(True), "primary"))
        row.addWidget(self._button("Don't (F9)", lambda: self.answer(False)))
        row.addStretch()
        card.addLayout(row)
        card.addWidget(QLabel("Or say “go ahead” or “don't”", objectName="status"))
        body.addWidget(self.card)

        self.history = QTextBrowser()
        self.history.setAccessibleName("Conversation")
        self.history.setFixedHeight(260)
        body.addWidget(self.history)

        self.entry = QLineEdit(placeholderText="Type what to do, then press Enter")
        self.entry.setAccessibleName("Your request")
        self.entry.returnPressed.connect(self.on_typed)
        body.addWidget(self.entry)
        for part in (self.stop_button, self.pause_button, self.reply, self.tasks, self.recover, self.teaching, self.copy_row,
                     self.learn_row, self.sign_in, self.card, self.history, self.entry):
            part.hide()

    def _row(self, *buttons) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 0, 8, 8)
        for text, action, name in buttons:
            lay.addWidget(self._button(text, action, name))
        lay.addStretch()
        return row

    def _button(self, text, action, name=""):
        button = QPushButton(text, objectName=name)
        button.clicked.connect(lambda: action())
        button.setAutoDefault(False)
        return button

    # ------------------------------------------------------------ window

    def showEvent(self, event):
        super().showEvent(event)
        keep_out_of_screenshots(self)  # so Claude sees what is behind it
        self.take_keyboard(self.entry.isVisible())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place()

    def place(self):
        area = QApplication.primaryScreen().availableGeometry()
        x = {"left": area.left() + 12, "right": area.right() - self.width() - 12,
             "center": area.center().x() - self.width() // 2}[self.side]
        self.move(x, area.top() + 10)

    @Slot(int, int)
    def move_away(self, x: int, _y: int):
        """Claude needs the spot the orb is on: slide to the far corner."""
        self.side = "left" if x > screen.screen_size()[0] // 2 else "right"
        self.place()
        if self.hub:
            self.hub.showMinimized()

    def take_keyboard(self, on: bool):
        """Normally clicks here leave the keyboard with the user's app. Typing a request needs it."""
        hwnd, style = w.HWND(int(self.winId())), -20
        now = screen.user32.GetWindowLongW(hwnd, style)
        screen.user32.SetWindowLongW(hwnd, style, now & ~0x08000000 if on else now | 0x08000000)

    def toggle_typing(self):
        opening = not self.entry.isVisible()
        self.entry.setVisible(opening)
        self.show()
        self.take_keyboard(opening)
        if opening:
            front = screen.foreground()
            if front.pid != os.getpid():
                self.target = front.hwnd
            self.activateWindow()
            self.entry.setFocus()
        else:
            self._heard = ""
            screen.focus(self.target)

    def summon(self):
        self.show()
        self.raise_()
        self.refresh()

    def on_hotkey(self, ident: int):
        if ident == TALK:
            self.toggle_voice()
        else:
            self.answer(ident == ALLOW)

    def watch_escape(self):
        """Esc twice within a second stops the task. Presses sent by Claude don't count."""
        down = bool(screen.user32.GetAsyncKeyState(0x1B) & 0x8000)
        now = time.monotonic()
        if down and not self._esc_down and now - screen.escape_sent > 0.3:
            if now - self._esc_at < 1:
                self.stop()
            self._esc_at = now
        self._esc_down = down

    def open_menu(self):
        menu = QMenu(self)
        for label, action, enabled in (
                ("Hide typing" if self.entry.isVisible() else "Type instead", self.toggle_typing, True),
                ("Hide conversation" if self.history.isVisible() else "Show conversation",
                 lambda: self.history.setVisible(not self.history.isVisible()), True),
                ("Tasks, workflows and history", self.open_hub, True),
                ("Teach me something", self.start_teaching, not self.running and not self.recorder.active),
                ("Ask about part of the screen", self.snip, not self.running),
                ("Undo the last action", self.undo, not self.running),
                ("Turn focus mode off" if self.focus else "Turn focus mode on", lambda: self.set_focus(not self.focus), True),
                ("New chat", self.new_chat, not self.running),
                ("Settings", self.open_settings, not self.running),
                ("Hide", self.dismiss, not self.running)):
            item = menu.addAction(label)
            item.setEnabled(enabled)
            item.triggered.connect(lambda _=False, run=action: run())
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))

    def dismiss(self):
        self.voice.stop()
        self.hide()

    # ------------------------------------------------------------ signing in

    def check_sign_in(self):
        threading.Thread(target=lambda: self.signed_in_changed.emit(signed_in()), daemon=True).start()

    @Slot(bool)
    def on_signed_in(self, ok: bool):
        if not ok:
            if not self._login_timer.isActive():
                self.voice.stop()
                self.sign_in.show()
                self.say("Sign in once with your Claude plan and I can start.")
        elif self.sign_in.isVisible() or self._login_timer.isActive():
            self._login_timer.stop()
            self.sign_in.hide()
            self.end_chat()
            self.say("You're signed in. Press Ctrl+Win+Z and tell me what to do.")
        if ok and not self.running:
            self.get_agent().prepare()  # Claude Code takes about two seconds to start
        self.refresh()

    def open_sign_in(self):
        """Claude Code's own sign-in, in its own window. SayClick never sees the account details."""
        subprocess.Popen([str(CLAUDE), "auth", "login"], creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.say("Finish signing in in your browser. I'll notice when it's done.")
        self._login_timer.start()

    # ------------------------------------------------------------ talking

    def mode(self) -> str:
        if self.recorder.active:
            return "teaching"
        if not self.card.isHidden():
            return "asking"
        if self.running:
            return "paused" if self.agent and self.agent.paused else self._mode
        return "speaking" if self.speech.state() == QTextToSpeech.State.Speaking else "idle"

    def refresh(self, status: str = ""):
        mode, (n, of) = self.mode(), self.queue.progress
        if status:
            self._mode = "thinking" if status in ("Thinking", "Checking") else "acting"
            mode = self._mode if mode in ("thinking", "acting") else mode
        self.orb.set(self.voice.active, mode, (n - 1) / of if of > 1 else 0.0)
        self.stop_button.setVisible(self.running)
        self.pause_button.setVisible(self.running)
        self.pause_button.setText("Resume" if mode == "paused" else "Pause")
        blocked = None if self.running else self.queue.blocked
        # After a plain Stop there's nothing to recover, unless more was waiting.
        self.recover.setVisible(bool(blocked and (blocked.status == FAILED or blocked.status == STOPPED
                                                  and (blocked.workflow or len(self.queue.tasks) > 1))))
        shown = {"teaching": f"Watching you, {len(self.recorder.lesson.steps)} steps", "asking": "Waiting for your OK",
                 "paused": "Paused"}.get(mode) or status or (
            "Working" if self.running else "Waiting for your answer" if blocked and blocked.status == WAITING
            else "Listening" if self.voice.active else "Ctrl+Win+Z to talk")
        count = f"{n}/{of}  " if of > 1 and self.running else ""
        focus = "Focus  " if self.focus else ""
        text = focus + count + shown
        self.status.setText(text if len(text) <= 32 else text[:31].rstrip() + "…")
        self.show_tasks()

    def show_tasks(self):
        """The list under the orb, when there is more than one thing to do."""
        tasks = self.queue.tasks
        at = next((i for i, t in enumerate(tasks) if t.status not in (DONE, SKIPPED)), len(tasks))
        shown = tasks[max(0, min(at - 1, len(tasks) - 5)):][:5]
        lines = [f"{MARKS.get(t.status, '○')}  {t.text[:46]}" for t in shown]
        if len(tasks) > 5:
            lines.append(f"{len(tasks)} in all")
        self.tasks.setText("\n".join(lines))
        self.tasks.setVisible(len(tasks) > 1 and (self.running or bool(self.queue.blocked)))
        if self.hub:
            self.hub.refresh()

    @Slot()
    def on_speaking(self, state):
        # Its own voice would come back through the microphone as a request.
        self.voice.muted = state == QTextToSpeech.State.Speaking
        self.refresh()

    def say(self, text: str):
        self.reply.setText(text)
        self.reply.setVisible(bool(text))

    def log(self, kind: str, text: str):
        color = {"you": "#e9b483", "note": "#a3a8a4", "error": "#ef9a86"}.get(kind, "#ece9e2")
        safe = html.escape(text).replace("\n", "<br>")
        self.history.append(f'<p style="color:{color}; margin:0 0 8px 0">{safe}</p>')

    def toggle_voice(self):
        if self.voice.active:
            self.voice.stop()
            if not self.running:
                self.hide()
            return
        self.summon()
        if self.sign_in.isVisible():
            return
        self.speech.stop()
        self.voice.start()
        if self.voice.active:
            self.get_agent().prepare()  # start Claude Code while the user is still talking

    @Slot(str)
    def on_heard(self, text: str):
        words = plain(text)
        if words in STOP_WORDS and self.running:
            self.stop()
        elif not self.card.isHidden() and words in YES_WORDS | NO_WORDS:
            self.answer(words in YES_WORDS)
        else:
            self.submit(text)

    def submit(self, text: str):
        """Something was heard: fix known mistakes, and let the user correct the rest if they want to."""
        text = self.library.fix(text)
        called = CALLED.match(text)
        words = text[called.end():].strip() if called else text
        if plain(words) in conversation.CONTROL or not words:
            return self.handle(words)
        if self.focus and self.running and not called and not conversation.is_correction(words):
            return self.refresh("Say “SayClick, ...” to add something")
        if self.store.value("check_heard", False, bool) and not self.recorder.active:
            if not self.entry.isVisible():
                self.toggle_typing()
            self._heard = words
            self.entry.setText(words)
            self.say("Is that right? Change it if not, then press Enter.")
            return
        self.handle(words)

    def on_typed(self):
        text, heard = self.entry.text().strip(), self._heard
        self.entry.clear()
        self.toggle_typing()
        self.learn_row.hide()
        change = heard and conversation.changed_words(heard, text)
        self.handle(text)
        if change:
            self._change = change
            self.learn_row.findChild(QPushButton).setText(f"Always hear “{change[0]}” as “{change[1]}”")
            self.learn_row.show()

    def learn_word(self):
        self.learn_row.hide()
        try:
            self.library.put_word(*self._change)
            self.update_names()
        except Invalid as e:
            self.say(str(e))

    def handle(self, text: str):
        """Decide what a request means and act on it."""
        text = text.strip()
        if not text:
            return
        self.speech.stop()
        self.copy_row.hide()
        self.log("you", text)
        self.activity.add("heard", text)
        blocked = None if self.running else self.queue.blocked
        what, arg = conversation.understand(text, running=self.running, paused=bool(self.running and self.agent.paused),
                                            blocked=bool(blocked or self._need), teaching=self.recorder.active)
        if self.recorder.active:
            return self.finish_teaching() if what == "teach_end" else self.say(
                "I'm only watching for now. Say “stop teaching” when you're done.")
        if what == "wrong" and not self.running and plain(text) in QUICK_KEYS:
            what = "say"  # "go back", said to a browser rather than about a mistake
        if self._need and what in ("say", "wrong"):
            return self.fill_need(text)
        recent = [a.text for a in list(self.agent.actions)[-4:]] if self.agent else []
        if what in ("stop", "cancel_all"):
            self.cancel_all() if what == "cancel_all" or not self.running else self.stop()
        elif what in ("pause", "resume"):
            self.toggle_pause()
        elif what == "retry":
            self.retry()
        elif what == "again":
            self.again(text, recent)
        elif what == "skip":
            self.queue.skip()
            self.next_task()
        elif what == "undo":
            self.undo()
        elif what == "explain":
            self.explain()
        elif what == "focus":
            self.set_focus(arg == "on")
        elif what == "teach":
            self.start_teaching(arg)
        elif what == "save":
            self.save_last(arg)
        elif what == "clipboard":
            self.clip_request(*arg.split("|"))
        elif what == "later":
            self.enqueue(arg)
        elif what == "wrong" and self.running:
            self.agent.add_instruction(conversation.correction(text, recent), urgent=True)
            self.say(f"“{text}”")
        elif what == "wrong" and not (blocked and blocked.status == WAITING):
            self.new_request()
            self.queue.add(Task(text, send=conversation.correction(text, recent)), first=True)
            self.next_task()
        elif blocked and blocked.status == WAITING:
            blocked.send, blocked.status = text, "pending"  # the answer Claude asked for
            self.next_task()
        elif self.running:
            self.say(f"“{text}”")
            self.agent.add_instruction(text)
        else:
            self.new_request()
            self.say(f"“{text}”")
            self.enqueue(text, first=True)

    def new_request(self):
        """A fresh request replaces a task that got stuck, but not a list with more to do: that waits its turn."""
        if not self.queue.pending:
            self.queue.clear()
        self._need, self._done_actions = None, []

    def enqueue(self, text: str, first: bool = False):
        whole, tasks = self.library.match(text), []
        for part in [text] if whole else conversation.split_tasks(text):
            task = Task(part, region=self._region)
            self.connect_workflow(task)
            tasks.append(task)
        self.queue.add(*tasks, first=first)
        self._region = None
        self.next_task()

    def connect_workflow(self, task: Task):
        if found := self.library.match(task.text):
            wf, task.action, params = found
            if wf:
                task.workflow, task.params = wf.name, {**wf.params, **params}

    def edit_task(self, ident: int, text: str):
        if self.queue.edit(ident, text):
            self.connect_workflow(next(t for t in self.queue.tasks if t.ident == ident))

    def run_workflow(self, wf: Workflow):
        """From the Run button."""
        if self.running or self.recorder.active:
            return self.say("I'm busy. Try again when this is done.")
        self.new_request()
        self.queue.add(Task(wf.name, workflow=wf.name, params=dict(wf.params)), first=True)
        self.next_task()

    def fill_need(self, value: str):
        task, missing = self._need
        task.params[missing[0]] = value.strip(" .")
        self._need = None
        self.next_task()

    def next_task(self):
        """Start the next task, if nothing is in the way."""
        waiting = self.queue.ready
        if self.running or not waiting:
            return self.refresh()
        if missing := [k for k, v in waiting.params.items() if not v]:
            self._need = (waiting, missing)
            question = f"For “{waiting.workflow}”, what should {missing[0].replace('_', ' ')} be?"
            self.say(question)
            return self.speak_aloud(question)
        task = self.queue.begin()
        agent = self.get_agent()
        self.clear_marks()
        self._last_task = task
        self._start(agent, self._do_task, task)

    def _start(self, agent: Agent, work, *args):
        if self.hub and self.hub.isActiveWindow():
            self.hub.showMinimized()  # so the user's app is in front again, not ours
        self.running = self.voice.busy = True
        self._last_said, self._mode = "", "thinking"
        self._esc_timer.start()
        agent.stop_event.clear()
        self.refresh()
        threading.Thread(target=self._work, args=(work, agent, *args), daemon=True).start()

    def _work(self, work, *args):
        outcome = "failed"
        try:
            outcome = work(*args)
        except Exception as e:  # last resort: the orb must never stay stuck on "Working"
            self.bridge.event.emit("error", f"Something went wrong: {e}")
        finally:
            self.bridge.finished.emit(outcome)

    def _do_task(self, agent: Agent, task: Task) -> str:
        if task.action:
            return agent.run_steps(task.text, [task.action])
        if not task.workflow:
            outcome = agent.run(task.send or task.text, task.region)
            # Talk in the room isn't the answer to Claude's question, so keep waiting for that.
            return "waiting" if task.send and agent.ignored else outcome
        wf = self.library.workflow(task.workflow)
        if wf is None:
            self.bridge.event.emit("error", f"The workflow “{task.workflow}” was deleted.")
            return "failed"
        steps = [fill(step, task.params) for step in wf.steps]
        if not wf.approved:
            shown = "\n".join(f"{n}. {describe_step(s)}" for n, s in enumerate(steps[:12], 1))
            more = f"\nand {len(steps) - 12} more" if len(steps) > 12 else ""
            if not self.ask(f"First run of “{wf.name}”. It will:\n{shown}{more}"):
                self.bridge.event.emit("stopped", "OK, I didn't run it.")
                return "stopped"
            self.library.approve(wf)
        return agent.run_steps(wf.name, steps, task.start, task.unsure)

    def get_agent(self) -> Agent:
        if self.agent is None:
            self.agent = Agent(self.bridge.event.emit, self.ask, self.bridge.dodge.emit,
                               model=self.store.value("model", "sonnet"),
                               effort=self.store.value("effort", "low"),
                               ask_all=self.store.value("ask_all", False, bool),
                               shots=self.store.value("shots", True, bool))
        return self.agent

    @Slot(str, str)
    def on_event(self, kind: str, text: str):
        quiet = self.focus and self.running and bool(self.queue.pending)  # only the last answer interrupts
        if kind == "status":
            self.refresh(text)
        elif kind == "step":
            self.refresh(text)
            self.activity.add("workflow", f"Step {text}")
        elif kind == "why":
            self.activity.add("plan", text)
            self.refresh(text)
        elif kind == "action":
            self.activity.add("action", text)
        elif kind == "mark":
            x, y, label = text.split(",", 2)
            self.marks.append(Mark(int(x), int(y), label))
        elif kind == "result":
            self.log("say", text)
            self.say(text if len(text) < 700 else text[:700].rsplit(" ", 1)[0] + " ...")
            self.copy_row.show()
            self.speak_aloud(text[:400])
            if self.hub:
                self.hub.show_result(text)
        elif text.strip(" .") == "IGNORE":  # Claude decided the words weren't meant for it
            self.say("")
        elif kind == "done":
            if not self._last_said or not text.endswith(self._last_said):
                self.log("say", text)
            self._last_said = text
            if not quiet:
                self.say(text)
                self.speak_aloud(text)
        else:
            self._last_said = text
            self.log({"stopped": "note"}.get(kind, kind), text)
            if not (self.focus and kind == "say"):
                self.say(text)
            if text == SIGN_IN:
                self.on_signed_in(False)

    def speak_aloud(self, text: str):
        if self.store.value("speak", True, bool):
            self.speech.say(text)

    @Slot(str)
    def on_finished(self, outcome: str):
        self.close_question()
        self.running = self.voice.busy = False
        self._esc_timer.stop()
        task = self.queue.current
        if task:
            self.queue.finish(OUTCOMES[outcome], self._last_said if outcome != "done" else "")
            self.activity.add({"done": "done", "waiting": "note"}.get(outcome, "failed"),
                              f"{task.text}" + (f": {task.note}" if task.note else ""))
            task.send = ""
            if self.agent:
                self._done_actions += self.agent.task_actions
                task.start, task.unsure = self.agent.failed_step or (task.start, task.unsure)
                if outcome in ("failed", "stopped") and not task.workflow and not task.action:
                    ran = [a.text for a in self.agent.task_actions if a.finished]
                    task.send = conversation.second_try(task.text, task.note, ran)
        if self.queue.ready:
            return self.next_task()
        self.side = "center"
        self.place()
        self.refresh()

    def stop(self):
        self.speech.stop()
        if self.running:
            self.agent.stop()
            self.answer(False)
            self.refresh("Stopping")

    def cancel_all(self):
        self.stop()
        self._need = None
        self.queue.clear()
        self.say("Cleared.")
        self.refresh()

    def toggle_pause(self):
        if self.running and self.agent:
            self.agent.resume() if self.agent.paused else self.agent.pause()
            self.refresh()

    def retry(self):
        self.queue.retry()
        self.next_task()

    def again(self, text: str, recent: list[str]):
        last = self._last_task
        if not last:
            return self.say("There's nothing to try again yet.")
        repeat = last.workflow or last.action or recent[-1:] == [] or self.agent.actions[-1].name == "instant"
        self.new_request()
        self.queue.add(Task(last.text, last.workflow, dict(last.params), last.action,
                            send="" if repeat else conversation.second_try(last.text, "the user wasn't happy with it", recent)),
                       first=True)
        self.next_task()

    def undo(self):
        if self.running:
            recent = [a.text for a in list(self.agent.actions)[-4:]]
            self.agent.add_instruction(conversation.correction("Undo your last action and check that it worked.", recent), True)
        elif not self.agent:
            self.say("There's nothing to undo.")
        else:
            self._start(self.agent, lambda agent: agent.undo())

    def explain(self):
        task, agent = self.queue.current, self.agent
        if self.running and task:
            n, of = self.queue.progress
            part = f"I'm on task {n} of {of}: {task.text}." if of > 1 else f"I'm working on: {task.text}."
            text = " ".join(filter(None, (part, agent.why and agent.why.rstrip(".") + ".",
                                          agent.actions and f"The last thing I did: {agent.actions[-1].text}.")))
        elif agent and agent.actions:
            text = "Nothing right now. Last I did this: " + "; ".join(a.text for a in list(agent.actions)[-3:]) + "."
        else:
            text = "Nothing right now."
        self.say(text)
        self.speak_aloud(text)

    def set_focus(self, on: bool):
        self.focus = on
        self.say("Focus mode is on. I'll only interrupt when I need your OK or I've finished. Stop, pause and corrections "
                 "still work, and “SayClick, ...” adds something." if on else "Focus mode is off.")
        self.refresh()

    # ------------------------------------------------------------ teaching

    def start_teaching(self, name: str = ""):
        if self.running or self.recorder.active:
            return
        self._teach_name = name
        if not self.recorder.start():
            return self.say("Windows wouldn't let me watch the mouse and keyboard.")
        self.teaching.show()
        self.say("I'm watching. Do the task once, at a normal pace. I don't record passwords. Then say “stop teaching”.")
        self.activity.add("note", "Teach Mode started")
        self.refresh()

    @Slot(list)
    def on_steps(self, steps: list):
        if self.recorder.active:
            if self.recorder.problem:
                self.say(f"Not recording. {self.recorder.problem}")
            elif steps:
                self.say("\n".join(describe_step(s) for s in steps[-3:]))
            self.refresh()

    def finish_teaching(self):
        self.teaching.hide()
        # It reads the last field on its way out, which can take a moment.
        threading.Thread(target=lambda: self.bridge.taught.emit(self.recorder.stop()), daemon=True).start()

    def discard_teaching(self):
        self.teaching.hide()
        threading.Thread(target=self.recorder.stop, daemon=True).start()
        QTimer.singleShot(300, self.refresh)
        self.say("Discarded. Nothing was saved.")

    @Slot(list)
    def on_taught(self, steps: list):
        self.activity.add("note", f"Teach Mode finished with {len(steps)} steps")
        self.refresh()
        if not steps:
            return self.say("I didn't see any steps, so there's nothing to save.")
        self.say("Check the steps, give them a name and save.")
        self.open_hub().edit_workflow(Workflow(self._teach_name.capitalize(), steps))

    def save_last(self, name: str):
        """"Save that as ...": turn what was just done into a workflow the user can check."""
        steps = teach.from_actions(self._done_actions)
        if self.running or not steps:
            return self.say("There's nothing finished to save yet.")
        self.say("Check the steps, then save.")
        self.open_hub().edit_workflow(Workflow(name.capitalize(), steps))

    # ------------------------------------------------------------ clipboard and screen areas

    def clip_request(self, name: str, source: str, extra: str):
        if self.running:
            return self.say("I'll do that when this task is done. Ask me again then.")
        if not source.startswith("select"):
            return self.clip_job(name, extra, *self.clip.read())
        front, before = screen.foreground(), screen.user32.GetClipboardSequenceNumber()
        if front.pid == os.getpid() or front.process in safety.SHELLS:  # ctrl+c would stop a running command
            return self.say("Select some text in an app first. In a terminal, copy it yourself and say “the clipboard”.")
        screen.press("ctrl+c")

        def look(tries=12):
            if screen.user32.GetClipboardSequenceNumber() != before:
                self.clip_job(name, extra, *self.clip.read(front.process))
            elif tries:
                QTimer.singleShot(50, lambda: look(tries - 1))
            else:
                self.say("Nothing was copied. Is any text selected?")
        look()

    def clip_job(self, name: str, extra: str, text: str, problem: str = ""):
        if self.running or not text:
            return self.say(problem or "I'm busy. Try again when this is done.")

        def work(agent):
            self._result = agent.transform(clipboard.job(name, extra), text)
            self.bridge.event.emit("result", self._result)
            return "done"
        self.say("Reading it")
        self._start(self.get_agent(), work)

    def copy_result(self):
        self.clip.copy(self._result)
        self.copy_row.hide()
        self.say("Copied.")

    def snip(self):
        self._snip = Snip()
        self._snip.chosen.connect(self.on_region)

    @Slot(list)
    def on_region(self, region: list):
        self._region = region
        self.say("Got that area. What would you like to know, or have me do there?")
        if not self.voice.active and not self.entry.isVisible():
            self.toggle_typing()

    def open_hub(self) -> Hub:
        if self.hub is None:
            self.hub = Hub(self)
            keep_out_of_screenshots(self.hub)
        self.hub.showNormal()
        self.hub.activateWindow()
        self.hub.refresh()
        return self.hub

    def clear_marks(self):
        for mark in self.marks:
            try:
                mark.close()
            except RuntimeError:
                pass  # it timed out and Qt already deleted it
        self.marks.clear()

    # ------------------------------------------------------------ approvals

    def ask(self, question: str) -> bool:
        """Called on the worker thread. Blocks until the user answers or stops."""
        self._answer.clear()
        self._allowed = False
        self.bridge.question.emit(question)
        while not self._answer.wait(0.1):
            if self.agent.stop_event.is_set():
                return False
        return self._allowed

    @Slot(str)
    def show_question(self, question: str):
        self.question.setText(question)
        self.activity.add("approval", f"Asked: {question}")
        self.card.show()
        self.summon()
        # F8 and F9 answer without taking focus, so open menus stay open.
        Hotkeys.add(ALLOW, 0x77)
        Hotkeys.add(REFUSE, 0x78)

    def close_question(self):
        self.card.hide()
        Hotkeys.remove(ALLOW)
        Hotkeys.remove(REFUSE)

    def answer(self, allowed: bool):
        if self.card.isHidden():
            return
        said = ("Allowed: " if allowed else "Refused: ") + self.question.text()
        self.log("note", said)
        self.activity.add("approval", said)
        self.close_question()
        self._allowed = allowed
        self._answer.set()

    # ------------------------------------------------------------ menu actions

    def end_chat(self):
        if self.agent:
            agent, self.agent = self.agent, None
            agent.close()

    def new_chat(self):
        self.end_chat()
        self.clear_marks()
        self.history.clear()
        self.queue.clear()
        self._last_task, self._need, self._done_actions = None, None, []
        self.say("")
        self.get_agent().prepare()

    def open_settings(self):
        self.voice.stop()
        if Settings(self, self.store).exec():
            self.apply_settings()
            self.end_chat()  # so the new settings apply
            self.get_agent().prepare()


def make_icon(size: int = 256) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    paint_orb(p, QRectF(size * 0.06, size * 0.06, size * 0.88, size * 0.88))
    p.end()
    return QIcon(pix)


def hide_consoles():
    """Without a terminal, Windows would open one for Claude Code. The Agent SDK has no option for this."""
    start = subprocess.Popen.__init__

    def quiet(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags") or subprocess.CREATE_NO_WINDOW
        start(self, *args, **kwargs)
    subprocess.Popen.__init__ = quiet


def main():
    hide_consoles()
    timing = logging.FileHandler(Path(__file__).parents[1] / "timing.log", "a", "utf-8")
    timing.setFormatter(logging.Formatter("%(asctime)s.%(msecs)03d  %(message)s", "%H:%M:%S"))
    logging.getLogger("sayclick").addHandler(timing)
    logging.getLogger("sayclick").setLevel(logging.INFO)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        os.environ.pop(name, None)  # either one would be billed instead of using the plan
    app = QApplication(sys.argv)
    app.setApplicationName(NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(STYLE)
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Accent, AMBER)
    app.setPalette(palette)
    icon = make_icon()
    app.setWindowIcon(icon)

    # One copy at a time: two agents would fight over the mouse.
    probe = QLocalSocket()
    probe.connectToServer(NAME)
    if probe.waitForConnected(300):
        return
    server = QLocalServer()
    server.listen(NAME)

    panel = Panel()
    server.newConnection.connect(panel.summon)
    hotkeys = Hotkeys(panel.on_hotkey)
    app.installNativeEventFilter(hotkeys)
    if not hotkeys.add(TALK, TALK_KEYS[1], TALK_KEYS[0]):
        panel.on_event("error", "Another app is using Ctrl+Win+Z. Click the orb to talk instead.")

    tray = QSystemTrayIcon(icon, app)
    tray.setToolTip(NAME)
    menu = QMenu()
    for label, action in (("Open", panel.summon), ("Quit", app.quit)):
        item = QAction(label, menu)
        item.triggered.connect(lambda _=False, run=action: run())
        menu.addAction(item)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda why: panel.summon() if why == QSystemTrayIcon.ActivationReason.Trigger else None)
    tray.show()
    app.aboutToQuit.connect(panel.stop)
    app.aboutToQuit.connect(panel.end_chat)
    app.aboutToQuit.connect(panel.recorder.stop)

    panel.say("Press Ctrl+Win+Z and tell me what to do. I send screenshots to Claude while I work, and I ask "
              "before I send, delete or buy.")
    panel.summon()
    panel.check_sign_in()
    panel.voice.warm_up()
    threading.Thread(target=lambda: (screen.load_apps(), panel.update_names()), daemon=True).start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
