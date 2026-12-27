"""Rules and the agent loop. Nothing here moves the mouse or types."""

import numpy as np
import pytest
from PIL import Image
from conftest import act, text

from swarhasta import agent as agent_module
from swarhasta import safety, screen
from swarhasta.agent import Agent
from swarhasta.screen import ActionError, Element, Window
from swarhasta.voice import RATE, Endpointer, Voice

ENTER, CTRL = 0x0D, 0x11
REAL_PERFORM = agent_module.perform
JPEG = screen._encode(Image.new("RGB", (64, 36), "white"))  # Claude Code drops images that aren't valid
EDIT = Element("", "Edit")


def win(process="notepad.exe", title="Untitled", cls=""):
    return Window(1, 999_999, process, cls, title)


@pytest.mark.parametrize("name", ["Send", "Send (Ctrl+Enter)", "Delete", "Buy now", "Place order", "Don't save",
                                  "Empty Recycle Bin", "Accept all", "Install", "पठाउनुहोस्"])
def test_risky_buttons_ask(name):
    assert safety.review_point(Element(name, "Button"), win())


@pytest.mark.parametrize("name", ["OK", "File", "Search", "Settings", "Sender", "Paypal", "Resend history", "", "Format"])
def test_ordinary_buttons_do_not_ask(name):
    assert safety.review_point(Element(name, "Button"), win()) is None


def test_keyboard_rules():
    keys = safety.review_keys
    assert keys(set(), "hello", EDIT, win()) is None
    assert keys({ENTER}, "hi\n", EDIT, win()) is None
    assert keys({ENTER}, "hi\n", EDIT, win("chrome.exe", "WhatsApp"))
    assert keys({ENTER, CTRL}, "ctrl+Return", EDIT, win())
    assert keys(set(), "dir", EDIT, win("windowsterminal.exe"))
    assert keys(set(), "cmd", EDIT, win("explorer.exe", "Run", "#32770"))
    assert keys({ENTER}, "Return", EDIT, win("searchhost.exe"))
    assert keys({0x2E}, "Delete", Element("photo.jpg", "ListItem"), win("explorer.exe"))
    assert keys({0x2E}, "Delete", EDIT, win()) is None
    assert keys({0x20}, "space", Element("Delete", "Button"), win())
    with pytest.raises(ActionError, match="password"):
        keys(set(), "hunter2", Element("Password", "Edit", password=True), win())


def test_parse_keys():
    assert screen.parse_keys("ctrl+C") == screen.parse_keys("ctrl+c") == [0x11, 0x43]
    assert screen.parse_keys("Return") == [0x0D]
    assert screen.parse_keys("ctrl++") == [0x11, 0xBB]
    assert screen.parse_keys("A") == [0x10, 0x41]
    with pytest.raises(ActionError):
        screen.parse_keys("nonsense")


def test_coordinates():
    width, height = screen.shot_size()
    assert max(width, height) <= 1280
    for point in ((0, 0), (width - 1, height - 1), (width // 2, height // 2)):
        assert screen.to_shot(*screen.to_screen(point)) == point
    with pytest.raises(ActionError):
        screen.to_screen((width, 0))


@pytest.mark.parametrize("url", ["file:///C:/x", "javascript:alert(1)", "ms-settings://x", "https://"])
def test_only_web_addresses_open(url, monkeypatch):
    monkeypatch.setattr(screen.webbrowser, "open", lambda _: pytest.fail("opened"))
    with pytest.raises(ActionError):
        screen.open_url(url)


@pytest.fixture
def by_loudness(monkeypatch):
    """Noise stands in for speech in these tests."""
    monkeypatch.setattr("swarhasta.voice.speech_at_end", lambda audio, new: np.abs(audio[-new:]).max() > 0.1)


def test_background_noise_does_not_hide_the_end():
    fan = np.random.default_rng(0).standard_normal(RATE * 3).astype(np.float32) * 0.05
    ends = Endpointer()
    for i in range(0, len(fan), 1600):
        ends.feed(fan[i:i + 1600])
    assert not ends.heard


def test_voice_stops_after_speech(by_loudness):
    rng = np.random.default_rng(0)
    def sound(level):
        return (rng.standard_normal(RATE // 10) * level).astype(np.float32)
    ends = Endpointer()
    assert not any(ends.feed(sound(0.002)) for _ in range(10))
    assert not any(ends.feed(sound(0.1)) for _ in range(30))
    assert not any(ends.feed(sound(0.002)) for _ in range(3))  # a short pause isn't the end
    assert any(ends.feed(sound(0.002)) for _ in range(8))
    assert ends.heard


def test_microphone_stays_on_between_sentences(monkeypatch, by_loudness):
    rng, voice, sent = np.random.default_rng(0), Voice(), []
    monkeypatch.setattr(voice, "_transcribe", lambda audio: sent.append(len(audio) / RATE))
    voice._ends = Endpointer()

    def play(level, seconds):
        for _ in range(int(seconds * 10)):
            voice.feed((rng.standard_normal(RATE // 10) * level).astype(np.float32))
    for _ in range(2):
        play(0.002, 5)
        play(0.1, 2)
    play(0.002, 2)
    voice.muted = True  # the app is talking: none of this counts
    play(0.1, 2)
    voice.muted = False
    play(0.002, 2)
    voice._ears.shutdown()
    assert len(sent) == 2 and all(2 < s < 4 for s in sent), sent  # quiet lead-in is trimmed


def test_muted_microphone_is_reported_and_recovers(monkeypatch, by_loudness):
    rng, voice, sent, said = np.random.default_rng(0), Voice(), [], []
    monkeypatch.setattr(voice, "_transcribe", sent.append)
    voice.failed.connect(said.append)
    voice._ends = Endpointer()
    for level, seconds in ((0.0003, 10), (0.004, 3), (0.1, 2), (0.004, 2)):  # muted, noisy room, speech, room
        for _ in range(seconds * 10):
            voice.feed((rng.standard_normal(RATE // 10) * level).astype(np.float32))
    voice._ears.shutdown()
    assert len(said) == 1 and "muted" in said[0] and len(sent) == 1


@pytest.fixture
def make(monkeypatch):
    """An agent whose actions are recorded instead of performed."""
    done, events, asked = [], [], []
    monkeypatch.setattr(agent_module, "perform", lambda name, args, *_: done.append(name))
    monkeypatch.setattr(safety, "check_private", lambda: None)
    monkeypatch.setattr(safety, "review", lambda name, args: args.get("risk"))
    monkeypatch.setattr(screen, "screenshot", lambda: JPEG)
    monkeypatch.setattr(screen, "settle", lambda _: None)
    monkeypatch.setattr(screen, "release_all", lambda: None)
    monkeypatch.setattr(screen, "wait_for_change", lambda *_: None)
    monkeypatch.setattr(screen, "focus", lambda _: None)
    monkeypatch.setattr(screen, "cursor", lambda: (5, 5))
    monkeypatch.setattr(screen, "to_screen", tuple)
    monkeypatch.setattr(screen, "window_at", lambda *_: win())
    monkeypatch.setattr(screen, "foreground", lambda: win())
    built = []

    def build(allow=True, **options):
        options.setdefault("env", {"ANTHROPIC_BASE_URL": "http://127.0.0.1:9"})  # never the real Claude
        built.append(Agent(lambda *e: events.append(e), lambda q: asked.append(q) or allow, **options))
        return built[-1]
    build.done, build.events, build.asked = done, events, asked
    yield build
    for agent in built:
        agent.close()


def do(action, /, **args):
    return {"do": action, **args}


def words(content):
    return "\n".join(b["text"] for b in content if b["type"] == "text")


def test_batch_runs_in_order_and_ends_with_a_look(make):
    out = make()._act([do("left_click", coordinate=[5, 5]), do("type", text="hi"), do("open_app", name="Notepad")])
    assert make.done == ["left_click", "type", "open_app"]
    assert [b["type"] for b in out] == ["text", "text", "text", "image"]


def test_screenshot_is_not_taken_twice(make):
    assert [b["type"] for b in make()._act([do("screenshot")])] == ["text", "image"]


def test_refusal_skips_the_rest_of_the_batch(make):
    out = words(make(allow=False)._act([do("left_click", risk="Click Send"), do("type", text="x")]))
    assert make.asked == ["Click Send"] and make.done == []
    assert "refused" in out and "not run" in out


def test_approval_runs_the_action(make):
    make()._act([do("left_click", risk="Click Send")])
    assert make.asked and make.done == ["left_click"]


def test_changed_screen_needs_a_retry_but_not_a_second_ok(make, monkeypatch):
    answers = iter(["Click Delete", None, "Click Delete"])
    monkeypatch.setattr(safety, "review", lambda *_: next(answers))
    agent = make()
    assert "screen changed" in words(agent._act([do("left_click", coordinate=[1, 1])]))
    agent._act([do("left_click", coordinate=[1, 1])])
    assert make.asked == ["Click Delete"] and make.done == ["left_click"]


def test_ask_all(make):
    make(ask_all=True)._act([do("scroll", scroll_direction="down", scroll_amount=2)])
    assert len(make.asked) == 1


def test_mouse_takeover_stops(make, monkeypatch):
    monkeypatch.setattr(screen, "cursor", lambda: (5, 5) if len(make.done) < 2 else (900, 500))
    agent = make()
    out = words(agent._act([do("mouse_move", coordinate=[5, 5])] * 4))
    assert len(make.done) == 2 and "stopped" in out
    assert agent.stop_event.is_set() and "moved the mouse" in agent._why


def test_no_typing_into_a_window_that_stole_focus(make, monkeypatch):
    monkeypatch.setattr(screen, "foreground", lambda: Window(
        2 if ("status", "Typing “b”") in make.events else 1, 9, "a.exe", "", "Popup"))
    out = words(make()._act([do("left_click"), do("type", text="a"), do("type", text="b")]))
    assert make.done == ["left_click", "type"] and "Focus moved" in out


def test_added_instruction_is_tagged(make):
    agent = make()
    agent.add_instruction("make it blue")
    assert agent._act([do("left_click")])[-1]["text"] == f"{agent.tag} make it blue"


def test_show_marks_the_screen(make):
    make()._act([do("show", coordinate=[7, 8], text="Click here, then save")])
    assert ("mark", "7,8,Click here, then save") in make.events and make.done == []


@pytest.mark.parametrize("bad", [{}, do("format_disk"), do("type"), do("wait", duration=9999)])
def test_bad_input_is_reported_not_raised(make, bad, monkeypatch):
    monkeypatch.setattr(agent_module, "perform", REAL_PERFORM)
    assert "FAILED" in words(make()._act([bad]))


# --------------------------------------------------- the real Claude Code program, talking to a stand-in server

def test_whole_task_through_claude_code(make, claude):
    claude.turns = [[text("Clicking."), act(do("left_click", coordinate=[5, 5]), do("type", text="hi"))],
                    [text("All done.")], [text("Again.")]]
    agent = make(env=claude.env)
    agent.run("do it")
    assert ("say", "Clicking.") in make.events and ("done", "All done.") in make.events, make.events
    assert make.done == ["left_click", "type"]
    first = claude.requests[0]
    # No shell and no file access. The placeholder is an inert entry Claude Code adds.
    assert {t["name"] for t in first["tools"]} - {"DeferredToolPlaceholder"} == {"mcp__pc__act"}
    assert [b["type"] for b in first["messages"][0]["content"]] == ["text", "image"]
    assert claude.result(1)[-1]["type"] == "image"
    agent.run("and again")  # same chat, so it remembers
    assert ("done", "Again.") in make.events and "do it" in str(claude.requests[2]["messages"])


def test_stop_and_continue_through_claude_code(make, claude, monkeypatch):
    agent = make(env=claude.env)
    monkeypatch.setattr(agent_module, "perform", lambda *_: agent.stop())
    claude.turns = [[act(do("left_click"), do("left_click"))], [text("Carrying on.")]]
    agent.run("x")
    assert make.events[-1][0] == "stopped" and not [e for e in make.events if e[0] in ("done", "error")]
    agent.stop_event.clear()
    claude.turns = [[text("Carrying on.")]]
    agent.run("continue")
    assert ("done", "Carrying on.") in make.events, make.events


def test_signed_out_message(make, claude):
    claude.turns = [401] * 5
    make(env=claude.env).run("x")
    assert ("error", agent_module.SIGN_IN) in make.events, make.events


def test_private_app_hides_the_screen(monkeypatch):
    monkeypatch.setattr(screen, "visible_windows", lambda: [win("bitwarden.exe")])
    with pytest.raises(ActionError, match="bitwarden"):
        safety.check_private()


@pytest.mark.parametrize("said, stopped, answered, sent", [
    ("Stop.", 1, [], []), ("Stop the music", 0, [], ["Stop the music"]),
    ("Go ahead.", 0, [True], []), ("Don’t!", 0, [False], []), ("Yes", 0, [], ["Yes"])])
def test_spoken_stop_and_approval(said, stopped, answered, sent):
    from types import SimpleNamespace
    from swarhasta.app import Panel
    calls = SimpleNamespace(stop=0, answers=[], sent=[])
    panel = SimpleNamespace(running=True, card=SimpleNamespace(isHidden=lambda: False),
                            stop=lambda: setattr(calls, "stop", calls.stop + 1),
                            answer=calls.answers.append, submit=calls.sent.append)
    Panel.on_heard(panel, said)
    assert (calls.stop, calls.answers, calls.sent) == (stopped, answered, sent)


def test_finish_is_heard_before_the_check(make, claude):
    claude.turns = [[{**act(do("wait", duration=0)), "input": {"actions": [do("wait", duration=0)], "finish": "Written."}}],
                    [text("OK")]]
    make(env=claude.env).run("write it")
    assert [e for e in make.events if e[0] in ("say", "done")] == [("done", "Written.")]


def test_finish_is_not_claimed_after_a_failure_and_can_be_corrected(make, claude):
    def turn(*actions):
        return [{**act(*actions), "input": {"actions": list(actions), "finish": "Written."}}]
    claude.turns = [turn(do("wait", duration=99)), turn(do("wait", duration=0)), [text("It didn't work.")]]
    make(env=claude.env).run("write it")
    assert [e[1] for e in make.events if e[0] == "done"] == ["Written.", "It didn't work."]


def test_instant_commands(monkeypatch):
    opened = []
    monkeypatch.setattr(screen, "_apps", [{"Name": n, "AppID": n} for n in (
        "Notepad", "Google Chrome", "Word", "Uninstall Word", "Paint", "Paint 3D")])
    monkeypatch.setattr(screen, "open_app", lambda app: opened.append(app["Name"]))
    monkeypatch.setattr(screen, "open_url", opened.append)
    for said in ("Open Notepad.", "please open chrome", "Launch the Word app", "Search YouTube for nepali songs"):
        assert agent_module.instant(said)
    assert opened == ["Notepad", "Google Chrome", "Word", "www.youtube.com/results?search_query=nepali+songs"]
    for said in ("Open Notepad and write hi", "open the door", "open terminal", "delete notepad",
                 "search youtube for songs and play the first one"):
        assert agent_module.instant(said) is None


def test_open_app_waits_for_the_new_window(monkeypatch):
    fronts = [1, 1, 0, 1, 2]
    monkeypatch.setattr(screen, "find_app", lambda name: {})
    monkeypatch.setattr(screen, "open_app", lambda app: None)
    monkeypatch.setattr(screen, "settle", lambda _: None)
    monkeypatch.setattr(screen, "foreground", lambda: Window(fronts.pop(0) if len(fronts) > 1 else fronts[0], 9, "", "", ""))
    REAL_PERFORM("open_app", {"name": "x"}, lambda: False, lambda *_: None)
    assert fronts == [2]
    with pytest.raises(ActionError, match="No new window"):  # so nothing gets typed into the old one
        REAL_PERFORM("open_app", {"name": "x"}, lambda: False, lambda *_: None)


def test_wait_ends_when_the_screen_settles(monkeypatch):
    import time
    start = time.monotonic()
    monkeypatch.setattr(screen, "_thumb", lambda: np.full((2, 2), 9 if time.monotonic() - start > 0.3 else 0))
    screen.wait_for_change(5, lambda s, _: time.sleep(s))
    assert 0.6 < time.monotonic() - start < 1.5


def test_quick_keys_still_respect_the_safety_check(monkeypatch):
    pressed = []
    monkeypatch.setattr(screen, "press", pressed.append)
    monkeypatch.setattr(screen, "foreground", lambda: win())
    monkeypatch.setattr(safety, "review", lambda *_: None)
    assert agent_module.instant("Volume up.") and pressed == ["volume_up"] * 5
    monkeypatch.setattr(safety, "review", lambda *_: "Type into a command window")
    assert agent_module.instant("scroll down") is None and len(pressed) == 5
    assert all(screen.parse_keys(key) for key, _ in agent_module.QUICK_KEYS.values())


def test_open_x_and_opens_x_first(make, claude, monkeypatch):
    monkeypatch.setattr(screen, "_apps", [{"Name": "Notepad", "AppID": "n"}])
    claude.turns = [[text("Hi")]]
    make(env=claude.env).run("Open Notepad and write hi")
    assert make.done == ["open_app"] and "has just been opened" in str(claude.requests[0]["messages"])


def test_a_wait_comes_back_with_a_picture(make):
    assert make()._act([do("left_click", coordinate=[1, 1]), do("wait", duration=1)])[-1]["type"] == "image"
