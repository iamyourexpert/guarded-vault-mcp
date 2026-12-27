"""A window on the owner's screen with a question, for an app that cannot show one. The server runs on the owner's own computer,
so it can ask there, and the agent has no part in the answer. Only on a Mac and on Windows."""

from __future__ import annotations

import re
import subprocess
import sys
import threading
from typing import Literal, Optional

TITLE, SECONDS = "guarded-vault-mcp", 90
ROOM = 1000                 # characters of a change. The window has no scroll bar, and the buttons must stay on the screen
_MOST_LINES = 16
_ONE = threading.Lock()     # one window at a time

# The text is an argument and never a part of the script. "No" is the button for the Enter key.
_MAC = """on run argv
    try
        tell current application to activate
    end try
    set said to display dialog (item 1 of argv) with title (item 2 of argv) buttons {"No", "Yes"} default button "No" ¬
        with icon caution giving up after ((item 3 of argv) as integer)
    if gave up of said then return "none"
    if button returned of said is "Yes" then return "yes"
    return "no"
end run"""

Answer = Optional[Literal["yes", "no", "none"]]


def possible() -> bool:
    return sys.platform in ("darwin", "win32")


def layout(text: str) -> str:
    """Few lines, so that the window fits on a small screen. The sign for a new line stays in the text."""
    text = re.sub(r" \u00b6\n  ", " \u00b6 ", text)
    if text.count("\n") > _MOST_LINES:
        text = re.sub(r"\n+", " ", text)
    return text


def ask(text: str, seconds: int = SECONDS) -> Answer:
    """The answer, "none" if nobody answered in time, or None if there is no screen to ask on."""
    text = f"{layout(text)}\n\nWithout an answer in {seconds} seconds, nothing is done."
    with _ONE:
        try:
            if sys.platform == "darwin":
                return _mac(text, seconds)
            return _windows(text, seconds) if sys.platform == "win32" else None
        except (OSError, subprocess.SubprocessError, AttributeError):
            return None


def _mac(text: str, seconds: int) -> Answer:
    run = subprocess.run(["/usr/bin/osascript", "-e", _MAC, text, TITLE, str(seconds)], capture_output=True, stdin=subprocess.DEVNULL,
                         timeout=seconds + 20)
    said = run.stdout.strip()
    return "yes" if said == b"yes" else "no" if said == b"no" else "none" if said == b"none" else None


def _windows(text: str, seconds: int) -> Answer:
    import ctypes
    from ctypes import wintypes
    show = ctypes.WinDLL("user32").MessageBoxTimeoutW
    show.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT, wintypes.WORD, wintypes.DWORD]
    show.restype = ctypes.c_int
    yes_no, warning, no_is_default, in_front, on_top = 0x4, 0x30, 0x100, 0x10000, 0x40000
    return {6: "yes", 7: "no", 32000: "none"}.get(show(None, text, TITLE, yes_no | warning | no_is_default | in_front | on_top, 0, seconds * 1000))
