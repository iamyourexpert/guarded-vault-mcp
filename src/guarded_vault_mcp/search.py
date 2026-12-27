"""Plain word search: which words of a query a note holds, how good a match that is, and the lines that show it.

Nothing here decides who may see a note. There is no index: each search reads the notes, so it is always up to date and leaves
no second copy of private text.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass
from typing import Iterable, NamedTuple

from . import note_patch

MOST_QUERY, MOST_WORDS, LINE_LENGTH = 200, 20, 240
_ACCENTS = re.compile("[\u0300-\u036f]")        # on Latin, Greek and Cyrillic letters; the signs of Hindi or Thai carry meaning
_QUOTED = re.compile(r'["\u201c\u201d]([^"\u201c\u201d]*)["\u201c\u201d]|([^\s"\u201c\u201d]+)')
_AROUND = ".,;:!?()[]{}<>'\u2018\u2019*_`~|\\"
# Scripts that put no space between words: Thai to Myanmar, Khmer, kana and Chinese characters.
_NO_SPACES = re.compile("[\u0e00-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")


def fold(text: str) -> str:
    """Without capitals and accents, so that cafe finds Café."""
    return text.lower() if text.isascii() else _ACCENTS.sub("", unicodedata.normalize("NFKD", text).casefold())


class Word(NamedTuple):
    shown: str
    first: str              # must be in the text; quick to check
    start: re.Pattern       # at the start of a word: plan finds planning, but not explanation
    whole: re.Pattern


def words(query: str) -> list[Word]:
    """The words and "quoted phrases" of a query, each one once."""
    found: dict[str, Word] = {}
    for m in _QUOTED.finditer(query):
        shown = " ".join((m[1] or m[2] or "").split()).strip(_AROUND)
        key = fold(shown).strip()
        if key and key not in found:
            pattern = r"\s+".join(map(re.escape, key.split()))
            open_start = _NO_SPACES.match(key) or not re.match(r"\w", key)
            pattern = ("" if open_start else r"(?<!\w)") + pattern
            whole = re.compile(pattern + r"(?!\w)")
            found[key] = Word(shown, key.split()[0], whole if len(key) < 3 and not open_start else re.compile(pattern), whole)
    return list(found.values())


@dataclass(frozen=True)
class Hit:
    """How often each word of the query is in one note. The words stand by their number in the query."""
    text: tuple[int, ...]
    title: tuple[int, ...]      # 2 in the name of the note, 1 in the names of its folders
    whole: tuple[bool, ...]

    def has(self, n: int) -> bool:
        return bool(self.text[n] or self.title[n])


def look(wanted: list[Word], rel: str, text: str) -> Hit | None:
    folders, _, name = fold(rel.removesuffix(".md")).rpartition("/")
    body = fold(text)
    times = tuple(len(w.start.findall(body)) if w.first in body else 0 for w in wanted)
    title = tuple(2 if w.start.search(name) else 1 if w.start.search(folders) else 0 for w in wanted)
    if not any(times) and not any(title):
        return None
    return Hit(times, title, tuple(bool(w.whole.search(name) or t and w.whole.search(body)) for w, t in zip(wanted, times)))


def common(hits: list[Hit], notes: int, count: int) -> set[int]:
    """Words such as "the", which most notes hold. With other words in the query, they say nothing, and to check every
    note for them takes long. In a small vault, a word in most notes can still be the one that counts."""
    if notes < 30:
        return set()
    found = {n for n in range(count) if sum(hit.has(n) for hit in hits) > notes / 2}
    return found if len(found) < count else set()


def weights(hits: Iterable[Hit], notes: int, count: int) -> list[float]:
    """A word that few notes hold says more. One that no note holds counts for nothing."""
    having = [0] * count
    for hit in hits:
        for n in range(count):
            having[n] += hit.has(n)
    return [math.log(1 + notes / h) if h else 0.0 for h in having]


def score(hit: Hit, weight: list[float]) -> float:
    """0 if the note lacks more than half of what the query says."""
    most = sum(weight)
    part = sum(w for n, w in enumerate(weight) if hit.has(n)) / most if most else 0
    if part < 0.5:
        return 0
    return part ** 3 * sum(w * ((1 + math.log(hit.text[n]) if hit.text[n] else 0) + (0, 1, 4)[hit.title[n]] + hit.whole[n])
                           for n, w in enumerate(weight) if hit.has(n))


def _cut(line: str, at: int) -> str:
    """The part of a long line around a place in it."""
    if len(line) <= LINE_LENGTH:
        return line
    start = max(0, min(at - LINE_LENGTH // 3, len(line) - LINE_LENGTH))
    return "..." * (start > 0) + line[start:start + LINE_LENGTH].strip() + "..." * (start + LINE_LENGTH < len(line))


def _place(line: str, folded: int) -> int:
    """The place in the line for one in its folded form, which can be longer."""
    if line.isascii():
        return folded
    size = 0
    for n, c in enumerate(line):
        if size >= folded:
            return n
        size += len(fold(c))
    return len(line)


def passages(wanted: list[Word], weight: list[float], text: str, most: int = 2) -> list[dict[str, str]]:
    """The lines that hold the most of the query, in the order of the note, each with the heading that it is under."""
    found, at = [], 0
    for number, line in enumerate(text.split("\n")):
        low = fold(line)
        starts = {n: m.start() for n, w in enumerate(wanted) if w.first in low and (m := w.start.search(low))}
        if starts:
            best = max(starts, key=lambda n: weight[n])
            found.append((-sum(weight[n] for n in starts), number, at, line, starts[best]))
        at += len(line) + 1
    heads = note_patch.headings(text)
    begins = [h.start for h in heads]
    out = []
    for _, _, at, line, place in sorted(sorted(found)[:most], key=lambda f: f[1]):
        n = bisect_right(begins, at)
        out.append({"heading": heads[n - 1].line.strip() if n else "", "text": _cut(line.strip(), _place(line, place) - (len(line) - len(line.lstrip())))})
    return out
