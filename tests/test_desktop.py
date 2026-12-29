"""Real mouse and keyboard, in a throwaway window. Takes over the mouse for about 10 seconds.

Run it on purpose:  uv run pytest tests/test_desktop.py --desktop
"""

import ctypes
import json
import os
import subprocess
import sys
import time

import pytest
import uiautomation as auto

from sayclick import screen, teach
from sayclick.agent import Agent

TARGET = r"""
import json, sys
from PySide6.QtCore import Qt
from PySide6.QtWidgets import *
app = QApplication([])
box = QWidget(None, Qt.WindowType.WindowStaysOnTopHint); box.setWindowTitle("SayClick test target")
state = {"count": 0, "sent": 0, "text": "", "scroll": 0, "dark": False}
def save(): open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(state))
def bump(key): state[key] += 1; save()
lay = QVBoxLayout(box)
count, send = QPushButton("Count"), QPushButton("Send message")
edit, secret = QTextEdit(), QLineEdit(); edit.setAccessibleName("Notes"); secret.setAccessibleName("Secret")
secret.setEchoMode(QLineEdit.EchoMode.Password)
count.clicked.connect(lambda: bump("count")); send.clicked.connect(lambda: bump("sent"))
edit.textChanged.connect(lambda: (state.update(text=edit.toPlainText()), save()))
edit.verticalScrollBar().valueChanged.connect(lambda v: (state.update(scroll=v), save()))
dark = QCheckBox("Dark mode"); dark.toggled.connect(lambda v: (state.update(dark=v), save()))
for x in (count, send, edit, secret, dark): lay.addWidget(x)
box.setGeometry(200, 200, 420, 360); box.show(); save()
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
    process = subprocess.Popen([sys.executable, "-c", TARGET, str(state)],
                               env=os.environ | {"QT_QPA_PLATFORM": "windows"})  # conftest hides everyone else's
    window = auto.WindowControl(searchDepth=1, Name="SayClick test target")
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
    assert state() | {"scroll": 0} == {"count": 1, "sent": 0, "text": "XX" + typed, "scroll": 0, "dark": False}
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


def test_click_by_name_and_undo(target):
    _, state = target
    agent = Agent(lambda *_: None, lambda q: False)
    act = lambda *batch: agent._hands.submit(agent._act, list(batch)).result()
    out = act(do("left_click", name="Dark mode"), do("left_click", name="Notes"), do("type", text="hello"))
    assert "FAILED" not in words(out), words(out)
    time.sleep(0.2)
    assert state()["dark"] and state()["text"] == "hello"
    assert agent.undo() == "done"
    time.sleep(0.2)
    assert state()["text"] == ""
    agent.actions.pop()  # the click into the text box has nothing to undo
    assert agent.undo() == "done"
    time.sleep(0.2)
    assert not state()["dark"]
    assert "Nothing" in words(act(do("left_click", name="Zebra crossing")))
    agent.close()


def test_teach_then_repeat(target):
    """Watch a demonstration through the real hooks, then run what was learned."""
    spot, state = target
    front = screen.foreground()
    learner = teach.Recorder(test=True)
    assert learner.start()
    try:
        for name in ("Count", "Notes"):
            screen.move(*screen.to_screen(spot(name)))
            screen.click()
            time.sleep(0.5)
        screen.type_text("नमस्ते hi", lambda: False)
        time.sleep(0.4)
        screen.press("ctrl+a")
        time.sleep(0.3)
        screen.move(*screen.to_screen(spot("Secret")))
        screen.click()
        time.sleep(0.4)
        screen.type_text("hunter2", lambda: False)
        time.sleep(0.4)
    finally:
        steps = learner.stop()
    assert not any("hunter" in str(s) for s in steps)
    assert [s["do"] for s in steps[1:]] == ["left_click", "left_click", "type", "key", "left_click", "you"], steps
    assert steps[1]["name"] == "Count" and steps[3]["text"] == "नमस्ते hi" and steps[4]["text"] == "ctrl+a"
    assert all(s["app"] == front.process for s in steps[1:6]) and not any(s.get("unsure") for s in steps), steps

    asked = []
    agent = Agent(lambda *_: None, lambda q: asked.append(q) or True)
    assert agent.run_steps("Taught", steps[1:]) == "done"
    agent.close()
    time.sleep(0.2)
    assert state()["count"] == 2 and state()["text"] == "नमस्ते hiनमस्ते hi" and "Your turn" in asked[-1]
