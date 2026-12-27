"""The orb at the top of the screen, its hotkeys and the marks it draws."""

import ctypes.wintypes as w
import html
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, QPointF, QRectF, QSettings, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QColor, QFontMetrics, QIcon, QPainter, QPen, QPixmap, QRadialGradient
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtTextToSpeech import QTextToSpeech
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSystemTrayIcon, QTextBrowser,
                               QVBoxLayout, QWidget)

from . import screen
from .agent import CLAUDE, MODELS, SIGN_IN, Agent
from .voice import Voice

NAME = "Swarhasta"
TALK, ALLOW, REFUSE = 1, 3, 4
CTRL_SPACE = (0x4000 | 0x0002, 0x20)
EFFORTS = {"low": "Fast", "medium": "Balanced", "high": "Careful"}
AMBER = QColor("#d98e4a")

# Heard on their own, these act at once instead of going to Claude.
STOP_WORDS = {"stop", "stop it", "stop that", "cancel", "wait stop", "रोक", "रोक्नुहोस्"}
YES_WORDS = {"allow it", "go ahead", "yes go ahead"}  # not a bare "yes", which turns up in any conversation
NO_WORDS = {"no", "don't", "dont", "refuse", "no don't"}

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
QDialog, QMenu { background: #1d1f1e; }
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
    finished = Signal()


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
    """Swells with your voice, spins while Claude thinks, dims when the microphone is off."""
    clicked = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedSize(40, 40)
        self.setAccessibleName("Microphone")
        self.setToolTip("Turn the microphone on or off")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.listening = self.busy = False
        self.level = 0.0
        self._timer = QTimer(self, interval=33)
        self._timer.timeout.connect(self._tick)

    def set(self, listening: bool, busy: bool):
        self.listening, self.busy = listening, busy
        self._timer.start() if listening or busy else self._timer.stop()
        self.update()

    def _tick(self):
        self.level *= 0.85
        self.update()

    def mousePressEvent(self, _event):
        self.clicked.emit()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c, r = QPointF(20, 20), 11.0
        if self.listening:
            r += 5 * self.level
        paint_orb(p, QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), 1.0 if self.listening or self.busy else 0.45)
        if self.busy:
            p.setPen(QPen(AMBER, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(2, 2, 36, 36), int(-time.monotonic() * 360 % 360 * 16), 100 * 16)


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
        self.speak = QCheckBox("Read answers aloud", checked=store.value("speak", True, bool))
        self.ask_all = QCheckBox("Ask before every click and keystroke", checked=store.value("ask_all", False, bool))
        note = QLabel("Swarhasta runs on your own Claude plan and counts toward its limits. Screenshots of your main "
                      "display go to Anthropic while a task runs. Voice is turned into text on this PC, but while the "
                      "microphone is on, the text of what it hears is sent too.", wordWrap=True,
                      objectName="status")
        form = QFormLayout(self)
        form.setSpacing(12)
        form.setContentsMargins(20, 20, 20, 20)
        form.addRow("Model", self.model)
        form.addRow("Pace", self.effort)
        form.addRow(self.speak)
        form.addRow(self.ask_all)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.setFixedWidth(430)

    def accept(self):
        self.store.setValue("model", self.model.currentData())
        self.store.setValue("effort", self.effort.currentData())
        self.store.setValue("speak", self.speak.isChecked())
        self.store.setValue("ask_all", self.ask_all.isChecked())
        super().accept()


class Panel(QWidget):
    signed_in_changed = Signal(bool)

    def __init__(self, store: QSettings | None = None):
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle(NAME)
        self.store = store or QSettings(NAME, NAME)
        self.agent: Agent | None = None
        self.running = False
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
        self.signed_in_changed.connect(self.on_signed_in)

        self.voice = Voice()
        self.voice.heard.connect(self.on_heard)
        self.voice.failed.connect(lambda text: self.on_event("error", text))
        self.voice.listening.connect(lambda _: self.refresh())
        self.voice.level.connect(lambda v: setattr(self.orb, "level", max(self.orb.level, v)))
        self.speech = QTextToSpeech(self)
        # Its own voice would come back through the microphone as a request.
        self.speech.stateChanged.connect(
            lambda state: setattr(self.voice, "muted", state == QTextToSpeech.State.Speaking))

        self._esc_timer = QTimer(self, interval=25)
        self._esc_timer.timeout.connect(self.watch_escape)
        self._login_timer = QTimer(self, interval=3000)
        self._login_timer.timeout.connect(self.check_sign_in)

    def _build(self):
        self.panel = QFrame(self, objectName="panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)  # the capsule fits what it shows
        outer.addWidget(self.panel)
        self.panel.setFixedWidth(380)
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
        top.addWidget(self.stop_button)
        top.addWidget(self.more)
        body.addLayout(top)

        self.reply = QLabel(wordWrap=True)
        self.reply.setTextFormat(Qt.TextFormat.PlainText)  # it can contain text from the screen
        self.reply.setContentsMargins(8, 0, 8, 8)
        body.addWidget(self.reply)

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
        for part in (self.stop_button, self.reply, self.sign_in, self.card, self.history, self.entry):
            part.hide()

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
            self.say("You're signed in. Press Ctrl+Space and tell me what to do.")
        if ok and not self.running:
            self.get_agent().prepare()  # Claude Code takes about two seconds to start
        self.refresh()

    def open_sign_in(self):
        """Claude Code's own sign-in, in its own window. Swarhasta never sees the account details."""
        subprocess.Popen([str(CLAUDE), "auth", "login"], creationflags=subprocess.CREATE_NEW_CONSOLE)
        self.say("Finish signing in in your browser. I'll notice when it's done.")
        self._login_timer.start()

    # ------------------------------------------------------------ talking

    def refresh(self, status: str = ""):
        self.orb.set(self.voice.active, self.running)
        self.stop_button.setVisible(self.running)
        self.status.setText(status[:38] or ("Waiting for your OK" if not self.card.isHidden()
                                            else "Working" if self.running
                                            else "Listening" if self.voice.active
                                            else "Ctrl+Space to talk"))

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
        words = re.sub(r"[^\w\s']", "", text.replace("’", "'")).strip().lower()
        if words in STOP_WORDS and self.running:
            self.stop()
        elif not self.card.isHidden() and words in YES_WORDS | NO_WORDS:
            self.answer(words in YES_WORDS)
        else:
            self.submit(text)

    def on_typed(self):
        text = self.entry.text()
        self.entry.clear()
        self.toggle_typing()
        self.submit(text)

    def get_agent(self) -> Agent:
        if self.agent is None:
            self.agent = Agent(self.bridge.event.emit, self.ask, self.bridge.dodge.emit,
                               model=self.store.value("model", "sonnet"),
                               effort=self.store.value("effort", "low"),
                               ask_all=self.store.value("ask_all", False, bool))
        return self.agent

    def submit(self, text: str):
        text = text.strip()
        if not text:
            return
        self.speech.stop()
        self.log("you", text)
        self.say(f"“{text}”")
        if self.running:
            self.agent.add_instruction(text)
            return
        agent = self.get_agent()
        self.clear_marks()
        self.running = self.voice.busy = True
        self._last_said = ""
        self._esc_timer.start()
        self.refresh()
        agent.stop_event.clear()
        threading.Thread(target=self._work, args=(agent, text), daemon=True).start()

    def _work(self, agent: Agent, text: str):
        try:
            agent.run(text)
        except Exception as e:  # last resort: the orb must never stay stuck on "Working"
            self.bridge.event.emit("error", f"Something went wrong: {e}")
        finally:
            self.bridge.finished.emit()

    @Slot(str, str)
    def on_event(self, kind: str, text: str):
        if kind == "status":
            self.refresh(text)
        elif kind == "mark":
            x, y, label = text.split(",", 2)
            self.marks.append(Mark(int(x), int(y), label))
        elif text.strip(" .") == "IGNORE":  # Claude decided the words weren't meant for it
            self.say("")
        elif kind == "done":
            if not self._last_said or not text.endswith(self._last_said):
                self.log("say", text)
            self.say(text)
            if self.store.value("speak", True, bool):
                self.speech.say(text)
        else:
            self._last_said = text
            self.log({"stopped": "note"}.get(kind, kind), text)
            self.say(text)
            if text == SIGN_IN:
                self.on_signed_in(False)

    @Slot()
    def on_finished(self):
        self.close_question()
        self.running = self.voice.busy = False
        self._esc_timer.stop()
        self.side = "center"
        self.place()
        self.refresh()

    def stop(self):
        self.speech.stop()
        if self.running:
            self.agent.stop()
            self.answer(False)
            self.refresh("Stopping")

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
        self.log("note", ("Allowed: " if allowed else "Refused: ") + self.question.text())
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
        self.say("")
        self.get_agent().prepare()

    def open_settings(self):
        self.voice.stop()
        if Settings(self, self.store).exec():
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
    logging.getLogger("swarhasta").addHandler(timing)
    logging.getLogger("swarhasta").setLevel(logging.INFO)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        os.environ.pop(name, None)  # either one would be billed instead of using the plan
    app = QApplication(sys.argv)
    app.setApplicationName(NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(STYLE)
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
    if not hotkeys.add(TALK, CTRL_SPACE[1], CTRL_SPACE[0]):
        panel.on_event("error", "Another app is using Ctrl+Space. Click the orb to talk instead.")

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

    panel.say("Press Ctrl+Space and tell me what to do. I send screenshots to Claude while I work, and I ask "
              "before I send, delete or buy.")
    panel.summon()
    panel.check_sign_in()
    panel.voice.warm_up()
    threading.Thread(target=screen.load_apps, daemon=True).start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
