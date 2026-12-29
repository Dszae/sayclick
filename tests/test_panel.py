"""The orb, the queue behind it, the library window, the clipboard and Teach Mode's note-taking. No real input."""

import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QMimeData, QSettings
from PySide6.QtWidgets import QApplication

from sayclick import app as app_module
from sayclick import clipboard, safety, screen, teach
from sayclick.app import Hotkeys, Panel
from sayclick.library import StepDialog
from sayclick.recovery import Action
from sayclick.screen import Element, Window
from sayclick.workflows import Command, Workflow

NOTEPAD = Window(5, 77, "notepad.exe", "Notepad", "Untitled - Notepad")
CHROME = Window(6, 78, "chrome.exe", "Chrome_WidgetWin_1", "New Tab - Google Chrome")
OPEN = {"do": "open_app", "name": "Notepad"}


@pytest.fixture(scope="session")
def qt():
    yield QApplication.instance() or QApplication([])


class FakeAgent:
    """Finishes each task with the next scripted outcome."""

    def __init__(self, emit, ask, *_, **__):
        self.emit, self.ask, self.ran, self.told, self.outcomes = emit, ask, [], [], []
        self.stop_event, self.actions, self.task_actions = threading.Event(), [], []
        self.failed_step, self.why, self.paused, self.ignored = None, "", False, False
        self.gate = threading.Event()
        self.gate.set()

    def _finish(self, what):
        self.ran.append(what)
        self.gate.wait(5)
        self.task_actions = [Action("open_app", {"name": "Notepad"}, "Opening Notepad", "explorer.exe", 1, finished=True)]
        self.actions += self.task_actions
        outcome = "stopped" if self.stop_event.is_set() else self.outcomes.pop(0) if self.outcomes else "done"
        self.emit("done" if outcome == "done" else "error", f"{outcome}: {what}")
        return outcome

    def run(self, text, region=None):
        return self._finish(text if region is None else (text, region))

    def run_steps(self, name, steps, start=0, unsure=False):
        self.failed_step = (1, True) if self.outcomes[:1] == ["failed"] else None
        return self._finish((name, [s.get("text") or s.get("name") for s in steps], start, unsure))

    def add_instruction(self, text, urgent=False):
        self.told.append((text, urgent))

    def transform(self, instruction, text):
        self.ran.append(instruction)
        return text.upper()

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self):
        self.stop_event.set()
        self.gate.set()

    def prepare(self):
        pass

    close = prepare


@pytest.fixture
def panel(qt, tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "Agent", FakeAgent)
    monkeypatch.setattr(Hotkeys, "add", lambda *_: True)
    monkeypatch.setattr(Hotkeys, "remove", lambda *_: None)
    monkeypatch.setattr(screen, "focus", lambda _: None)
    monkeypatch.setattr(screen, "foreground", lambda: NOTEPAD)
    store = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    store.setValue("speak", False)
    p = Panel(store, tmp_path)
    p.get_agent()
    yield p
    p.stop()
    settle(qt, lambda: not p.running)
    p.clip.set_on(False)
    if p.hub:
        p.hub.close()
    p.close()


def settle(qt, done, seconds=5):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "timed out"
        qt.processEvents()
        time.sleep(0.005)
    qt.processEvents()


def idle(qt, p):
    settle(qt, lambda: not p.running)


# ------------------------------------------------------------ queue and corrections

def test_several_tasks_run_one_after_another(qt, panel):
    panel.on_heard("Open Chrome, search for my university website, open VS Code, and prepare my Python workspace.")
    idle(qt, panel)
    assert panel.agent.ran == ["Open Chrome", "search for my university website", "open VS Code", "prepare my Python workspace"]
    assert {t.status for t in panel.queue.tasks} == {"done"}
    assert [e["kind"] for e in panel.activity.entries].count("done") == 4


def test_failure_holds_the_rest_until_the_user_decides(qt, panel):
    panel.agent.outcomes = ["done", "failed"]
    panel.handle("open Chrome, open Word, open Paint")
    idle(qt, panel)
    assert len(panel.agent.ran) == 2 and not panel.recover.isHidden()
    panel.on_heard("Try again.")
    idle(qt, panel)
    second = panel.agent.ran[2]
    assert second.startswith("open Word") and "another try" in second and "failed: open Word" in second
    assert panel.agent.ran[3] == "open Paint"


def test_stop_holds_the_queue_and_skip_moves_on(qt, panel):
    panel.agent.gate.clear()
    panel.handle("open Chrome, open Word, open Paint")
    settle(qt, lambda: panel.agent.ran)
    panel.on_heard("Stop.")
    idle(qt, panel)
    assert panel.agent.ran == ["open Chrome"] and len(panel.queue.pending) == 2
    panel.on_heard("skip it")
    idle(qt, panel)
    assert panel.agent.ran == ["open Chrome", "open Word", "open Paint"]


def test_speaking_during_a_task(qt, panel):
    panel.agent.gate.clear()
    panel.handle("write a letter")
    settle(qt, lambda: panel.agent.ran)
    panel.on_heard("make it shorter")
    panel.on_heard("no, the other one")
    panel.on_heard("then open Chrome")
    panel.on_heard("pause")
    assert panel.agent.paused and panel.status.text().endswith("Paused")
    panel.on_heard("continue")
    assert not panel.agent.paused
    assert panel.agent.told[0] == ("make it shorter", False)
    assert panel.agent.told[1][1] and "correcting you" in panel.agent.told[1][0]
    panel.agent.gate.set()
    idle(qt, panel)
    assert panel.agent.ran == ["write a letter", "open Chrome"]


def test_an_answer_goes_back_to_the_task_that_asked(qt, panel):
    panel.agent.outcomes = ["waiting"]
    panel.handle("send the report then open Paint")
    idle(qt, panel)
    assert panel.recover.isHidden() and "answer" in panel.status.text()
    panel.on_heard("the March one")
    idle(qt, panel)
    assert panel.agent.ran == ["send the report", "the March one", "open Paint"]


def test_correction_after_the_fact_says_what_was_done(qt, panel):
    panel.handle("open notes")
    idle(qt, panel)
    panel.on_heard("No, that's not what I meant")
    idle(qt, panel)
    assert "Opening Notepad" in panel.agent.ran[1] and "don't repeat it" in panel.agent.ran[1]


def test_focus_mode_ignores_talk_but_not_the_user(qt, panel):
    panel.handle("focus mode on")
    panel.agent.gate.clear()
    panel.handle("write a letter")
    settle(qt, lambda: panel.agent.ran)
    panel.on_heard("what's for dinner tonight")
    assert panel.agent.told == []
    panel.on_heard("Say Click, make it shorter")
    assert panel.agent.told == [("make it shorter", False)]
    panel.on_heard("stop")
    idle(qt, panel)


def test_emergency_stop_with_escape(qt, panel, monkeypatch):
    panel.agent.gate.clear()
    panel.handle("write a letter")
    settle(qt, lambda: panel.agent.ran)
    keys = SimpleNamespace(down=0)
    monkeypatch.setattr(screen, "user32", SimpleNamespace(GetAsyncKeyState=lambda _: keys.down))
    for keys.down in (0x8000, 0, 0x8000):
        panel.watch_escape()
    assert panel.agent.stop_event.is_set()
    monkeypatch.undo()
    idle(qt, panel)


# ------------------------------------------------------------ workflows by voice

def test_workflow_is_previewed_once_then_runs(qt, panel):
    panel.library.put_workflow(Workflow("Open project", [OPEN, {"do": "type", "text": "{name}"}]))
    panel.library.put_command(Command("Work on {name}", workflow="Open project"))
    panel.on_heard("Work on sayclick")
    settle(qt, lambda: not panel.card.isHidden())
    assert "1. Open Notepad" in panel.question.text() and "Type “sayclick”" in panel.question.text()
    panel.on_heard("go ahead")
    idle(qt, panel)
    assert panel.agent.ran == [("Open project", ["Notepad", "sayclick"], 0, False)]
    panel.on_heard("run open project")  # no name given, so it asks
    assert "what should name be" in panel.reply.text()
    panel.on_heard("Other thing")
    idle(qt, panel)
    assert panel.agent.ran[1][1] == ["Notepad", "Other thing"] and panel.card.isHidden()


def test_refusing_the_preview_runs_nothing(qt, panel):
    panel.library.put_workflow(Workflow("Morning setup", [OPEN]))
    panel.on_heard("morning setup")
    settle(qt, lambda: not panel.card.isHidden())
    panel.answer(False)
    idle(qt, panel)
    assert panel.agent.ran == [] and not panel.library.workflows[0].approved


def test_failed_workflow_resumes_at_the_failed_step(qt, panel):
    panel.library.put_workflow(Workflow("Morning setup", [OPEN, {"do": "key", "text": "tab"}]))
    panel.library.approve(panel.library.workflows[0])
    panel.agent.outcomes = ["failed"]
    panel.on_heard("morning setup")
    idle(qt, panel)
    panel.on_heard("continue")
    idle(qt, panel)
    assert [r[2:] for r in panel.agent.ran] == [(0, False), (1, True)]


def test_save_that_as_a_workflow(qt, panel):
    panel.handle("open notepad")
    idle(qt, panel)
    panel.on_heard("Save that as morning setup")
    assert panel.hub.name.text() == "Morning setup" and panel.hub.draft.steps == [OPEN]
    panel.hub.save_workflow()
    assert panel.library.workflow("morning setup").steps == [OPEN]


# ------------------------------------------------------------ hearing

def test_user_can_correct_what_was_heard(qt, panel):
    panel.store.setValue("check_heard", True)
    panel.on_heard("open cloud code")
    assert panel.agent.ran == [] and panel.entry.text() == "open cloud code"
    panel.entry.setText("open Claude code")
    panel.on_typed()
    idle(qt, panel)
    assert panel.agent.ran == ["open Claude code"] and not panel.learn_row.isHidden()
    panel.learn_word()
    panel.store.setValue("check_heard", False)
    panel.on_heard("tell me about cloud")
    idle(qt, panel)
    assert panel.agent.ran[-1] == "tell me about Claude" and "Claude" in panel.voice.names


def test_voice_languages():
    import numpy as np
    from sayclick.voice import Voice
    asked = []

    class Model:
        model = SimpleNamespace(is_multilingual=True, device="cuda")

        def detect_language(self, audio):
            return "hi", 0.6, [("hi", 0.6), ("en", 0.2)]

        def transcribe(self, audio, language=None, **options):
            asked.append((language, options["beam_size"], "Notepad" in options["hotwords"]))
            return [SimpleNamespace(text=" नमस्ते ", no_speech_prob=0)], None
    voice = Voice()
    voice._model = Model()
    for language in ("auto", "en", "ne", "mixed"):
        voice.set_language(language)
        assert voice._transcribe(np.zeros(16000, np.float32)) == "नमस्ते"
    Model.model.is_multilingual = False  # the small English-only fallback
    voice._transcribe(np.zeros(16000, np.float32))
    assert asked == [(None, 1, True), ("en", 1, True), ("ne", 5, True), ("ne", 5, True), ("en", 1, True)]


# ------------------------------------------------------------ clipboard

class Board:
    def __init__(self):
        self.data = QMimeData()
        self.dataChanged = SimpleNamespace(connect=lambda f: setattr(self, "tell", f), disconnect=lambda f: setattr(self, "tell", None))
        self.tell = None

    def mimeData(self):
        return self.data

    def setText(self, text, mark=""):
        self.data = QMimeData()
        self.data.setText(text)
        if mark:
            self.data.setData(f'application/x-qt-windows-mime;value="{mark}"', b"1")
        if self.tell:
            self.tell()


def test_clipboard_is_off_until_switched_on_and_skips_secrets(qt, monkeypatch):
    monkeypatch.setattr(screen, "foreground", lambda: NOTEPAD)
    board = Board()
    clip = clipboard.Clipboard(board)
    board.setText("before")
    assert not clip.entries and board.tell is None
    clip.set_on(True)
    for words, mark in (("one", ""), ("two", ""), ("one", ""), ("password: hunter2", ""),
                        ("hidden", "ExcludeClipboardContentFromMonitorProcessing"), ("  ", "")):
        board.setText(words, mark)
    assert list(clip.entries) == ["one", "two"]
    monkeypatch.setattr(screen, "foreground", lambda: Window(1, 1, "bitwarden.exe", "", ""))
    board.setText("from a password manager")
    assert len(clip.entries) == 2
    clip.set_on(False)
    assert not clip.entries and board.tell is None


def test_clipboard_jobs(qt, panel):
    panel.clip.board = Board()
    panel.clip.board.setText("hello")
    panel.on_heard("Translate the clipboard to Nepali")
    idle(qt, panel)
    assert "into nepali" in panel.agent.ran[0] and panel.reply.text() == "HELLO" and not panel.copy_row.isHidden()
    panel.copy_result()
    assert panel.clip.board.data.text() == "HELLO"
    panel.clip.board.setText("sk-ant-REDACTED")
    panel.on_heard("Summarize the clipboard")
    assert "password or key" in panel.reply.text() and len(panel.agent.ran) == 1


def test_selected_text_is_never_copied_in_a_terminal(panel, monkeypatch):
    monkeypatch.setattr(screen, "foreground", lambda: Window(1, 1, "windowsterminal.exe", "", ""))
    monkeypatch.setattr(screen, "press", lambda _: pytest.fail("pressed a key"))
    panel.on_heard("Explain the selected text")
    assert "terminal" in panel.reply.text()


# ------------------------------------------------------------ Teach Mode

def test_lesson_becomes_steps():
    lesson = teach.Lesson({CHROME.hwnd})
    lesson.click("left", Element("File", "MenuItem"), NOTEPAD, (10, 10), 1.0)
    lesson.click("left", Element("a.txt", "ListItem", ident="i1"), NOTEPAD, (50, 90), 5.0, 2, 3)
    lesson.click("left", Element("a.txt", "ListItem"), NOTEPAD, (51, 90), 5.2)
    lesson.type("hello", Element("Text", "Document"), NOTEPAD)
    lesson.key("ctrl+s", Element("Text", "Document"), NOTEPAD)
    lesson.scroll("down", CHROME)
    lesson.scroll("down", CHROME)
    assert lesson.steps == [
        {"do": "open_app", "name": "Notepad"},
        {"do": "left_click", "name": "File", "kind": "MenuItem", "app": "notepad.exe"},
        {"do": "double_click", "name": "a.txt", "kind": "ListItem", "app": "notepad.exe", "ident": "i1", "nth": 2, "count": 3},
        {"do": "type", "text": "hello", "app": "notepad.exe"}, {"do": "key", "text": "ctrl+s", "app": "notepad.exe"},
        {"do": "switch_app", "name": "Google Chrome"},
        {"do": "scroll", "scroll_direction": "down", "scroll_amount": 2, "app": "chrome.exe"}]


def test_lesson_never_keeps_private_text():
    lesson = teach.Lesson()
    lesson.type("hunter2", Element("Password", "Edit", password=True), CHROME)
    lesson.type("123456", Element("Verification code", "Edit"), CHROME)
    lesson.type("sk-ant-REDACTED", Element("Notes", "Edit"), CHROME)
    assert [s["do"] for s in lesson.steps[1:]] == ["you"] * 3
    assert not any(word in str(lesson.steps) for word in ("hunter2", "123456", "sk-ant"))


def test_lesson_asks_about_what_it_could_not_identify():
    lesson = teach.Lesson()
    lesson.click("left", Element("", "Pane"), NOTEPAD, (1, 1), 1)
    lesson.click("left", Element("Delete", "Button"), NOTEPAD, (99, 1), 9, 0, 4)
    lesson.type(None, Element("Canvas", "Edit"), NOTEPAD)
    lesson.type("half", Element("Text", "Edit"), NOTEPAD, sure=False)
    assert all(s.get("unsure") for s in lesson.steps[1:]) and "one of 4" in lesson.steps[2]["unsure"]


def test_an_address_becomes_a_website():
    lesson, bar = teach.Lesson({CHROME.hwnd}), Element("Address and search bar", "Edit")
    lesson.click("left", bar, CHROME, (1, 1), 1)
    lesson.type("github.com/Dszae", bar, CHROME)
    lesson.key("return", bar, CHROME)
    assert lesson.steps[1:] == [{"do": "open_url", "url": "github.com/Dszae"}]


def test_ordinary_keys_are_never_named():
    plain_keys = [teach.name_key(vk, False, False, shift, False) for vk in (*range(0x30, 0x5B), 0x08, 0x20, 0xBA) for shift in (0, 1)]
    assert set(plain_keys) == {None}
    assert teach.name_key(0x51, True, True, False, False) is None  # AltGr+Q types @ on some keyboards
    assert teach.name_key(0x53, True, False, True, False) == "ctrl+shift+s" and teach.name_key(0x11, True, False, False, False) == ""
    assert teach.name_key(0x5A, True, False, False, True) == ""  # SayClick's own talk shortcut
    assert teach.name_key(0x31, True, False, False, False) == "ctrl+1"  # a browser's, so part of the lesson
    assert all(screen.parse_keys(teach.name_key(vk, True, False, False, False)) for vk in teach.SPECIAL)


@pytest.mark.parametrize("before, after, result", [
    ("", "hi", ("hi", True)), ("ab", "aXb", ("X", True)), ("https://old.com", "new.org", ("new.org", True)),
    ("one two three", "one 2 three", ("2", False)), ("aa", "aaa", ("a", True))])
def test_inserted_text(before, after, result):
    assert teach.inserted(before, after) == result


def test_recorder_reads_the_field_not_the_keys(monkeypatch):
    """Drive the worker directly with the notes the hooks would leave."""
    field = SimpleNamespace(text="", element=Element("Text editor", "Document"))
    monkeypatch.setattr(safety, "check_private", lambda: None)
    monkeypatch.setattr(screen, "foreground", lambda: NOTEPAD)
    monkeypatch.setattr(screen, "focused_element", lambda: field.element)
    monkeypatch.setattr(screen, "focused_field", lambda: ((1,), field.text))
    rec = teach.Recorder()
    rec._handle("idle")
    for field.text in ("न", "नम", "नमस्ते"):
        rec._handle("typing")
    rec._handle("key", "ctrl+s")
    assert [s.get("text") for s in rec.lesson.steps] == [None, "नमस्ते", "ctrl+s"]
    field.element = Element("Password", "Edit", password=True)
    monkeypatch.setattr(screen, "focused_field", lambda: pytest.fail("looked at a password"))
    rec._handle("typing")
    rec._finish_typing()
    assert rec.lesson.steps[-1]["do"] == "you"


# ------------------------------------------------------------ the library window

def test_library_window_edits_everything(qt, panel, monkeypatch):
    hub = panel.open_hub()
    hub._confirm = lambda _: True
    hub.edit_workflow(Workflow("Work", [dict(OPEN), {"do": "type", "text": "{who}"}, {"do": "left_click", "name": "", "unsure": "A pane"}]))
    assert "Needs your help" in hub.step_list.item(2).text()
    hub.save_workflow()
    assert "needs your help" in hub.workflow_problem.text() and not panel.library.workflows
    hub.step_list.setCurrentRow(2)
    hub.delete_step()
    hub.usual.setText("Ram")
    hub.name.setText("Greeting")
    hub.step_list.setCurrentRow(1)
    hub.move_step(-1)
    hub.save_workflow()
    wf = panel.library.workflow("greeting")
    assert [s["do"] for s in wf.steps] == ["type", "open_app"] and wf.params == {"who": "Ram"}

    hub.phrase.setText("Say hello")
    hub.aliases.setText("greet, hi there")
    hub.save_command()
    assert panel.library.commands == [Command("Say hello", ["greet", "hi there"], "Greeting")]
    hub.command_list.setCurrentItem(hub.command_list.topLevelItem(0))
    hub.does.setCurrentIndex(hub.does.findData("open_url"))
    hub.value.setText("github.com")
    hub.save_command()
    assert panel.library.commands[0].action == {"do": "open_url", "url": "github.com"}
    hub.command_list.setCurrentItem(hub.command_list.topLevelItem(0))
    hub.delete_command()
    hub.workflow_list.setCurrentRow(0)
    hub.delete_workflow()
    assert not panel.library.commands and not panel.library.workflows

    panel.activity.add("action", "Clicked")
    for tab in range(6):
        hub.tabs.setCurrentIndex(tab)
    hub.clear_activity()
    assert not panel.activity.entries


def test_step_dialog(qt):
    taught = {"do": "left_click", "name": "Save", "ident": "x", "nth": 2, "count": 3, "app": "notepad.exe"}
    dialog = StepDialog(None, taught)
    dialog.accept()
    assert dialog.step == taught  # nothing learned is lost by looking
    dialog.value.setText("Open")
    dialog.accept()
    assert dialog.step == {"do": "left_click", "name": "Open", "app": "notepad.exe"}
    dialog = StepDialog(None, {"do": "wait", "duration": 1})
    dialog.value.setText("soon")
    dialog.accept()
    assert dialog.problem.text() and dialog.step["duration"] == 1


def test_editing_a_waiting_task_can_make_it_a_workflow(qt, panel):
    panel.library.put_workflow(Workflow("Morning setup", [OPEN]))
    panel.library.approve(panel.library.workflows[0])
    panel.agent.gate.clear()
    panel.handle("open Chrome then open Word")
    settle(qt, lambda: panel.agent.ran)
    panel.edit_task(panel.queue.pending[0].ident, "morning setup")
    panel.agent.gate.set()
    idle(qt, panel)
    assert panel.agent.ran[1][0] == "Morning setup"


def test_every_orb_state_draws(qt, panel):
    for mode in ("idle", "thinking", "acting", "speaking", "asking", "paused", "teaching"):
        panel.orb.set(True, mode, 0.5)
        assert not panel.orb.grab().isNull()
    assert "on" in panel.orb.accessibleDescription()


def test_region_goes_with_the_next_request(qt, panel):
    panel.on_region([1, 2, 30, 40])
    panel.handle("what is this")
    idle(qt, panel)
    panel.handle("and now")
    idle(qt, panel)
    assert panel.agent.ran == [("what is this", [1, 2, 30, 40]), "and now"]


def test_a_new_request_goes_ahead_of_a_stuck_list_without_losing_it(qt, panel):
    panel.agent.outcomes = ["failed"]
    panel.handle("open Chrome then open Word")
    idle(qt, panel)
    panel.handle("what time is it")
    idle(qt, panel)
    assert panel.agent.ran == ["open Chrome", "what time is it"] and [t.text for t in panel.queue.pending] == ["open Word"]
    panel.handle("skip")
    idle(qt, panel)
    assert panel.agent.ran[-1] == "open Word"


def test_talk_in_the_room_is_not_an_answer(qt, panel):
    panel.agent.outcomes = ["waiting"]
    panel.handle("send the report then open Paint")
    idle(qt, panel)
    panel.agent.ignored = True
    panel.on_heard("dinner is ready")
    idle(qt, panel)
    assert panel.queue.blocked.status == "waiting" and "open Paint" not in panel.agent.ran


def test_continue_works_after_stopping_while_paused(qt, panel):
    panel.agent.gate.clear()
    panel.handle("write a letter")
    settle(qt, lambda: panel.agent.ran)
    panel.on_heard("pause")
    panel.on_heard("stop")
    idle(qt, panel)
    panel.on_heard("continue")
    idle(qt, panel)
    assert len(panel.agent.ran) == 2 and panel.agent.ran[1].startswith("write a letter")
