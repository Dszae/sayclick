"""Real mouse and keyboard, in a throwaway window. Takes over the mouse for about 10 seconds.

Run it on purpose:  uv run pytest tests/test_desktop.py --desktop
"""

import ctypes
import json
import subprocess
import sys
import time

import pytest
import uiautomation as auto

from swarhasta import screen
from swarhasta.agent import Agent

TARGET = r"""
import json, sys
from PySide6.QtCore import Qt
from PySide6.QtWidgets import *
app = QApplication([])
box = QWidget(None, Qt.WindowType.WindowStaysOnTopHint); box.setWindowTitle("Swarhasta test target")
state = {"count": 0, "sent": 0, "text": "", "scroll": 0}
def save(): open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(state))
def bump(key): state[key] += 1; save()
lay = QVBoxLayout(box)
count, send = QPushButton("Count"), QPushButton("Send message")
edit, secret = QTextEdit(), QLineEdit(); edit.setAccessibleName("Notes"); secret.setAccessibleName("Secret")
secret.setEchoMode(QLineEdit.EchoMode.Password)
count.clicked.connect(lambda: bump("count")); send.clicked.connect(lambda: bump("sent"))
edit.textChanged.connect(lambda: (state.update(text=edit.toPlainText()), save()))
edit.verticalScrollBar().valueChanged.connect(lambda v: (state.update(scroll=v), save()))
for x in (count, send, edit, secret): lay.addWidget(x)
box.setGeometry(200, 200, 420, 320); box.show(); save()
app.exec()
"""


def idle_seconds() -> float:
    info = (ctypes.c_uint * 2)(8, 0)
    screen.user32.GetLastInputInfo(ctypes.byref(info))
    return ((screen.kernel32.GetTickCount() - info[1]) & 0xFFFFFFFF) / 1000


@pytest.fixture(scope="module", autouse=True)
def nobody_is_typing():
    end = time.monotonic() + 40
    while idle_seconds() < 20:
        if time.monotonic() > end:
            pytest.skip("Someone is using this PC. Leave the mouse and keyboard alone and run this again.")
        time.sleep(0.5)


@pytest.fixture
def target(tmp_path):
    state = tmp_path / "state.json"
    process = subprocess.Popen([sys.executable, "-c", TARGET, str(state)])
    window = auto.WindowControl(searchDepth=1, Name="Swarhasta test target")
    assert window.Exists(15)

    def spot(name):
        found = next(c for c, _ in auto.WalkControl(window) if c.Name == name)
        r = found.BoundingRectangle
        return list(screen.to_shot((r.left + r.right) // 2, (r.top + r.bottom) // 2))

    yield spot, lambda: json.loads(state.read_text(encoding="utf-8"))
    process.kill()
    process.wait()


def run(batches, allow):
    asked = []
    agent = Agent(lambda *_: None, lambda q: asked.append(q) or allow)
    out = [agent._hands.submit(agent._act, batch).result() for batch in batches]
    agent.close()
    time.sleep(0.2)
    return out, asked


def do(action, /, **args):
    return {"do": action, **args}


def words(content):
    return "\n".join(b["text"] for b in content if b["type"] == "text")


def test_click_type_and_refused_send(target):
    spot, state = target
    typed = "Hello नेपाल 👋 (a+b)=50%\nline two"
    out, asked = run([
        [do("left_click", coordinate=spot("Count")), do("left_click", coordinate=spot("Notes")),
         do("type", text=typed), do("key", text="ctrl+Home"), do("key", text="X", repeat=2)],
        [do("read_window")],
        [do("left_click", coordinate=spot("Send message"))]], allow=False)
    assert "FAILED" not in words(out[0]), words(out[0])
    assert state() | {"scroll": 0} == {"count": 1, "sent": 0, "text": "XX" + typed, "scroll": 0}
    assert len(asked) == 1 and "Send message" in asked[0]
    assert 'Button "Count"' in words(out[1]) and 'Button "Send message"' in words(out[1])


def test_allowed_send_and_password_block(target):
    spot, state = target
    out, asked = run([[do("left_click", coordinate=spot("Send message"))],
                      [do("left_click", coordinate=spot("Secret")), do("type", text="hunter2")]], allow=True)
    assert state()["sent"] == 1 and len(asked) == 1, words(out[0])
    assert "1. left_click: OK" in words(out[1]) and "password" in words(out[1])


def test_scroll_and_zoom(target):
    spot, state = target
    x, y = spot("Notes")
    out, _ = run([[
        do("left_click", coordinate=[x, y]), do("type", text="\n".join(str(i) for i in range(40))),
        do("key", text="ctrl+Home"), do("scroll", coordinate=[x, y], scroll_direction="down", scroll_amount=3),
        do("zoom", region=[x - 60, y - 20, x + 60, y + 20])]], allow=False)
    assert "FAILED" not in words(out[0]), words(out[0])
    assert state()["scroll"] > 0 and out[0][-1]["type"] == "image"
