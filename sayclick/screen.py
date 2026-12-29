"""Everything that touches Windows: capture, mouse, keyboard, windows and UI elements.

Claude works in screenshot pixels. Every public function here takes and returns
those; conversion to real screen pixels stays inside this file.
"""

import base64
import ctypes
import difflib
import ctypes.wintypes as w
import io
import json
import os
import subprocess
import time
import webbrowser
from dataclasses import dataclass
from urllib.parse import urlsplit

import numpy as np
import uiautomation as auto
from comtypes import COMError
from PIL import Image, ImageGrab

from .apps import PROFILES

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: real pixels everywhere
user32.WindowFromPoint.argtypes = [w.POINT]
user32.WindowFromPoint.restype = w.HWND
user32.GetForegroundWindow.restype = w.HWND
user32.GetAncestor.argtypes = [w.HWND, w.UINT]
user32.GetAncestor.restype = w.HWND
user32.SetForegroundWindow.argtypes = [w.HWND]
user32.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
user32.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [w.HWND]
user32.IsIconic.argtypes = [w.HWND]
user32.IsHungAppWindow.argtypes = [w.HWND]
user32.IsWindow.argtypes = [w.HWND]
user32.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user32.SendMessageTimeoutW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, ctypes.c_void_p]
user32.VkKeyScanW.argtypes = [w.WCHAR]
user32.VkKeyScanW.restype = ctypes.c_short
kernel32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
kernel32.OpenProcess.restype = w.HANDLE
kernel32.CloseHandle.argtypes = [w.HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
version = ctypes.WinDLL("version")
version.VerQueryValueW.argtypes = [ctypes.c_void_p, w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.UINT)]
dwmapi.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]

LONG_EDGE = 1280


class ActionError(Exception):
    """An action that could not run. The message goes back to Claude."""


class Unsure(ActionError):
    """The control isn't clearly there. `best` is the nearest thing found, if anything was close."""

    def __init__(self, message: str, best: "Found | None" = None):
        super().__init__(message)
        self.best = best


# ---------------------------------------------------------------- geometry

def screen_size() -> tuple[int, int]:
    # shortcut: primary monitor only, extend to the virtual desktop when someone needs a second screen
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def shot_size() -> tuple[int, int]:
    width, height = screen_size()
    scale = min(1.0, LONG_EDGE / max(width, height))
    return round(width * scale), round(height * scale)


def to_screen(point) -> tuple[int, int]:
    x, y = point
    (sw, sh), (rw, rh) = shot_size(), screen_size()
    if not (0 <= x < sw and 0 <= y < sh):
        raise ActionError(f"[{x}, {y}] is outside the {sw}x{sh} screenshot")
    # Aim for the middle of the scaled pixel.
    return int((x + 0.5) * rw / sw), int((y + 0.5) * rh / sh)


def to_shot(x: int, y: int) -> tuple[int, int]:
    (sw, sh), (rw, rh) = shot_size(), screen_size()
    return x * sw // rw, y * sh // rh


def cursor() -> tuple[int, int]:
    """Real screen pixels."""
    p = w.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


# ---------------------------------------------------------------- capture

def _grab(box=None) -> Image.Image:
    try:
        return ImageGrab.grab(bbox=box)
    except OSError as e:
        raise ActionError("The screen can't be captured right now. It may be locked.") from e


def _encode(img: Image.Image) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def screenshot() -> str:
    return _encode(_grab().resize(shot_size(), Image.Resampling.LANCZOS))


def zoom(region) -> str:
    x0, y0, x1, y1 = region
    sw, sh = shot_size()
    if not (0 <= x0 < x1 <= sw and 0 <= y0 < y1 <= sh):
        raise ActionError(f"zoom region {region} is not a box inside the {sw}x{sh} screenshot")
    rw, rh = screen_size()
    img = _grab((x0 * rw // sw, y0 * rh // sh, -(-x1 * rw // sw), -(-y1 * rh // sh)))
    scale = min(sw / img.width, sh / img.height)
    size = max(1, round(img.width * scale)), max(1, round(img.height * scale))
    return _encode(img.resize(size, Image.Resampling.LANCZOS))


def _thumb() -> np.ndarray:
    return np.asarray(_grab().convert("L").resize((160, 90)), dtype=np.int16)


def wait_for_change(seconds: float, pause) -> None:
    """Wait up to `seconds`, but only until something has changed and then stayed still."""
    end, last, still = time.monotonic() + seconds, _thumb(), None
    while time.monotonic() < end:
        pause(min(0.1, max(0, end - time.monotonic())), 1)
        now = _thumb()
        if np.abs(now - last).mean() >= 0.4:
            still = time.monotonic()
        elif still and time.monotonic() - still > 0.4:
            return
        last = now


def settle(cancelled, limit: float = 1.2) -> None:
    """Return as soon as the screen stops changing, or after `limit` seconds."""
    end = time.monotonic() + limit
    time.sleep(0.08)
    last = _thumb()
    while time.monotonic() < end and not cancelled():
        time.sleep(0.06)
        now = _thumb()
        if np.abs(now - last).mean() < 0.4:
            return
        last = now


# ---------------------------------------------------------------- input

class _MOUSE(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ctypes.c_size_t)]


class _KEY(ctypes.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ctypes.c_size_t)]


class _UNION(ctypes.Union):
    _fields_ = [("mouse", _MOUSE), ("key", _KEY)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _UNION)]


def _send(*events: _INPUT) -> None:
    array = (_INPUT * len(events))(*events)
    if user32.SendInput(len(events), array, ctypes.sizeof(_INPUT)) != len(events):
        raise ActionError("Windows blocked the input. The window may be running as administrator.")


def _mouse(flags: int, data: int = 0) -> _INPUT:
    return _INPUT(0, _UNION(mouse=_MOUSE(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


KEYUP, UNICODE, EXTENDED = 2, 4, 1
_EXTENDED_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D, 0x6F, 0x90}
MODIFIERS = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
             "super": 0x5B, "win": 0x5B, "cmd": 0x5B, "meta": 0x5B}
KEYS = MODIFIERS | {
    "return": 0x0D, "enter": 0x0D, "kp_enter": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "page_up": 0x21, "pageup": 0x21, "prior": 0x21,
    "page_down": 0x22, "pagedown": 0x22, "next": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "caps_lock": 0x14, "num_lock": 0x90, "print": 0x2C, "menu": 0x5D, "pause": 0x13,
    "plus": 0xBB, "minus": 0xBD, "equal": 0xBB, "comma": 0xBC, "period": 0xBE, "slash": 0xBF,
    "play_pause": 0xB3, "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
}


def _vk(code: int, up: bool = False) -> _INPUT:
    flags = (KEYUP if up else 0) | (EXTENDED if code in _EXTENDED_KEYS else 0)
    return _INPUT(1, _UNION(key=_KEY(code, user32.MapVirtualKeyW(code, 0), flags, 0, 0)))


def parse_keys(combo: str) -> list[int]:
    """'ctrl+shift+t' -> virtual key codes, in press order."""
    codes = []
    parts = ["+"] if combo == "+" else combo.replace("++", "+plus").split("+")
    for part in parts:
        name = part.strip()
        if name.lower() in KEYS:
            codes.append(KEYS[name.lower()])
            continue
        if len(parts) > 1:
            name = name.lower()  # "ctrl+C" means ctrl+c, not ctrl+shift+c
        scan = user32.VkKeyScanW(name) if len(name) == 1 else -1
        if scan == -1:
            raise ActionError(f"Unknown key: {part!r}")
        # A capital or symbol needs shift on this keyboard layout.
        for bit, mod in ((1, 0x10), (2, 0x11), (4, 0x12)):
            if scan >> 8 & bit and mod not in codes:
                codes.append(mod)
        codes.append(scan & 0xFF)
    return codes


escape_sent = 0.0  # so the user's own Esc can be told apart from ours


class held:
    """Hold keys for the length of a `with` block and always let go."""

    def __init__(self, combo: str | None):
        self.codes = parse_keys(combo) if combo else []

    def __enter__(self):
        global escape_sent
        if 0x1B in self.codes:
            escape_sent = time.monotonic()
        for code in self.codes:
            _send(_vk(code))

    def __exit__(self, *_):
        for code in reversed(self.codes):
            _send(_vk(code, up=True))


def press(combo: str) -> None:
    with held(combo):
        time.sleep(0.015)


def _keep_pace(hwnd) -> None:
    """Wait for a busy app to handle what was typed, or it can reorder emoji and drop text."""
    for _ in range(3):  # each reply means the app went round its message loop once
        user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 2, 500, None)
    time.sleep(0.003)


def type_text(text: str, cancelled) -> None:
    front = user32.GetForegroundWindow()
    for n, ch in enumerate(text.replace("\r\n", "\n")):
        if cancelled():
            return
        if user32.GetForegroundWindow() != front:
            raise ActionError(f"Another window took focus after {n} characters, so typing stopped there.")
        if ch in "\n\t":
            press("enter" if ch == "\n" else "tab")
            continue
        raw = ch.encode("utf-16-le")
        for i in range(0, len(raw), 2):  # characters outside the BMP need two units
            unit = int.from_bytes(raw[i:i + 2], "little")
            _send(_INPUT(1, _UNION(key=_KEY(0, unit, UNICODE, 0, 0))),
                  _INPUT(1, _UNION(key=_KEY(0, unit, UNICODE | KEYUP, 0, 0))))
        _keep_pace(front)


BUTTONS = {"left": (0x02, 0x04), "right": (0x08, 0x10), "middle": (0x20, 0x40)}


def move(x: int, y: int) -> None:
    user32.SetCursorPos(x, y)
    _send(_mouse(0x0001))  # a zero move so apps notice the hover
    time.sleep(0.02)


def click(button: str = "left", count: int = 1, modifiers: str | None = None) -> None:
    down, up = BUTTONS[button]
    with held(modifiers):
        for _ in range(count):
            _send(_mouse(down), _mouse(up))
            time.sleep(0.03)


def mouse_button(down: bool) -> None:
    _send(_mouse(BUTTONS["left"][0 if down else 1]))


def drag(start: tuple[int, int], end: tuple[int, int], modifiers: str | None = None) -> None:
    move(*start)
    with held(modifiers):
        mouse_button(True)
        try:
            for i in range(1, 16):
                move(start[0] + (end[0] - start[0]) * i // 15, start[1] + (end[1] - start[1]) * i // 15)
        finally:
            mouse_button(False)


def scroll(direction: str, amount: int, modifiers: str | None = None) -> None:
    flag, sign = {"up": (0x0800, 1), "down": (0x0800, -1),
                  "right": (0x1000, 1), "left": (0x1000, -1)}[direction]
    with held(modifiers):
        for _ in range(amount):
            _send(_mouse(flag, sign * 120))
            time.sleep(0.01)


def release_all() -> None:
    """Let go of anything still held after a stop."""
    for code in (0x10, 0x11, 0x12, 0x5B):
        if user32.GetAsyncKeyState(code) & 0x8000:
            _send(_vk(code, up=True))
    if user32.GetAsyncKeyState(0x01) & 0x8000:
        mouse_button(False)


# ---------------------------------------------------------------- windows

@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    process: str  # lower case, e.g. "notepad.exe"
    cls: str
    title: str


def _program(pid: int) -> str:
    path = ctypes.create_unicode_buffer(1024)
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if handle:
        size = w.DWORD(1024)
        kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
        kernel32.CloseHandle(handle)
    return path.value


def _window(hwnd) -> Window:
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    cls, title = (ctypes.create_unicode_buffer(1024) for _ in range(2))
    user32.GetClassNameW(hwnd, cls, 1024)
    if pid.value != os.getpid():  # asking our own UI thread for its title could deadlock
        user32.GetWindowTextW(hwnd, title, 1024)
    return Window(hwnd or 0, pid.value, os.path.basename(_program(pid.value)).lower(), cls.value, title.value)


def app_name(window: Window) -> str:
    """What people call the program: "Google Chrome", not "chrome.exe"."""
    if window.process in PROFILES:
        return PROFILES[window.process][0]
    if window.process == "applicationframehost.exe":  # Store apps all run inside this one
        return window.title
    path, block = _program(window.pid), ctypes.c_void_p()
    size = version.GetFileVersionInfoSizeW(path, None)
    data = ctypes.create_string_buffer(size or 1)
    if size and version.GetFileVersionInfoW(path, 0, size, data):
        length = w.UINT()
        if version.VerQueryValueW(data, "\\VarFileInfo\\Translation", ctypes.byref(block), ctypes.byref(length)) \
                and length.value >= 4:
            lang, page = ctypes.cast(block, ctypes.POINTER(w.WORD))[:2]
            if version.VerQueryValueW(data, f"\\StringFileInfo\\{lang:04x}{page:04x}\\FileDescription",
                                      ctypes.byref(block), ctypes.byref(length)) and length.value > 1:
                return ctypes.wstring_at(block.value).strip()
    return window.process.removesuffix(".exe")


def foreground() -> Window:
    return _window(user32.GetForegroundWindow())


def window_at(x: int, y: int) -> Window:
    return _window(user32.GetAncestor(user32.WindowFromPoint(w.POINT(x, y)), 2))


def focus(hwnd: int) -> None:
    if hwnd:
        user32.SetForegroundWindow(hwnd)


def hung(hwnd: int) -> bool:
    return bool(user32.IsHungAppWindow(hwnd))


def bring(hwnd: int) -> bool:
    """Put a window in front. True only if Windows really did it."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    for attempt in range(2):
        user32.SetForegroundWindow(hwnd)
        for _ in range(10):
            if user32.GetForegroundWindow() == hwnd:
                return True
            time.sleep(0.03)
        if not attempt:
            # Windows only lets the program behind the last input do this. 0xFF is a key that does nothing.
            _send(_vk(0xFF), _vk(0xFF, up=True))
    return False


def app_windows(name: str) -> list[Window]:
    """Open windows of an app, best match first, minimised ones included."""
    want = name.strip().lower()
    ranked = []
    for win in visible_windows(minimised=True):
        if win.pid == os.getpid() or not win.title or win.cls in ("Progman", "WorkerW", "Shell_TrayWnd"):
            continue
        called, stem = app_name(win).lower(), win.process.removesuffix(".exe")
        tests = (want in (win.process, stem, called), called.startswith(want), want in called, want in win.title.lower())
        if want and any(tests):
            ranked.append((tests.index(True), win))
    return [win for _, win in sorted(ranked, key=lambda pair: pair[0])]


def switch_app(name: str) -> None:
    windows = app_windows(name)
    if not windows:
        raise ActionError(f"{name} has no open window. Use open_app to start it.")
    if not bring(windows[0].hwnd):
        raise ActionError(f"Windows wouldn't bring {name} to the front.")


def close_window(hwnd: int) -> None:
    """Ask a window to close, as its X button does. It can still ask about unsaved work."""
    user32.PostMessageW(hwnd, 0x0010, 0, 0)


def window_open(hwnd: int) -> bool:
    return bool(user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd))


def visible_windows(minimised: bool = False) -> list[Window]:
    found = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(hwnd, _):
        cloaked = w.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)
        if user32.IsWindowVisible(hwnd) and (minimised or not user32.IsIconic(hwnd)) and not cloaked.value:
            found.append(_window(hwnd))
        return True

    user32.EnumWindows(visit, 0)
    return found


# ---------------------------------------------------------------- UI elements

@dataclass(frozen=True)
class Element:
    name: str
    kind: str
    password: bool = False
    ident: str = ""  # the app's own name for the control; survives a change of language or label
    multiline: bool = False


CLICKABLE = {"ButtonControl", "HyperlinkControl", "MenuItemControl", "SplitButtonControl",
             "ListItemControl", "TabItemControl", "TreeItemControl", "CheckBoxControl"}


def _element(control) -> Element:
    """Name a control, climbing to the button that wraps an icon or label."""
    if control is None:
        raise ActionError("Windows could not say what is there.")
    node = control
    for _ in range(3):
        if node is None or node.ControlTypeName in CLICKABLE:
            break
        node = node.GetParentControl()
    if node is not None and node.ControlTypeName in CLICKABLE and node.Name:
        control = node
    password = control.ControlTypeName == "EditControl" and bool(
        control.GetPropertyValue(auto.PropertyId.IsPasswordProperty))
    return Element((control.Name or "").strip(), control.ControlTypeName.removesuffix("Control"), password,
                   control.AutomationId or "", "multiline=true" in (control.AriaProperties or ""))


def element_at(x: int, y: int) -> Element:
    return _element(auto.ControlFromPoint(x, y))


def focused_element() -> Element:
    return _element(auto.GetFocusedControl())


LISTED = CLICKABLE | {"EditControl", "ComboBoxControl", "RadioButtonControl", "DocumentControl", "SliderControl"}


def read_window(cancelled, budget: float = 2.0) -> str:
    """Controls of the front window with exact click points, so Claude needn't guess pixels."""
    root = auto.ControlFromHandle(foreground().hwnd)
    if root is None:
        raise ActionError("There is no active window to read.")
    end, lines = time.monotonic() + budget, [front_context()]
    rw, rh = screen_size()
    complete = True
    for control in _controls():
        if time.monotonic() > end or len(lines) > 150 or cancelled():
            complete = False
            break
        if control.ControlTypeName not in LISTED or control.IsOffscreen:
            continue
        r = control.BoundingRectangle
        x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
        if r.right <= r.left or not (0 <= x < rw and 0 <= y < rh):
            continue
        name = " ".join((control.Name or "(no name)").split())[:80]
        state = "" if control.IsEnabled else " (disabled)"
        if (on := _toggle(control)) is not None:
            state += " (on)" if on else " (off)"
        sx, sy = to_shot(x, y)
        lines.append(f"{control.ControlTypeName.removesuffix('Control')} \"{name}\" [{sx}, {sy}]{state}")
    if not complete:
        lines.append("(list cut short; take a screenshot for the rest)")
    return "\n".join(lines)


def _roots() -> list:
    """The front window, plus the menus and dialogs its program has open."""
    front = foreground()
    wins = [front] + [x for x in visible_windows() if x.pid == front.pid and x.hwnd != front.hwnd
                      and (x.cls in ("#32770", "#32768") or not x.title or "popup" in x.cls.lower())]
    return [root for root in (auto.ControlFromHandle(x.hwnd) for x in wins[:5]) if root is not None]


def _controls():
    for root in _roots():
        for control, _ in auto.WalkControl(root, maxDepth=25):
            yield control


def _toggle(control) -> bool | None:
    """Whether a checkbox or switch is on. None if it isn't one."""
    if control.ControlTypeName not in ("CheckBoxControl", "ButtonControl"):
        return None
    pattern = control.GetPattern(auto.PatternId.TogglePattern)
    return pattern.ToggleState == auto.ToggleState.On if pattern else None


def toggle_at(x: int, y: int) -> bool | None:
    control = auto.ControlFromPoint(x, y)
    for _ in range(3):
        if control is None or (state := _toggle(control)) is not None:
            return None if control is None else state
        control = control.GetParentControl()
    return None


@dataclass(frozen=True)
class Found:
    element: Element
    point: tuple[int, int]  # real screen pixels
    box: tuple[int, int, int, int]
    enabled: bool = True


def tidy(name: str) -> str:
    return " ".join((name or "").split())[:80]


def _found(control) -> Found | None:
    r, (rw, rh) = control.BoundingRectangle, screen_size()
    x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    if control.IsOffscreen or r.right <= r.left or r.bottom <= r.top or not (0 <= x < rw and 0 <= y < rh):
        return None
    element = Element(tidy(control.Name), control.ControlTypeName.removesuffix("Control"), ident=control.AutomationId or "")
    return Found(element, (x, y), (r.left, r.top, r.right, r.bottom), bool(control.IsEnabled))


def _search(prop: int, value: str) -> list[Found]:
    """Every control whose property equals `value`. The app does the searching, so this is fast even in a browser."""
    client = auto.uiautomation._AutomationClient.instance().IUIAutomation
    condition, out = client.CreatePropertyConditionEx(prop, value, 1), []  # 1: ignore case
    for root in _roots():
        hits = root.Element.FindAll(4, condition)  # 4: descendants
        for i in range(min(hits.Length, 100)):
            control = auto.Control.CreateControlFromElement(hits.GetElement(i))
            if control and (item := _found(control)):
                out.append(item)
    return out


def pick(found: list[Found], kind: str = "", ident: str = "", nth: int = 0, count: int = 0) -> list[Found]:
    """Narrow several controls of the same name down, in reading order. One left means it's certain."""
    found = [f for f in found if not kind or f.element.kind.lower() == kind.lower()]
    clickable = [f for f in found if f.element.kind + "Control" in CLICKABLE]
    kept: list[Found] = []
    for f in clickable + [f for f in found if f not in clickable]:  # a label inside a button is the button
        if not any(k.box[0] <= f.point[0] <= k.box[2] and k.box[1] <= f.point[1] <= k.box[3] for k in kept):
            kept.append(f)
    kept.sort(key=lambda f: (f.point[1] // 10, f.point[0]))
    if len(kept) > 1 and ident and len(same := [f for f in kept if f.element.ident == ident]) == 1:
        return same
    if len(kept) > 1 and 1 <= nth <= len(kept) and count in (0, len(kept)):
        return [kept[nth - 1]]
    return kept


def find_named(name: str) -> list[Found]:
    return _search(auto.PropertyId.NameProperty, name)


def locate(name: str, kind: str = "", ident: str = "", nth: int = 0, count: int = 0) -> Found:
    """The control the user or Claude means. Raises Unsure instead of guessing."""
    found = pick(find_named(name), kind, ident, nth, count)
    everything: list[Found] = []
    if not found:
        end = time.monotonic() + 2
        for control in _controls():
            if time.monotonic() > end or len(everything) > 300:
                break
            if control.ControlTypeName in LISTED and (item := _found(control)):
                everything.append(item)
        # read_window shortens long names and tidies the spaces in them
        found = pick([f for f in everything if f.element.name.lower() == tidy(name).lower()], kind, ident, nth, count)
    if len(found) == 1:
        if not found[0].enabled:
            raise ActionError(f"“{name}” is there but greyed out.")
        return found[0]
    if found:
        places = ", ".join(f"{n}. {f.element.kind} at {list(to_shot(*f.point))}" for n, f in enumerate(found[:8], 1))
        raise Unsure(f"{len(found)} controls are called “{name}”: {places}. Give nth, or ask the user which one.")
    if ident and len(same := pick(_search(auto.PropertyId.AutomationIdProperty, ident), kind)) == 1:
        raise Unsure(f"“{name}” is now called “{same[0].element.name}”.", same[0])
    if near := difflib.get_close_matches(name.lower(), [f.element.name.lower() for f in everything], 1, 0.7):
        best = next(f for f in everything if f.element.name.lower() == near[0])
        raise Unsure(f"Nothing is called “{name}”. The closest is “{best.element.name}”.", best)
    raise ActionError(f"Nothing in the front window is called “{name}”. Its layout may have changed.")


def _value(control) -> str | None:
    if control.ControlTypeName == "EditControl" and control.GetPropertyValue(auto.PropertyId.IsPasswordProperty):
        return None
    if pattern := control.GetPattern(auto.PatternId.TextPattern):
        return pattern.DocumentRange.GetText(20_000)
    if pattern := control.GetPattern(auto.PatternId.ValuePattern):
        return pattern.Value[:20_000]
    return None


def focused_field() -> tuple[tuple, str] | None:
    """(which field, what's in it) for the field with the keyboard. None for passwords and anything unreadable."""
    control = auto.GetFocusedControl()
    if control is None or control.ControlTypeName not in ("EditControl", "DocumentControl"):
        return None
    text = _value(control)
    return None if text is None else (tuple(control.GetRuntimeId()), text.replace("\r\n", "\n").replace("\r", "\n"))


def read_text(limit: int = 6000) -> str:
    """The words in the front window, from the app itself, so nothing is misread."""
    end, parts, size = time.monotonic() + 2, [], 0
    for control in _controls():
        if time.monotonic() > end or size > limit:
            break
        kind = control.ControlTypeName
        text = _value(control) if kind in ("DocumentControl", "EditControl") else control.Name if kind == "TextControl" else ""
        text = (text or "").strip()
        if text and not any(text in part for part in parts):
            parts.append(text)
            size += len(text)
    if not parts:
        raise ActionError("This window doesn't share its text. Use zoom to read it.")
    return "\n".join(parts)[:limit]


def front_context() -> str:
    """What's in front, in words: the app, its dialogs, and where the keyboard is."""
    front = foreground()
    lines = [f"Front window: “{front.title or 'desktop'}” ({app_name(front) or 'Windows'})"]
    if hung(front.hwnd):
        return lines[0] + "\nIt isn't responding."
    dialogs = [x.title or "untitled" for x in visible_windows() if x.pid == front.pid and x.cls == "#32770"]
    if dialogs:
        lines.append("Dialog open: " + ", ".join(dialogs[:3]))
    try:
        focus_on = focused_element()
        lines.append(f"Keyboard focus: {focus_on.kind} “{tidy(focus_on.name)}”" + (" (password)" if focus_on.password else ""))
    except (ActionError, OSError, COMError):
        pass
    return "\n".join(lines)


# ---------------------------------------------------------------- launching

def _start_apps() -> list[dict]:
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
        capture_output=True, encoding="utf-8", timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
    ).stdout
    apps = json.loads(out or "[]")
    return apps if isinstance(apps, list) else [apps]


_apps: list[dict] = []


def load_apps() -> None:
    """Takes about two seconds, so the app does it once at the start."""
    if not _apps:
        _apps.extend(_start_apps())


def sure_app(name: str) -> dict | None:
    """The one app this must mean, or None if there's any doubt."""
    exact = [a for a in _apps if a["Name"].lower() == name]
    if exact:
        return exact[0]
    hits = [a for a in _apps if name in a["Name"].lower().split() and "uninstall" not in a["Name"].lower()]
    return hits[0] if len(hits) == 1 else None


def find_app(name: str) -> dict:
    load_apps()
    want = name.strip().lower()
    names = [(a["Name"].lower(), a) for a in _apps]
    for test in (lambda n: n == want, lambda n: n.startswith(want), lambda n: want in n):
        hits = [a for n, a in names if want and test(n)]
        if hits:
            return min(hits, key=lambda a: len(a["Name"]))
    raise ActionError(f"No installed app matches {name!r}. Try another name, or use the Start menu.")


def open_app(app: dict) -> None:
    os.startfile(f"shell:AppsFolder\\{app['AppID']}")


def open_url(url: str) -> None:
    full = url if "://" in url else f"https://{url}"
    try:
        parts = urlsplit(full)
        ok = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0  # .port raises if malformed
    except ValueError:
        ok = False
    if not ok:
        raise ActionError("Only http and https addresses can be opened.")
    webbrowser.open(full)
