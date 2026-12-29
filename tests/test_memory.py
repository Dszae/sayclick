"""Workflows, commands, words, the queue, history, and what sentences mean. No Windows, no Qt."""

import json

import pytest

from sayclick import store
from sayclick.conversation import changed_words, plain, split_tasks, understand
from sayclick.history import History
from sayclick.tasks import DONE, FAILED, PENDING, SKIPPED, WAITING, Task, TaskQueue
from sayclick.voice import hint, nepali_or_english
from sayclick.workflows import Command, Invalid, Library, Workflow, check_step, fill

OPEN = {"do": "open_app", "name": "Notepad"}


@pytest.fixture
def lib(tmp_path):
    return Library(tmp_path / "library.json")


# ------------------------------------------------------------ workflows and commands

def test_workflow_survives_a_restart_and_can_change(lib):
    wf = Workflow("Coding workspace", [OPEN, {"do": "task", "text": "open {project}"}], {"project": "sayclick", "old": "x"})
    lib.put_workflow(wf)
    lib.put_command(Command("Start my coding setup", ["coding time"], "Coding workspace"))
    again = Library(lib.path)
    assert again.workflows == [Workflow("Coding workspace", wf.steps, {"project": "sayclick"})]
    again.put_workflow(Workflow("Work", [OPEN]), again.workflows[0])
    assert again.commands[0].workflow == "Work"  # commands follow the new name
    again.delete_workflow(again.workflows[0])
    assert Library(lib.path).workflows == [] and Library(lib.path).commands == []


def test_changed_steps_need_a_new_ok(lib):
    lib.put_workflow(Workflow("Work", [OPEN], approved=True))
    wf = lib.workflows[0]
    assert not wf.approved  # nobody can save something as already approved
    lib.approve(wf)
    lib.put_workflow(Workflow("Job", [dict(OPEN)], approved=True), wf)
    assert lib.workflows[0].approved  # only the name changed
    lib.put_workflow(Workflow("Job", [OPEN, {"do": "key", "text": "delete"}], approved=True), lib.workflows[0])
    assert not lib.workflows[0].approved


@pytest.mark.parametrize("step", [
    {"do": "format_disk"}, {"do": "open_app"}, {"do": "wait", "duration": 900}, {"do": "wait", "duration": "5"},
    {"do": "scroll", "scroll_direction": "sideways"}, {"do": "left_click", "name": "x", "unsure": "You clicked a pane"},
    {"do": "type", "text": "password: hunter2"}])
def test_bad_steps_are_not_saved(lib, step):
    with pytest.raises(Invalid):
        lib.put_workflow(Workflow("Work", [step]))
    assert lib.workflows == [] and not lib.path.exists()


def test_phrases_match_the_way_people_talk(lib):
    lib.put_workflow(Workflow("Study workspace", [OPEN]))
    lib.put_command(Command("Open project {name}", workflow="Study workspace"))
    lib.put_command(Command("मेरो काम सुरु गर", action={"do": "open_url", "url": "google.com/search?q=x"}))
    for said in ("study workspace", "Run my study workspace.", "please start the study workspace", "Study, workspace!"):
        assert lib.match(said)[0].name == "Study workspace", said
    assert lib.match("open my project Say Click.")[2] == {"name": "Say Click"}
    assert lib.match("मेरो काम सुरु गर।")[1]["do"] == "open_url"
    for said in ("study workspaces", "what is my study workspace", "मेरो काम सुरु गरा"):
        assert lib.match(said) is None, said


def test_duplicates_and_control_words_are_refused(lib):
    lib.put_workflow(Workflow("Morning routine", [OPEN]))
    lib.put_command(Command("start the day", ["good morning"], "Morning routine"))
    for command in (Command("My morning routine!", action=OPEN), Command("Good morning", action=OPEN),
                    Command("stop", action=OPEN), Command("a", ["A."], action=OPEN), Command("x y", ["X, y"], action=OPEN),
                    Command("go", workflow="Nothing"), Command("go")):
        with pytest.raises(Invalid):
            lib.put_command(command)
    lib.put_command(Command("start the day", ["wake up"], action=OPEN), lib.commands[0])  # editing isn't a clash with itself
    assert len(lib.commands) == 1


def test_values_go_only_where_they_belong():
    step = {"do": "type", "text": "if (a) {return {name}}"}
    assert fill(step, {"name": "x"})["text"] == "if (a) {return x}"
    assert fill({"do": "open_url", "url": "g.com/?q={q}"}, {"q": "a b&c"})["url"] == "g.com/?q=a+b%26c"


def test_word_fixes_change_whole_words_only(lib):
    lib.put_word("cloud", "Claude")
    lib.put_word("काम", "काठमाडौं")
    assert lib.fix("Ask Cloud about icloud and clouds") == "Ask Claude about icloud and clouds"
    assert lib.fix("काम कामको") == "काठमाडौं कामको"
    with pytest.raises(Invalid):
        lib.put_word("stop", "go")
    assert lib.fix("stop") == "stop"


def test_a_damaged_file_is_set_aside(tmp_path):
    (tmp_path / "library.json").write_text("{oops", "utf-8")
    assert Library(tmp_path / "library.json").workflows == []
    assert (tmp_path / "library.damaged.json").read_text("utf-8") == "{oops"


@pytest.mark.parametrize("text, secret", [
    ("sk-ant-api03-abcdefghijklmnop1234", True), ("password: hunter2", True), ("4111 1111 1111 1111", True),
    ("Xk9#mQ2$vL7pR", True), ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0", True), ("Hello there", False),
    ("1234 5678 9012 3456", False), ("https://github.com/Dszae/sayclick", False), ("नेपाली पाठ", False),
    ("C:\\Users\\Someone\\Project1", False), ("internationalization", False)])
def test_secrets_are_spotted(text, secret):
    assert store.looks_secret(text) == secret


# ------------------------------------------------------------ the queue

def test_queue_runs_in_order_and_waits_after_a_failure():
    q = TaskQueue()
    q.add(Task("a"), Task("b"), Task("c"))
    assert q.begin().text == "a" and q.begin() is None  # one at a time
    q.finish(DONE)
    assert q.progress == (2, 3) and q.begin().text == "b"
    q.finish(FAILED, "no window")
    assert q.begin() is None and q.blocked.note == "no window"
    q.retry()
    assert q.begin().text == "b"
    q.finish(FAILED)
    q.skip()
    assert q.begin().text == "c"
    q.finish(DONE)
    assert [t.status for t in q.tasks] == [DONE, SKIPPED, DONE]
    q.add(Task("new"))
    assert [t.text for t in q.tasks] == ["new"]


def test_only_waiting_tasks_can_be_changed():
    q = TaskQueue()
    a, b, c = Task("a"), Task("b", workflow="W"), Task("c")
    q.add(a, b, c)
    q.begin()
    assert not q.edit(a.ident, "x") and not q.remove(a.ident) and not q.move(b.ident, -1)
    assert q.edit(b.ident, "b2") and b.workflow == "" and not q.edit(b.ident, "  ")
    assert q.move(c.ident, -1) and [t.text for t in q.tasks] == ["a", "c", "b2"]
    assert q.remove(c.ident)
    q.clear()
    assert q.tasks == [a]


# ------------------------------------------------------------ what a sentence means

def test_nepali_control_words_survive_cleaning():
    assert plain("रोक्नुहोस्!") == "रोक्नुहोस्" and plain("Don’t!") == "don't"
    assert understand("रोक्नुहोस्।", running=True)[0] == "stop"


@pytest.mark.parametrize("said, state, meant", [
    ("Stop.", {"running": True}, "stop"), ("Stop", {}, "say"), ("Stop the music", {"running": True}, "say"),
    ("Pause", {"running": True}, "pause"), ("Pause", {}, "say"), ("Continue", {"running": True, "paused": True}, "resume"),
    ("Continue.", {"blocked": True}, "retry"), ("Try again", {"blocked": True}, "retry"), ("Try again", {}, "again"),
    ("Skip it", {"blocked": True}, "skip"), ("Cancel the last action.", {}, "undo"), ("Undo that", {"running": True}, "undo"),
    ("Explain what you're doing", {"running": True}, "explain"), ("No, that's not what I meant", {}, "wrong"),
    ("Click the other one.", {"running": True}, "wrong"), ("होइन, अर्को", {}, "wrong"),
    ("Notepad please", {}, "say"), ("November report", {}, "say"), ("Wrongful termination letter", {}, "say"),
    ("Then open Chrome", {"running": True}, "later"), ("Focus mode off", {}, "focus"), ("Cancel everything", {}, "cancel_all"),
    ("Watch me", {}, "teach"), ("Stop teaching", {"teaching": True}, "teach_end"), ("Save that as morning setup", {}, "save"),
    ("Summarize what I just copied", {}, "clipboard"), ("Translate the selected text to Nepali", {}, "clipboard")])
def test_understanding(said, state, meant):
    assert understand(said, **state)[0] == meant


def test_details_are_kept():
    assert understand("Save this as a workflow called Morning setup") == ("save", "morning setup")
    assert understand("Translate the selected text to Nepali") == ("clipboard", "translate|selected text|to nepali")
    assert understand("Then open Chrome", running=True) == ("later", "open Chrome")


@pytest.mark.parametrize("said, tasks", [
    ("Open Chrome, search for my university website, open VS Code, and prepare my Python workspace.",
     ["Open Chrome", "search for my university website", "open VS Code", "prepare my Python workspace"]),
    ("Open Notepad and write a shopping list with milk, eggs, and bread", None),
    ("open Notepad, type hello and save it", None),
    ("search YouTube for songs and play the first one", None),
    ("Open Notepad then open Chrome", ["Open Notepad", "open Chrome"]),
    ("Write “open the door, open the window, then open a book” in Notepad", None),
    ("Write to Ram that he should open the shop, close the gate, and check the stock", None),
    ("Open Chrome. Then close Notepad.", ["Open Chrome", "close Notepad"]),
    ("1. open Chrome\n2. open Notepad", ["open Chrome", "open Notepad"]),
    ("क्रोम खोल त्यसपछि नोटप्याड खोल", ["क्रोम खोल", "नोटप्याड खोल"])])
def test_splitting(said, tasks):
    assert split_tasks(said) == (tasks or [said])


def test_only_a_small_correction_is_worth_remembering():
    assert changed_words("open cloud code now", "open Claude Code now") == ("cloud code", "Claude Code")
    assert changed_words("open it", "please write a long letter to my friend") is None
    assert changed_words("open it", "open it") is None


# ------------------------------------------------------------ history and languages

def test_history_stays_in_memory_unless_asked(tmp_path):
    path = tmp_path / "history.jsonl"
    h = History(path)
    h.add("heard", "hello")
    assert not path.exists()
    h.set_keep(True)
    h.add("done", "नमस्ते")
    path.write_text(path.read_text("utf-8") + "{half a li", "utf-8")
    assert [e["text"] for e in History(path, True).entries] == ["hello", "नमस्ते"]
    h.clear()
    assert not path.exists() and not h.entries
    h.add("done", "x")
    h.set_keep(False)
    assert not path.exists()


def test_nepali_heard_as_a_neighbour_is_still_nepali():
    assert nepali_or_english([("hi", 0.5), ("en", 0.3), ("ne", 0.1)]) == "ne"
    assert nepali_or_english([("en", 0.6), ("hi", 0.3)]) == "en"
    assert nepali_or_english([("ko", 0.9)]) == "en"


def test_the_users_own_names_come_first_and_the_hint_stays_short():
    words = hint(["Sankalpa"] + [f"App {i}" for i in range(200)])
    assert words.startswith("Sankalpa") and len(words) <= 400


def test_library_file_is_readable(lib):
    lib.put_word("a b", "नेपाल")
    assert json.loads(lib.path.read_text("utf-8"))["words"] == {"a b": "नेपाल"} and "नेपाल" in lib.path.read_text("utf-8")
    check_step(OPEN)
    assert WAITING != PENDING


def test_history_leaves_out_text_quoted_in_questions_and_steps(tmp_path):
    from sayclick import safety
    from sayclick.agent import describe
    from sayclick.screen import Element, Window
    from sayclick.workflows import describe_step
    edit, h = Element("", "Edit"), History(tmp_path / "h")
    secret = "my secret\nplan ”quoted” here"
    asks = [safety.review_keys({0x0D}, secret, edit, Window(1, 1, process, "", title)) for process, title in (
        ("cmd.exe", "x"), ("searchhost.exe", "Search"), ("chrome.exe", "WhatsApp"))]
    for said in (*asks, describe("type", {"text": secret}), f"1. {describe_step({'do': 'type', 'text': secret})}\n2. Open Notepad"):
        h.add("approval", f"Allowed: {said}")
    assert len(h.entries) == 5 and not any("secret" in e["text"] or "plan" in e["text"] for e in h.entries), h.entries
    assert "Open Notepad" in h.entries[-1]["text"]
