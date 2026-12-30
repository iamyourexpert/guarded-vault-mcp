"""The question that the owner sees before a call goes ahead: what the agent wants, in the owner's own terms.

Some apps show it as one paragraph, without line ends. So each text from the agent or the note stands between two signs that
such a text cannot hold, and a new line in it has a sign too. The agent may have been misled: nothing in its text stays unseen
or looks like the words of this server, and a part that does not fit is announced before the text starts.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass

from . import note_patch

_VERBS = {"capture": "add to", "daily_log": "add to", "create_note": "create", "patch_note": "change", "set_properties": "change"}
# From weak to strong. "may": the settings say that the agent can get text from the web by itself. "read": it did read some.
WEB = {
    "": "",
    "may": "The agent can read the web, and text from there can mislead it. Is this what you asked for?",
    "read": "CAREFUL: before this, the agent read text from the web, and such text can mislead it. Is this what you asked for?",
}
# Look empty, but do not count as a space: fillers, the empty Braille sign, and most signs that only choose a variant.
_BLANK = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\uffa0\ufe00-\ufe0e\U000e0100-\U000e01ef]")
START, END, LINE = "\u25ba", "\u25c4", "\u00b6"                                # in nearly every font: a triangle to each side, and a pilcrow
_SIGNS = re.compile("[\u25ba\u25c4\u00b6\u25b6\u25c0\u23f4\u23f5\u2bc7\u2bc8]")     # these three, and signs that look the same
Parts = list[tuple[str, str]]       # what happens (ADD, REMOVE, or Under for a heading), and the text
_MOST_PAIRS = 250_000       # lines times lines; a larger change is shown as all old lines, then all new ones


@dataclass(frozen=True)
class Question:
    text: str
    code: str               # stands for the whole change, also the part that is not shown
    whole: bool = True      # the owner sees all of it
    web: str = ""           # why the server is careful: one of WEB


def visible(text: str) -> str:
    """Characters that nobody sees, or that turn the text around, as <U+202E>; a long gap or many empty lines, which push
    text out of sight, as their number."""
    text = "".join(f"<U+{ord(c):04X}>" if (unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp", "Cs", "Co") and c not in "\n\t\u200d"
                                           or _BLANK.match(c) or c == "\ufe0f" and not (before > "\u2000" or before in "#*0123456789"))
                   else c for before, c in zip(" " + text, text))
    text = re.sub(r"[^\S\n]{20,}", lambda m: f"<{len(m[0])} spaces>", text)
    return re.sub(r"(?:^[^\S\n]*\n){6,}", lambda m: f"<{m[0].count(chr(10))} empty lines>\n", text, flags=re.M)


def plain(line: object) -> str:
    """One line for the owner's screen. The name of a folder can hold signs that move the cursor or start a new line."""
    return "".join(c if c.isprintable() or c == "\u200d" else "?" for c in str(line))


def quote(text: str) -> str:
    """Text that is not from this server. A new line gets a sign, and is also a real one, for an app that shows lines."""
    if not text.strip():
        return f"{START}<{'only spaces or empty lines' if text else 'empty line'}>{END}"
    text = _SIGNS.sub(lambda m: f"<U+{ord(m[0]):04X}>", visible(text.removesuffix("\n")))     # the end of the last line says nothing
    return START + re.sub(r"[ \t]*\n", f" {LINE}\n  ", text).rstrip().removeprefix(" " * text.startswith("\n")) + END


def change(before: str, after: str, *, headings: bool = True) -> Parts:
    """The lines that go and come, each group after the heading that it is under."""
    old, new = before.split("\n") if before else [], after.split("\n")
    top = 0
    while top < min(len(old), len(new)) and old[top] == new[top]:
        top += 1
    end = 0
    while end < min(len(old), len(new)) - top and old[-1 - end] == new[-1 - end]:
        end += 1
    a, b = old[top:len(old) - end], new[top:len(new) - end]
    steps = (difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if len(a) * len(b) <= _MOST_PAIRS
             else [("replace", 0, len(a), 0, len(b))])
    places = [(after.count("\n", 0, h.start), h.line.strip()) for h in note_patch.headings(after)] if headings and before else []
    out: Parts = []
    last = ""
    for kind, a1, a2, b1, b2 in steps:
        if kind == "equal":
            continue
        place = next((line for at, line in reversed(places) if at < top + b1), "")
        if place != last:
            out.append(("Under", place))
            last = place
        out += [("REMOVE", "\n".join(a[a1:a2]))] * (a2 > a1) + [("ADD", "\n".join(b[b1:b2]))] * (b2 > b1)
    return out


def _show(parts: Parts) -> str:
    out = []
    for n, (what, text) in enumerate(parts):
        out.append(f"{what} {quote(text)}" + (":" if what == "Under" else "."))
        if what == "ADD" and n and parts[n - 1][0] == "REMOVE" and text.split() == parts[n - 1][1].split():
            out[-1] += " Only spaces or empty lines differ."
    return "\n".join(out)


def to_write(tool: str, rel: str, parts: Parts, most: int, *, web: str = "", new: bool = False) -> Question:
    code = hashlib.sha256(json.dumps([tool, rel, parts, web, new]).encode()).hexdigest()
    lines = [f"The agent wants to {'create' if new else _VERBS[tool]} this note: {quote(rel)}."]
    if new:
        lines.append("The name comes from your settings. You see here what the agent adds to it.")
    if web:
        lines.append(WEB[web])
    shown = _show(parts)
    size, room = len(shown), max(200, most - max(0, len(lines[0]) - 300))       # some apps limit the whole question
    if size > room:
        lines.append(f"ONLY A PART IS SHOWN: {room:,} of {size:,} characters (change {code[:8]}).")
        shown = shown[:room]
        shown += f" ...{END}." if shown.rfind(START) > shown.rfind(END) else " ..."
    lines.append(f"Only the text between {START} and {END} comes from the agent or your note" + (f"; {LINE} is a new line in it." if LINE in shown else "."))
    return Question("\n".join(lines) + "\n\n" + shown, code, size <= room, web)


def _asked(text: str, *what: object) -> Question:
    return Question(text, hashlib.sha256(json.dumps(what).encode()).hexdigest())


_WITH_WEB = " Also in notes from the web, and such text can mislead it."


def to_read(what: str, rel: str = "", *, web: bool = False) -> Question:
    return _asked(f"The agent wants to {what}" + (f" this note: {quote(rel)}." if rel else ".") + _WITH_WEB * web, what, rel, web)


def to_search(query: str, folder: str = "", *, web: bool = False) -> Question:
    """`folder` as it is in the vault, or "" for all notes."""
    where = f" in the folder {quote(folder)}" if folder else ""
    return _asked(f"The agent wants to search your notes{where} for: {quote(query)}." + _WITH_WEB * web, "search", query, folder, web)
