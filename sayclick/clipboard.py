"""Recent copies, only while the user has switched this on. Kept in memory, never written to disk."""

import os
from collections import deque

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QGuiApplication

from . import safety, screen, store

LIMIT = 20
JOBS = {
    "summarize": "Summarise this text in a few plain sentences, in the language it's written in.",
    "rewrite": "Rewrite this text so it's clearer and reads naturally. Keep the meaning, language and tone.",
    "translate": "Translate this text into {to}. Keep names and code as they are.",
    "format": "Tidy this text: fix line breaks, spacing, lists and indentation. Don't change any words.",
    "explain": "Explain this simply. If it's code, say what it does, step by step, and point out any mistakes.",
}
WORDS = {"summarise": "summarize", "tidy": "format", "tidy up": "format", "clean up": "format"}


def job(name: str, extra: str = "") -> str:
    """The instruction for a clipboard request, such as ("translate", "to Nepali")."""
    name = WORDS.get(name, name)
    extra = extra.strip()
    if name == "translate":
        words = extra.split()
        return JOBS[name].format(to=" ".join(words[1:] if words[:1] in (["to"], ["into"], ["in"]) else words) or "English")
    return JOBS[name] + (f" The user adds: {extra}." if extra else "")


def refused(text: str, formats: list[str], front: str) -> str | None:
    """Why this copy must not be kept, or None."""
    marks = " ".join(formats)
    # Password managers put these on the clipboard to ask programs like this one to look away.
    if any(m in marks for m in ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
                                "Clipboard Viewer Ignore")):
        return "marked as private"
    if front in safety.PRIVATE_APPS:
        return "from a password manager"
    if store.looks_secret(text):
        return "looks like a password or key"
    return None


class Clipboard(QObject):
    changed = Signal()

    def __init__(self, board=None):
        super().__init__()
        self.board = board or QGuiApplication.clipboard()
        self.entries: deque[str] = deque(maxlen=LIMIT)
        self.on = False

    def set_on(self, on: bool) -> None:
        if on == self.on:
            return
        self.on = on
        if on:
            self.board.dataChanged.connect(self._copied)
        else:
            self.board.dataChanged.disconnect(self._copied)
            self.clear()

    def _copied(self) -> None:
        front = screen.foreground()
        if self.on and front.pid != os.getpid():
            text, _ = self.read(front.process)
            if text:
                if text in self.entries:
                    self.entries.remove(text)
                self.entries.appendleft(text)
                self.changed.emit()

    def read(self, front: str = "") -> tuple[str, str]:
        """(text, why it can't be used). Called when the user asks, or on a copy while history is on."""
        data = self.board.mimeData()
        if data is None or not data.hasText() or not data.text().strip():
            return "", "There's no text on the clipboard."
        text = data.text()[:50_000]
        why = refused(text, data.formats(), front)
        return ("", f"I left that alone because it's {why}." if why != "looks like a password or key"
                else "I left that alone because it looks like a password or key.") if why else (text, "")

    def copy(self, text: str) -> None:
        self.board.setText(text)

    def clear(self) -> None:
        self.entries.clear()
        self.changed.emit()
