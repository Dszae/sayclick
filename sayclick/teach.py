"""Teach Mode: watch the user do something once and write it down as workflow steps.

Printable keys are never looked at. The hook only notes "some typing happened", and the text is then
read from the field itself, unless that field is private. So there is no keystroke log to leak.
"""

import ctypes
import ctypes.wintypes as w
import os
import queue
import re
import threading
import time

import uiautomation as auto
from comtypes import COMError

from . import safety, screen, store
from .screen import ActionError, Element, Window

SHELL = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "TopLevelWindowForShell", "NotifyIconOverflowWindow", "XamlExplorerHostIslandWindow"}
LAUNCHERS = safety.LAUNCHERS - {"explorer.exe"}
VAGUE = {"Pane", "Window", "Group", "Custom", "Image", ""}  # a click here says little about what was meant
_NAMES = {code: name for name, code in reversed(list(screen.KEYS.items()))}  # the first name of each key wins


def is_shell(window: Window) -> bool:
    """The taskbar and Start. What matters is the app that opens, not how the user got to it."""
    return window.process in LAUNCHERS or window.cls in SHELL


def inserted(before: str, after: str) -> tuple[str, bool]:
    """(what was added, whether that explains the whole change)"""
    start = 0
    while start < min(len(before), len(after)) and before[start] == after[start]:
        start += 1
    end = 0
    while end < min(len(before), len(after)) - start and before[-1 - end] == after[-1 - end]:
        end += 1
    removed = before[start:len(before) - end]
    if not removed:
        return after[start:len(after) - end], True
    if before.strip() and start + end < len(before) / 2:  # replaced, as in an address bar
        return after, True
    return after[start:len(after) - end], False


class Lesson:
    """The steps so far. Knows nothing about hooks, so tests can drive it."""

    def __init__(self, open_windows: set[int] = frozenset()):
        self.steps: list[dict] = []
        self._known = set(open_windows)
        self._app = ""
        self._last_click = (0.0, -99, -99)

    def enter(self, window: Window) -> None:
        """Note a change of app, as "open" or "switch to"."""
        if window.process == self._app or not window.process:
            return
        do = "switch_app" if window.hwnd in self._known else "open_app"
        self._known.add(window.hwnd)
        self._app = window.process
        self.steps.append({"do": do, "name": screen.app_name(window)})

    def click(self, button: str, element: Element, window: Window, at: tuple[int, int] = (0, 0), when: float = 0.0,
              nth: int = 0, count: int = 0) -> None:
        then, x, y = self._last_click
        self._last_click = (when, *at)
        if button == "left" and self.steps and self.steps[-1]["do"] == "left_click" and when - then < 0.5 \
                and abs(at[0] - x) + abs(at[1] - y) < 8:
            self.steps[-1]["do"] = "double_click"
            return
        self.enter(window)
        step = {"do": f"{button}_click", "name": screen.tidy(element.name), "kind": element.kind, "app": window.process}
        if element.ident:
            step["ident"] = element.ident
        if count > 1 and nth:
            step |= {"nth": nth, "count": count}
        if not element.name or element.kind in VAGUE:
            step["unsure"] = f"You clicked something I can't name ({element.kind.lower() or 'unknown'})"
        elif count > 1 and not nth:
            step["unsure"] = f"You clicked one of {count} controls called “{step['name']}”, and I can't tell which"
        if store.looks_secret(step["name"]):
            step |= {"name": "", "unsure": "You clicked something that looks like a password or key"}
        self.steps.append(step)

    def type(self, text: str | None, element: Element, window: Window, sure: bool = True) -> None:
        self.enter(window)
        field = screen.tidy(element.name)[:40] or "the field"
        if element.password or store.SECRET_FIELD.search(element.name[:60]) or (text and store.looks_secret(text)):
            self.steps.append({"do": "you", "text": f"fill in “{field}”"})
        elif text is None:
            self.steps.append({"do": "type", "text": "", "app": window.process,
                               "unsure": f"You typed in “{field}”, but this app doesn't let me read it"})
        elif text:
            step = {"do": "type", "text": text, "app": window.process}
            if not sure:
                step["unsure"] = f"I'm not certain I caught this text exactly: “{text[:60]}”"
            self.steps.append(step)

    def key(self, combo: str, element: Element, window: Window) -> None:
        self.enter(window)
        last = self.steps[-1]
        if combo == "return" and last["do"] == "type" and window.process in safety.BROWSERS \
                and safety.SEARCHES.search(element.name) and re.fullmatch(r"(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?", last["text"]):
            # An address and Enter. Opening it directly doesn't depend on the browser's layout.
            self.steps.pop()
            if self.steps[-1]["do"] == "left_click" and self.steps[-1]["name"] == screen.tidy(element.name):
                self.steps.pop()
            self.steps.append({"do": "open_url", "url": last["text"]})
        elif last["do"] == "key" and last["text"] == combo and last.get("app") == window.process:
            last["repeat"] = last.get("repeat", 1) + 1
        else:
            self.steps.append({"do": "key", "text": combo, "app": window.process})

    def scroll(self, direction: str, window: Window) -> None:
        self.enter(window)
        last = self.steps[-1]
        if last["do"] == "scroll" and last["scroll_direction"] == direction:
            last["scroll_amount"] = min(50, last["scroll_amount"] + 1)
        else:
            self.steps.append({"do": "scroll", "scroll_direction": direction, "scroll_amount": 1, "app": window.process})


def from_actions(actions) -> list[dict]:
    """Turn what SayClick just did into workflow steps, for "save that as ..."."""
    actions = list(actions)
    lesson = Lesson({a.hwnd for a in actions})
    for action in actions:
        window = Window(action.hwnd, 0, action.app, "", "")
        if action.name in ("type", "key", "scroll", "left_click", "double_click", "right_click"):
            if lesson.steps and lesson.steps[-1]["do"] in ("open_app", "switch_app", "open_url"):
                lesson._app = window.process  # that step brought this app to the front
            lesson.enter(window)
        if action.name in ("open_app", "switch_app"):
            lesson.steps.append({"do": action.name, "name": action.args["name"]})
        elif action.name == "open_url":
            lesson.steps.append({"do": "open_url", "url": action.args["url"]})
        elif action.name in ("type", "key", "scroll"):
            keep = ("text", "repeat") if action.name != "scroll" else ("scroll_direction", "scroll_amount")
            step = {"do": action.name, **{k: action.args[k] for k in keep if action.args.get(k)}, "app": window.process}
            if store.looks_secret(str(step.get("text", ""))):
                step = {"do": "you", "text": "fill in the private text"}
            lesson.steps.append(step)
        elif action.name in ("left_click", "double_click", "right_click"):
            lesson.click("left", action.target or Element("", ""), window)
            lesson.steps[-1]["do"] = action.name
            if action.args.get("nth"):
                lesson.steps[-1]["nth"] = action.args["nth"]
        elif action.name != "mouse_move":
            lesson.steps.append({"do": "task", "text": action.text, "unsure": f"I can't repeat this exactly: {action.text}"})
    return lesson.steps


# ---------------------------------------------------------------- watching

class _MouseInfo(ctypes.Structure):
    _fields_ = [("pt", w.POINT), ("data", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ctypes.c_size_t)]


class _KeyInfo(ctypes.Structure):
    _fields_ = [("vk", w.DWORD), ("scan", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", ctypes.c_size_t)]


_HOOK = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, w.WPARAM, w.LPARAM)
# A private copy, so these signatures don't affect anyone else who uses user32.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOK, w.HINSTANCE, w.DWORD]
_user32.SetWindowsHookExW.restype = w.HHOOK
_user32.CallNextHookEx.argtypes = [w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM]
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_user32.UnhookWindowsHookEx.argtypes = [w.HHOOK]
SPECIAL = {0x0D, 0x09, 0x1B, 0x2E, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, *range(0x70, 0x88)}
MODS = {0x10, 0x11, 0x12, 0x5B, 0x5C, *range(0xA0, 0xA6)}


def name_key(vk: int, ctrl: bool, alt: bool, shift: bool, win: bool) -> str | None:
    """A shortcut's or special key's name. None for ordinary typing, whose key is then forgotten."""
    if vk in MODS:
        return ""
    if vk not in SPECIAL and (not (ctrl or alt or win) or (ctrl and alt)):  # ctrl+alt is AltGr, which types
        return None
    letter = chr(vk).lower() if 0x30 <= vk <= 0x5A else ""
    base = _NAMES.get(vk) or letter
    mods = [n for n, on in (("ctrl", ctrl), ("alt", alt), ("shift", shift), ("super", win)) if on]
    combo = "+".join([*mods, base])
    return "" if not base or combo in ("alt+tab", "ctrl+super+z", "alt+shift+tab") else combo


class Recorder:
    """Watches the mouse and keyboard from start() to stop(). `changed(steps)` runs on its own thread."""

    def __init__(self, changed=lambda steps: None, test: bool = False):
        self.changed, self.test = changed, test  # in tests, input made by programs counts too
        self.lesson = Lesson()
        self._events: queue.SimpleQueue = queue.SimpleQueue()
        self._threads: list[threading.Thread] = []
        self._hook_thread = 0
        self._ready = threading.Event()
        self._field = None        # (id, text) of the focused field before typing began
        self._latest = None       # the same field as last seen while typing
        self._typing: tuple[Element, Window] | None = None
        self._unread = 0          # typing seen since _latest was read
        self.problem = ""

    @property
    def active(self) -> bool:
        return bool(self._threads)

    def start(self) -> bool:
        self.lesson = Lesson({x.hwnd for x in screen.visible_windows(True)})
        self._threads = [threading.Thread(target=t, daemon=True) for t in (self._watch, self._work)]
        for t in self._threads:
            t.start()
        self._ready.wait(5)
        if not self._hook_thread:
            self.stop()
            return False
        return True

    def stop(self) -> list[dict]:
        if self._hook_thread:
            _user32.PostThreadMessageW(self._hook_thread, 0x0012, 0, 0)
        self._events.put(None)
        for t in self._threads:
            t.join(5)
        self._threads, self._hook_thread = [], 0
        return self.lesson.steps

    # Windows drops a hook that is slow to return, so the callbacks only pass a note on.

    def _on_mouse(self, code, message, address):
        if code >= 0:
            info = _MouseInfo.from_address(address)
            if self.test or not info.flags & 1:
                if message in (0x0201, 0x0204):
                    self._events.put(("click", "left" if message == 0x0201 else "right", (info.pt.x, info.pt.y), time.monotonic()))
                elif message == 0x020A:
                    self._events.put(("scroll", "up" if ctypes.c_short(info.data >> 16).value > 0 else "down"))
        return _user32.CallNextHookEx(None, code, message, address)

    def _on_key(self, code, message, address):
        if code >= 0 and message in (0x0100, 0x0104):
            info = _KeyInfo.from_address(address)
            if self.test or not info.flags & 0x10:
                def held(vk):
                    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)
                combo = name_key(info.vk, held(0x11), held(0x12), held(0x10), held(0x5B) or held(0x5C))
                if combo != "":
                    self._events.put(("typing",) if combo is None else ("key", combo))
        return _user32.CallNextHookEx(None, code, message, address)

    def _watch(self):
        procs = _HOOK(self._on_mouse), _HOOK(self._on_key)
        hooks = [_user32.SetWindowsHookExW(kind, proc, None, 0) for kind, proc in zip((14, 13), procs)]
        if all(hooks):
            self._hook_thread = screen.kernel32.GetCurrentThreadId()
        self._ready.set()
        msg = w.MSG()
        while all(hooks) and _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        for hook in filter(None, hooks):
            _user32.UnhookWindowsHookEx(hook)

    def _work(self):
        with auto.UIAutomationInitializerInThread():
            while True:
                try:
                    event = self._events.get(timeout=0.15)
                except queue.Empty:
                    event = ("idle",)
                try:
                    if event is None:
                        self._finish_typing()
                        self.changed(self.lesson.steps)
                        return
                    safety.check_private()
                    self.problem = ""
                    if self._handle(*event):
                        self.changed(self.lesson.steps)
                except ActionError as e:
                    self.problem = str(e) if "is open" in str(e) else ""
                    self._typing = self._field = self._latest = None
                except (OSError, COMError):
                    pass  # the control vanished while we looked at it
                if event is None:
                    return

    def _handle(self, what: str, *rest) -> bool:
        """True if the steps changed."""
        if what == "click":
            button, point, when = rest
            window, element = screen.window_at(*point), screen.element_at(*point)
            if window.pid == os.getpid() or is_shell(window):
                self._finish_typing()
                return True
            self._finish_typing()
            nth = count = 0
            if element.name:
                same = screen.pick(screen.find_named(element.name), element.kind)
                hits = [n for n, f in enumerate(same, 1)
                        if f.box[0] <= point[0] <= f.box[2] and f.box[1] <= point[1] <= f.box[3]]
                nth, count = (hits[0] if len(hits) == 1 else 0), len(same)
            self.lesson.click(button, element, window, point, when, nth, count)
            return True
        window = screen.foreground()
        if window.pid == os.getpid() or is_shell(window):
            return False
        if what == "idle":
            if self._typing:
                self._read()
            else:
                self._field = screen.focused_field()
            return False
        if what == "typing":
            if not self._typing:
                self._typing, self._latest = (screen.focused_element(), window), None
            self._unread += 1
            if self._events.empty():
                self._read()
            return False
        self._finish_typing()
        if what == "key":
            self.lesson.key(rest[0], screen.focused_element(), window)
        elif what == "scroll":
            self.lesson.scroll(rest[0], window)
        return True

    def _read(self):
        element, window = self._typing
        if element.password or store.SECRET_FIELD.search(element.name[:60]) or window.process in safety.SHELLS:
            return  # don't even look
        now = screen.focused_field()
        if now and (self._field is None or now[0] == self._field[0]):
            self._latest, self._unread = now, 0

    def _finish_typing(self):
        if not self._typing:
            return
        element, window = self._typing
        try:
            now = screen.focused_field() if self._unread and self._latest else None
            if now and now[0] == self._latest[0] and len(now[1]) >= len(self._latest[1]):
                self._latest, self._unread = now, 0
        except (ActionError, OSError, COMError):
            pass
        text, sure = None, True
        if self._latest:
            known = self._field and self._field[0] == self._latest[0]
            text, sure = inserted(self._field[1] if known else "", self._latest[1])
            sure = sure and bool(known) and not self._unread
        self.lesson.type(text, element, window, sure)
        self._typing = self._latest = None
        self._unread, self._field = 0, None
