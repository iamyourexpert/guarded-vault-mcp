"""Read and change the properties (YAML frontmatter) of a note.

Two readers, on purpose. `entries` goes line by line and does not need valid YAML, so a broken or odd block cannot hide a
private mark. `properties` is strict YAML, for values that a tool returns or changes.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import date, datetime
from functools import lru_cache
from typing import Any, Iterator, Optional, Union

import yaml

_HEAD = re.compile(r"---[ \t]*\n(.*?)(?:^---[ \t]*$|\Z)", re.M | re.S)
_BLOCK = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", re.M | re.S)
_LINE = re.compile(r"([ \t]*)(?:[-{][ \t]*)?[\"']?([^\s\"':#{\[][^\"':]{0,60}?)[\"']?[ \t]*:(.*)")     # also without a space after the colon
_MOST = 65536               # characters of frontmatter that are parsed as YAML
_MOST_FILLED = 8 * _MOST    # characters of all its values together, with aliases filled in
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")
_YAML_WORDS = frozenset({"true", "false", "yes", "no", "on", "off", "y", "n", "null", "~"})
# A string without quotes: letters, digits, spaces and _ . - / + only, so YAML cannot read it as structure.
_PLAIN = re.compile(r"[^\W_][\w .\-/+]*(?<! )\Z")
_NUMBER_LIKE = re.compile(r"[-+]?[0-9][0-9_.,:eE+\-TtZz ]*\Z|0[xXoObB][0-9a-fA-F_]*\Z")
# YAML readers and editors disagree on these characters, so they are refused, not escaped.
BAD_CHAR = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]")


def norm_key(s: str) -> str:
    """For comparing names: devices ignore capitals and may store letters with accents in two ways. Names that only look the
    same are one here too, so a match may close something, and access.same_place says if it may open something. A sign that
    looks like a slash does not start a new folder."""
    return "/".join(unicodedata.normalize("NFKC", part).casefold().replace("/", "\u2044") for part in s.split("/"))


def squash(name: str) -> str:
    """One spelling for "No AI", "no-ai", "noAI" and "no_ai"."""
    return re.sub(r"[\s_-]", "", norm_key(name))


def lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


class TooMuchText(Exception):
    """A few lines of YAML, with aliases of aliases, that stand for a very long text. Nobody can check it, so the call stops.
    Not a ValueError: that would count as properties that just cannot be read."""


class StrictLoader(yaml.SafeLoader):
    """No aliases, merges or repeated keys: one literal value for each name."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("YAML aliases are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        out, names = {}, set()
        for key, value in node.value:
            name = self.construct_object(key, deep=True)
            if not isinstance(name, str):
                raise ValueError(f"the name {name!r} needs quotes")
            if norm_key(name) in names:
                raise ValueError(f"{name} is there twice")
            names.add(norm_key(name))
            out[name] = self.construct_object(value, deep=True)
        return out


def _parse(raw: str) -> Optional[dict]:
    try:
        values = yaml.load(raw, Loader=StrictLoader) if len(raw) <= _MOST else None
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError, TypeError):
        return None
    return values if isinstance(values, dict) else None


def properties(text: str) -> Optional[dict]:
    """The properties as YAML values, or None if there are none or they are not plain YAML."""
    m = _BLOCK.match(lf(text).removeprefix("\ufeff"))
    return _parse(m[1]) if m else None


def entries(text: str) -> Iterator[tuple[str, str]]:
    """(squashed name, value as text) for everything in the block that looks like a property, also inside other ones."""
    m = _HEAD.match(lf(text).removeprefix("\ufeff"))
    return iter(_entries(m[1])) if m else iter(())


@lru_cache(maxsize=20_000)
def _entries(block: str) -> tuple[tuple[str, str], ...]:
    """Each check of a note asks for them, and a search checks many notes."""
    out, lines = [], block.split("\n")
    for i, line in enumerate(lines):
        k = _LINE.match(line)
        if not k:
            continue
        value, last = [k[3]], i + 20 if line[0] in " \t-{" else len(lines)
        for j in range(i + 1, min(last, len(lines))):
            if not lines[j].strip() or lines[j].lstrip().startswith("#"):       # YAML looks past these too
                continue
            if not lines[j].startswith((" ", "\t", "-")):
                break
            value.append(lines[j])
        out.append((squash(k[2]), "\n".join(value)))
    values = _parse(block)
    if values is None:                      # an alias, a name that is there twice or is a number: other programs still read it
        out.extend((squash(name), json.dumps(value, ensure_ascii=False)) for name, value in _nodes(block) or ())
    for name, value in (values or {}).items():              # {a: b} on one line, escapes, and names in odd quotes
        out.append((squash(name), json.dumps(shown(value), ensure_ascii=False)))
    return tuple(out)


def readable(text: str) -> bool:
    """False if the note has a block of properties that StrictLoader refuses, so that programs may differ about what it says."""
    m = _BLOCK.match(lf(text).removeprefix("\ufeff"))
    try:
        return not m or len(m[1]) <= _MOST and (yaml.load(m[1], Loader=StrictLoader), True)[1]
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError, TypeError):
        return False


def nodes(text: str) -> tuple[tuple[str, str], ...]:
    """(name, value as text) for each property as a program reads it that is less strict: aliases filled in, repeated names, any kind of name."""
    m = _BLOCK.match(lf(text).removeprefix("\ufeff"))
    return _nodes(m[1]) or () if m else ()


def block_nodes(block: str) -> Optional[tuple[tuple[str, str], ...]]:
    """The same for YAML in a code block, or None if it is not YAML."""
    if len(block) > _MOST:
        raise TooMuchText
    return _nodes(block)


def _nodes(block: str) -> Optional[tuple[tuple[str, str], ...]]:
    found = _filled(block)
    if isinstance(found, str):
        raise TooMuchText
    return found


@lru_cache(maxsize=200)
def _filled(block: str) -> Union[tuple[tuple[str, str], ...], str, None]:
    """The names and values, None if it is not YAML, or "too much". That is kept too, so that one odd note does not slow each search."""
    known: dict[int, str] = {}              # each node once, so that aliases of aliases take no time
    filled = 0

    def count(text: str) -> str:
        nonlocal filled
        filled += len(text)
        if filled > _MOST_FILLED:
            raise TooMuchText
        return text

    def flat(node: yaml.Node) -> str:
        if id(node) not in known:
            known[id(node)] = ""            # a node that holds itself
            parts, room = [], _MOST
            for part in [node.value] if isinstance(node, yaml.ScalarNode) else (
                    flat(x) for n in node.value for x in (n if isinstance(n, tuple) else (n,))):
                parts.append(part[:room])
                room -= len(part) + 1
                if room <= 0:               # before the text is put together, or it can take all memory
                    break
            known[id(node)] = count(" ".join(parts))
        return known[id(node)]

    try:
        root = yaml.compose(block, Loader=yaml.SafeLoader) if len(block) <= _MOST else None
        out, todo, done = [], [root] if root else [], set()
        while todo:
            node = todo.pop()
            if id(node) in done or isinstance(node, yaml.ScalarNode):
                continue
            done.add(id(node))
            for n in node.value:
                if isinstance(n, tuple):
                    out.append((count(flat(n[0])), count(flat(n[1]))))
                todo.extend(n if isinstance(n, tuple) else (n,))
        return tuple(out)
    except TooMuchText:
        return "too much"
    except (yaml.YAMLError, ValueError, RecursionError):
        return None


def words(value: str) -> list[str]:
    """The words of a value, without a comment."""
    return re.findall(r"\w+", re.sub(r"(?:^|\s)#.*", "", value, flags=re.M).casefold())


def shown(value: Any) -> Any:
    """A value as JSON can hold it."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, int) and value.bit_length() > 1000:    # Python does not turn a very long number into text
        return "a very long number"
    if isinstance(value, list):
        return [shown(v) for v in value]
    known = value is None or isinstance(value, (str, int)) or isinstance(value, float) and math.isfinite(value)
    return value if known else str(value)


def same(a: Any, b: Any) -> bool:
    if type(a) is not type(b):
        return False
    return len(a) == len(b) and all(map(same, a, b)) if isinstance(a, list) else a == b


def is_plain_date(v: str) -> bool:
    try:
        return bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v) and date.fromisoformat(v))
    except ValueError:
        return False


def scalar(name: str, v: Any, *, keep_kind: bool = False) -> str:
    """One YAML value. Text stays without quotes only when YAML reads the same text back, so a value can never change
    the structure. A date given as text is written as a date, unless keep_kind is set. Raises ValueError."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError(f"property {name} must be a finite number")
        return str(v)
    if type(v) in (date, datetime):
        return v.isoformat()
    if not isinstance(v, str):
        raise ValueError(f"property {name} must be one line of text, a number, true or false, or a list of those")
    if BAD_CHAR.search(v):
        raise ValueError(f"property {name} holds a line break or another control character")
    if _PLAIN.match(v) and v.lower() not in _YAML_WORDS and (
            not _NUMBER_LIKE.match(v) or (not keep_kind and is_plain_date(v))):
        return v
    return json.dumps(v, ensure_ascii=False)


def add_mark(text: str, name: str) -> str:
    """Set `name: true` in a note with "\n" line ends. If its properties cannot be changed safely, put it at the end as a tag."""
    try:
        if _BLOCK.match(text):
            return change(text, {name: True})
        if not text.startswith(("---", "\ufeff")):
            return f"---\n{name}: true\n---\n{text}"
    except ValueError:
        pass
    return f"{text.rstrip()}\n\n#{name}\n"


def change(text: str, updates: dict, *, keep_kind: bool = False) -> str:
    """Set properties in a note with "\\n" line ends. Everything else in the block stays as it is, or ValueError."""
    m = _BLOCK.match(text)
    if not m:
        raise ValueError("the note has no properties block to change")
    lines = m[1].removesuffix("\n").split("\n") if m[1] else []
    for name, v in updates.items():
        if not isinstance(name, str) or not KEY.match(name) or name.lower() in _YAML_WORDS - {"y", "n"}:
            raise ValueError("a property name may hold only letters, digits, - and _, and starts with a letter")
        if v is None and keep_kind:
            value = "null"
        elif isinstance(v, list):
            value = "[" + ", ".join(scalar(name, x, keep_kind=keep_kind) for x in v) + "]"
        else:
            value = scalar(name, v, keep_kind=keep_kind)
        at = [i for i, line in enumerate(lines) if re.match(rf"{re.escape(name)}\s*:", line)]
        if len(at) > 1:
            raise ValueError(f"property {name} is in the note twice")
        if at:
            end = at[0] + 1
            while end < len(lines) and lines[end].startswith((" ", "\t", "- ")):
                end += 1                                # the old value on its own lines
            lines[at[0]:end] = [f"{name}: {value}"]
        else:
            lines.append(f"{name}: {value}")
    after = "---\n" + "\n".join(lines) + "\n---\n" + text[m.end():]
    old, new = _parse(m[1] or "{}"), properties(after)
    if old is not None and (new is None or set(new) != set(old) | set(updates)
                            or any(not same(new[k], x) for k, x in old.items() if k not in updates)):
        raise ValueError("the properties cannot be changed without a change to other ones")
    return after
