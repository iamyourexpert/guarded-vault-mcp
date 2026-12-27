"""
Text edits for patch_note: find a heading, then replace, append or swap text.

Pure functions over one note's text, no I/O and no policy. core.py owns
every rule about who may write where; this module only decides whether an edit is
unambiguous. When it is not, it raises PatchError and nothing is written.

Headings are found the way Obsidian shows them: `#` lines inside code blocks and
frontmatter are not headings. A heading matches exactly, or, failing that, with
emoji, capitals, spacing and `#` marks ignored, as long as only one fits.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Optional

_HEADING = re.compile(r"^(#{1,6})[ \t]+\S")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FRONTMATTER = re.compile(r"\A---\n.*?^---[ \t]*(?:\n|\Z)", re.M | re.S)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")
_BAD_HEADING_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")
_LINE_AT_END = re.compile(r"(?:\A|\n)[ \t]*\n[ \t]*---\Z|\A---\Z")
_MAX_LISTED = 40


class PatchError(Exception):
    """An edit that cannot be made safely. `reason` is a short key for the audit
    line (it never holds note text); `message` is what the agent is told."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class Heading:
    level: int
    line: str       # as written, without trailing spaces
    start: int      # offset of the heading line
    body: int       # offset of the first character after it


def _scan(text: str) -> tuple[list[Heading], bool]:
    """The note's headings, and whether a code block is still open at the end."""
    fm = _FRONTMATTER.match(text)
    pos = fm.end() if fm else 0
    out: list[Heading] = []
    fence = ""
    for raw in re.findall(r"[^\n]*\n|[^\n]+", text[pos:]):
        line = raw.rstrip("\n")
        m = _FENCE.match(line)
        if fence:
            if m and m[1][0] == fence[0] and len(m[1]) >= len(fence) and not m[2].strip():
                fence = ""
        elif m and not (m[1][0] == "`" and "`" in m[2]):
            fence = m[1]
        else:
            h = _HEADING.match(line)
            if h:
                out.append(Heading(len(h[1]), line.rstrip(), pos, pos + len(raw)))
        pos += len(raw)
    return out, bool(fence)


def headings(text: str) -> list[Heading]:
    return _scan(text)[0]


def heading_key(heading: str) -> str:
    """What a heading says, without emoji, symbols, capitals, spacing or `#` marks."""
    s = re.sub(r"^\s*#{1,6}(?=\s)|\s#+\s*$", "", heading)
    s = unicodedata.normalize("NFKC", s).casefold()
    # Combining marks stay (they carry meaning in Hindi and Nepali), bar the emoji variation selectors.
    s = "".join(c for c in s if unicodedata.category(c) not in ("So", "Sk", "Cf", "Me", "Cs", "Co", "Cn")
                and not "\ufe00" <= c <= "\ufe0f")
    return " ".join(s.split())


def _listing(hs: list[Heading]) -> str:
    if not hs:
        return "The note has no headings."
    shown = "; ".join(h.line for h in hs[:_MAX_LISTED])
    more = f"; and {len(hs) - _MAX_LISTED} more" if len(hs) > _MAX_LISTED else ""
    return f"Headings in this note: {shown}{more}"


def find_heading(text: str, wanted: Any) -> Optional[Heading]:
    """The one heading `wanted` means, or None if there is none. Refuses if several fit."""
    if not isinstance(wanted, str) or not wanted.strip() or _BAD_HEADING_CHARS.search(wanted):
        raise PatchError("bad_args", "a heading must be one line of text, for example \"## Notes\"")
    hs = headings(text)
    found = [h for h in hs if h.line == wanted.rstrip()]
    if not found:
        key = heading_key(wanted)
        found = [h for h in hs if key and heading_key(h.line) == key]
        marks = re.match(r"^(#{1,6})\s", wanted)
        if len(found) > 1 and marks:
            found = [h for h in found if h.level == len(marks[1])] or found
    if len(found) > 1:
        raise PatchError("heading_ambiguous",
                         f"{len(found)} headings match {wanted!r}. Use \"replace\" with text that appears once instead. "
                         + _listing(hs))
    return found[0] if found else None


def section_end(text: str, h: Heading) -> int:
    """Where the section ends: the next heading of the same or a higher level."""
    return next((x.start for x in headings(text) if x.start > h.start and x.level <= h.level), len(text))


def section_text(text: str, wanted: str) -> Optional[str]:
    h = find_heading(text, wanted)
    return None if h is None else text[h.start:section_end(text, h)]


def _clean_body(body: Any, wanted: str, level: int) -> str:
    """The new text for a section, without a repeat of the section's own heading."""
    if not isinstance(body, str):
        raise PatchError("bad_args", "the text for a section must be a string")
    body = body.replace("\r\n", "\n").strip("\n")
    hs, still_open = _scan(body)
    if still_open:
        raise PatchError("open_code_block", "the text opens a code block and never closes it")
    if hs and hs[0].start == 0 and hs[0].level == level and heading_key(hs[0].line) == heading_key(wanted):
        body = body[hs[0].body:].strip("\n")
        hs = headings(body)
    bad = next((h for h in hs if h.level <= level), None)
    if bad:
        raise PatchError("heading_in_text",
                         f"the text holds {bad.line!r}, which would end the section. Use a lower heading level")
    return body


def _missing(text: str, wanted: str) -> PatchError:
    return PatchError("heading_not_found",
                      f"no heading matches {wanted!r}. To add it as a new section, pass \"create_missing\": true. "
                      + _listing(headings(text)))


def _add_section(text: str, wanted: str, body: Any) -> str:
    line = wanted.strip()
    if not _HEADING.match(line):
        if line.startswith("#"):
            raise PatchError("bad_args", f"{wanted!r} is not a markdown heading")
        line = f"## {line}"
    if _scan(text)[1]:
        raise PatchError("open_code_block", "the note ends inside an open code block, so a section cannot be added")
    body = _clean_body(body, line, len(line) - len(line.lstrip("#")))
    head = text.rstrip("\n")
    return (head + "\n\n" if head else "") + line + "\n" + (f"\n{body}\n" if body else "")


def replace_section(text: str, wanted: str, body: Any, *, create_missing: bool = False,
                    remove_subsections: bool = False) -> str:
    """Replace everything under a heading. The heading line stays as written."""
    h = find_heading(text, wanted)
    if h is None:
        if create_missing:
            return _add_section(text, wanted, body)
        raise _missing(text, wanted)
    body = _clean_body(body, h.line, h.level)
    end = section_end(text, h)
    if not remove_subsections:
        kept = [heading_key(x.line) or x.line for x in headings(body)]
        lost = []
        for x in headings(text):
            if h.start < x.start < end:
                key = heading_key(x.line) or x.line
                if key in kept:
                    kept.remove(key)
                else:
                    lost.append(x.line)
        if lost:
            raise PatchError("would_drop_subsections",
                             f"this would delete the subsections under {h.line!r}: {'; '.join(lost[:_MAX_LISTED])}. "
                             "Use \"append\" or \"replace\" for a smaller edit, include them in the text, or pass "
                             "\"remove_subsections\": true if the user asked for them to go")
    head, tail = text[:h.body], text[end:]
    if not head.endswith("\n"):
        head += "\n"
    if not body:
        return head + "\n" + tail
    return head + "\n" + body + ("\n\n" if tail else "\n") + tail


def _kind(line: str) -> str:
    if _BULLET.match(line):
        return "list"
    return "table" if line.lstrip().startswith("|") else ""


def append_to_section(text: str, wanted: str, addition: Any, *, create_missing: bool = False) -> str:
    """Add text at the end of a section's own text, before its first subsection."""
    if isinstance(addition, str) and not addition.strip():
        raise PatchError("bad_args", "nothing to append")
    h = find_heading(text, wanted)
    if h is None:
        if create_missing:
            return _add_section(text, wanted, addition)
        raise _missing(text, wanted)
    addition = _clean_body(addition, h.line, h.level)
    if not addition:
        raise PatchError("bad_args", "nothing to append")
    end = next((x.start for x in headings(text) if x.start > h.start), len(text))
    if end == len(text) and _scan(text)[1]:
        raise PatchError("open_code_block", "the section ends inside an open code block")
    head, own, tail = text[:h.body], text[h.body:end].rstrip(), text[end:]
    line = _LINE_AT_END.search(own)         # a dividing line stays below the new text
    if line:
        own, tail = own[:line.start()].rstrip(), "---\n" + ("\n" + tail if tail else "")
    if not head.endswith("\n"):
        head += "\n"
    if own:
        kind = _kind(own.split("\n")[-1])
        own += "\n" if kind and kind == _kind(addition.split("\n")[0]) else "\n\n"
    else:
        own = "\n"
    return head + own + addition + ("\n\n" if tail else "\n") + tail


def append_at_end(text: str, addition: str) -> str:
    """Add text at the end of the note, for notes without a heading to add to."""
    if _scan(text)[1] or _scan(addition)[1]:
        raise PatchError("open_code_block", "the note or the text ends inside an open code block")
    own, addition = text.rstrip(), addition.strip("\n")
    if not own:
        return addition + "\n"
    kind = _kind(own.split("\n")[-1])
    return own + ("\n" if kind and kind == _kind(addition.split("\n")[0]) else "\n\n") + addition + "\n"


def replace_text(text: str, old: Any, new: Any) -> str:
    """Swap one exact piece of the note's body. Frontmatter is never touched."""
    if not isinstance(old, str) or not isinstance(new, str) or not old.strip():
        raise PatchError("bad_args", "each \"replace\" item needs old_text and new_text")
    old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    fm = _FRONTMATTER.match(text)
    at = fm.end() if fm else 0
    body = text[at:]
    n = body.count(old)
    if n == 0:
        raise PatchError("text_not_found",
                         "old_text is not in the note's body. Copy it exactly from read_note, including spaces and "
                         "punctuation. For properties use \"frontmatter\"")
    if n > 1 or body.find(old, body.find(old) + 1) != -1:
        raise PatchError("text_ambiguous", "old_text appears more than once. Include more of the text around it")
    return text[:at] + body.replace(old, new, 1)
