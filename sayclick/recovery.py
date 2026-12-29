"""What was done, whether it can be undone, and checking that it really was.

An action is only called undone after looking again. Anything the user had to approve, such as
Send or Delete, is never offered for undo.
"""

import time
from dataclasses import dataclass

from comtypes import COMError

from . import safety, screen
from .screen import ActionError

ENTER = 0x0D


@dataclass
class Action:
    name: str
    args: dict
    text: str                             # for the history; never what was typed
    app: str = ""
    hwnd: int = 0
    target: screen.Element | None = None
    undo: dict | None = None
    finished: bool = False                # False: it started, and nobody knows how far it got


def before(name: str, args: dict) -> dict:
    """Look at whatever this action is about to change."""
    try:
        if name in ("type", "key"):
            return {"field": screen.focused_field()}
        if name == "left_click" and args.get("coordinate"):
            point = screen.to_screen(args["coordinate"])
            return {"toggle": screen.toggle_at(*point), "point": point}
        if name in ("open_app", "switch_app"):
            return {"front": screen.foreground().hwnd, "windows": {x.hwnd for x in screen.visible_windows(True)}}
    except (ActionError, OSError, COMError):
        pass  # some apps don't answer; then it just can't be undone
    return {}


def inverse(name: str, args: dict, was: dict, approved: bool) -> dict | None:
    """How to reverse the action that has just run, or None."""
    if approved:
        return None
    try:
        if name in ("type", "key") and was.get("field"):
            now = screen.focused_field()
            if name == "key" and ENTER in screen.parse_keys(args["text"]):
                return None  # it may have submitted something
            if now and now[0] == was["field"][0] and now[1] != was["field"][1]:
                return {"do": "text", "field": now[0], "before": was["field"][1], "after": now[1]}
        if name == "left_click" and was.get("toggle") is not None:
            if screen.toggle_at(*was["point"]) == (not was["toggle"]):
                return {"do": "toggle", "point": was["point"], "before": was["toggle"]}
        if name == "open_app" and "windows" in was:
            return {"do": "window", "windows": was["windows"]}
        if name == "switch_app" and was.get("front"):
            return {"do": "focus", "front": was["front"]}
    except (ActionError, OSError, COMError):
        pass
    return None


def _wait(test, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not test():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def reverse(action: Action) -> tuple[bool, str]:
    """Undo one action. (whether it's confirmed undone, what to tell the user)"""
    how = action.undo
    if not how:
        return False, f"I can't safely undo “{action.text}”. {guidance(action)}"
    if how["do"] == "text":
        if screen.foreground().hwnd != action.hwnd and not screen.bring(action.hwnd):
            return False, "The window I typed in isn't available any more, so I left it alone."
        now = screen.focused_field()
        if not now or now != (how["field"], how["after"]):
            return False, "The text has changed since then, so I left it alone. Ctrl+Z in that window may still work."
        goal, grew, stuck, last = how["before"], len(how["after"]) > len(how["before"]), 0, how["after"]
        for _ in range(40):  # apps undo typing in pieces of their own choosing
            screen.press("ctrl+z")
            time.sleep(0.05)
            now = screen.focused_field()
            if now == (how["field"], goal):
                return True, "Undone. The text is back to what it was."
            if not now or now[0] != how["field"]:
                break
            if grew and len(now[1]) < len(goal):  # one step too far: that was the user's own text
                screen.press("ctrl+y")
                break
            stuck = stuck + 1 if now[1] == last else 0
            if stuck > 2:
                break
            last = now[1]
        return False, "I pressed undo, but the text isn't what it was before. Please check it."
    if how["do"] == "toggle":
        x, y = how["point"]
        if screen.window_at(x, y).hwnd != action.hwnd or screen.element_at(x, y).name != action.target.name \
                or screen.toggle_at(x, y) != (not how["before"]):
            return False, f"“{action.target.name}” isn't where it was, so I left it alone."
        screen.move(x, y)
        screen.click()
        if _wait(lambda: screen.toggle_at(x, y) == how["before"], 1):
            return True, f"Undone. “{action.target.name}” is {'on' if how['before'] else 'off'} again."
        return False, f"I clicked “{action.target.name}” again, but it didn't change back."
    if how["do"] == "window":
        fresh = [x for x in screen.visible_windows(True) if x.hwnd not in how["windows"] and x.title]
        if len(fresh) != 1:
            return False, "I can't tell which window I opened, so I closed nothing. Close it yourself if you don't want it."
        screen.close_window(fresh[0].hwnd)
        if _wait(lambda: not screen.window_open(fresh[0].hwnd), 2):
            return True, f"Undone. I closed {fresh[0].title}."
        return False, f"I asked {fresh[0].title} to close and it's still open. It may be asking about unsaved work."
    if screen.bring(how["front"]):
        return True, "Undone. The earlier window is in front again."
    return False, "The earlier window isn't available any more."


def guidance(action: Action) -> str:
    """What the user can try when there is no safe way back."""
    if action.name == "open_url":
        return "Close the tab if you don't want it."
    if action.name == "scroll":
        return "Say “scroll up” or “scroll down”."
    if action.name in ("type", "key"):
        return "If nothing was sent, Ctrl+Z in that window may work."
    if action.target and safety.RISKY.search(action.target.name):
        return f"Check whether {action.app or 'the app'} offers its own undo, or look in the Recycle Bin."
    return f"Try Ctrl+Z in {action.app or 'that window'}, or tell me what it should look like."
