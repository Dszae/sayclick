"""Decides which actions need the user's OK.

This looks at the real control under the pointer through Windows UI Automation.
It doesn't rely on what the model says it is about to do.
"""

import re

from . import screen
from .screen import ActionError, Element, Window

READ_ONLY = {"screenshot", "zoom", "cursor_position", "wait", "read_window", "show"}

RISKY = re.compile(
    r"\b(send|reply|post|publish|share|submit|tweet|call"
    r"|delete|remove|erase|discard|empty|clear all|don.?t save|overwrite|replace"
    r"|buy|purchase|pay|checkout|check out|place order|order now|transfer|withdraw|donate|subscribe|unsubscribe"
    r"|install|uninstall|reset|sign out|log ?out|shut ?down|restart"
    r"|accept|agree|allow|authori[sz]e|grant|confirm|approve|turn off|disable|merge|deploy)\b"
    r"|recycle bin|पठाउ|मेटाउ|हटाउ|किन्नु|भुक्तानी",
    re.IGNORECASE,
)
SHELLS = {"windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "conhost.exe", "openconsole.exe",
          "mintty.exe", "alacritty.exe", "wezterm-gui.exe", "wsl.exe", "regedit.exe", "powershell_ise.exe"}
# Enter in these can launch a program or run a command line.
LAUNCHERS = {"searchhost.exe", "startmenuexperiencehost.exe", "searchapp.exe", "explorer.exe"}
CHAT = re.compile(r"whatsapp|messenger|telegram|discord|slack|teams|signal|viber|instagram|gmail|outlook|chat",
                  re.IGNORECASE)
PRIVATE_APPS = {"1password.exe", "bitwarden.exe", "keepass.exe", "keepassxc.exe", "lastpass.exe",
                "dashlane.exe", "protonpass.exe", "credentialuibroker.exe"}

ENTER, SPACE, DELETE, CTRL = 0x0D, 0x20, 0x2E, 0x11


def check_private() -> None:
    """Refuse to look at the screen while a password manager is showing."""
    for win in screen.visible_windows():
        if win.process in PRIVATE_APPS:
            raise ActionError(f"{win.process} is open, so the screen is hidden from you. "
                              "Ask the user to close or minimise it.")


def _named_risk(element: Element) -> str | None:
    # Long names are usually whole emails or paragraphs, unless it's really a button.
    if RISKY.search(element.name) and (len(element.name) <= 60 or element.kind == "Button"):
        return element.name[:80]
    return None


def review_point(element: Element, window: Window, button: str = "left") -> str | None:
    if button == "right":  # right-click pastes, and can run, in a terminal
        return f"Right-click in {window.process}" if window.process in SHELLS else None
    risk = _named_risk(element)
    return f"Click “{risk}” in {window.title or window.process}" if risk else None


def review_keys(codes: set[int], text: str, element: Element, window: Window) -> str | None:
    """`codes` are the virtual keys involved; `text` is what would be typed or the key name."""
    where = window.title or window.process
    if element.password:
        raise ActionError("That is a password field. Ask the user to type it themselves.")
    if window.process in SHELLS or (window.process == "explorer.exe" and window.cls == "#32770") \
            or "terminal" in element.name.lower():
        return f"Type into a command window ({where}): {text[:300]}"
    if ENTER in codes:
        if CTRL in codes:
            return f"Press {text[:300]} in {where}"
        if window.process in LAUNCHERS:
            return f"Press Enter in {where}, which can open or run something: {text[:300]}"
        if CHAT.search(window.title) or CHAT.search(window.process):
            return f"Press Enter in {where}, which may send a message: {text[:300]}"
    if codes & {ENTER, SPACE} and element.kind not in ("Edit", "Document"):
        risk = _named_risk(element)
        if risk:
            return f"Press “{risk}” in {where}"
    if DELETE in codes and element.kind not in ("Edit", "Document"):
        return f"Delete the selected item in {where}"
    if window.process == "explorer.exe" and codes == {CTRL, ord("D")}:
        return f"Delete the selected item in {where}"
    return None


CLICKS = {"left_click": "left", "double_click": "left", "triple_click": "left", "middle_click": "middle",
          "right_click": "right", "left_mouse_down": "left", "left_mouse_up": "left", "left_click_drag": "left"}


def review(name: str, args: dict) -> str | None:
    """What to ask the user before this action, or None if it can just run."""
    if name in CLICKS:
        point = screen.to_screen(args["coordinate"]) if args.get("coordinate") else screen.cursor()
        return review_point(screen.element_at(*point), screen.window_at(*point), CLICKS[name])
    if name in ("type", "key", "hold_key"):
        text = args["text"]
        if name == "type":
            codes = {ENTER} if "\n" in text or "\r" in text else set()
        else:
            codes = set(screen.parse_keys(text))
        return review_keys(codes, text, screen.focused_element(), screen.foreground())
    return None
