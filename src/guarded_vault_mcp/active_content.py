"""What in a note runs, or calls out, when a device shows it.

Used by core.py on the whole note before and after an edit, never on the edit alone: a harmless
word placed inside an existing script is a change to that script. The rule:

  * a script already in the note stays exactly as it is, and the text around it can be edited;
  * a new script is refused, unless the same script is in a trusted note (the human-only templates);
  * a script example that a code block or a comment keeps off stays off, and a live one stays on;
  * a new remote embed is refused (opening the note would call its server). Links are fine.

This finds text; it does not parse Markdown as Obsidian does. Where the two could differ it takes the
larger piece, so a wrong guess refuses an edit and never lets a script through. It knows Dataview, Templater, Tasks,
Excalidraw and a few more plugins that run code or load pictures; another one needs a line here.
Standard library only.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from itertools import islice
from typing import Callable, Iterable, Iterator, Optional

Span = tuple[str, int, int]             # kind, start, end
Piece = tuple[str, int, int, bool]      # kind, hash and length of the exact text, and whether something keeps it off

_FENCE = re.compile(r"(`{3,}|~{3,})[ \t]*([^\n]*)")
_CLOSER = re.compile(r"([ \t>]*)(`{3,}|~{3,})[ \t]*\Z")
# What may stand before a fence on its line: quotes, list and task markers, a footnote label.
_MARKERS = re.compile(r"(?:[ \t>]|[-*+][ \t]|\d+[.)][ \t]|\[.\][ \t]|\[\^[^\]\n]+\]:)*\Z")
_LANGUAGE = re.compile(r"(dataviewjs|dataview|base|tasks|mermaid|cardlink|embed|leaflet|chartsview)(?![\w-])|(datacore(?:jsx?|tsx?)|js-engine|meta-bind[\w-]*|"
                       r"run-[\w-]+|buttons?|customjs|jsx)(?![\w-])", re.I)
# Dataview shows a text as Markdown and reads the whole vault. A query that joins texts can build the address of a picture
# with data from any note in it, and the picture then sends that data out. So a query may select and compare, not join.
_QUERY_TEXT = re.compile(r'"((?:[^"\\]|\\.)*)("?)', re.S)
_QUERY_EMBED = re.compile(r"[<\[\]\\\n]|//")
_QUERY_COMMENT = re.compile(r"^[ \t>]*//[^\n]*", re.M)
_QUERY_WORDS = frozenset("table list task calendar without id from where and or not sort by group flatten as limit in asc desc".split())
_QUERY_SAFE = _QUERY_WORDS | frozenset("""date dur contains icontains econtains containsword length number round trunc floor ceil
    min max average any all none startswith endswith lower upper typeof nonnull filter map sort reverse unique default ldefault
    choice link dateformat durationformat striptime regextest regexmatch""".split())
_QUERY_CALL = re.compile(r"([^\W\d][\w-]*)\s*\(")
_QUERY_JOIN = re.compile(r"\+(?!\s*(?:\d|dur\(\s*(?:\"\"|\d[\w\s,.]*)\)))|[\])]\s*\(|//")    # a date plus 7 days is fine
_BASE_EMBED = re.compile(r"<[a-z/!\"']|!\[|\]\(|//|\b(?:image|html)\s*\(|\b(?:formulas|summaries|image)\b[\"']?\s*:", re.I)
_DIAGRAM_LOADS = re.compile(r"\bimg\b[\"']?\s*:|themeCSS|\burl\s*\(|@import", re.I)
_CARD_LOADS = re.compile(r"^(?![ \t>]*[\"']?url[\"']?\s*:)[^\n]*(?://|\\/)|dataviewjs", re.I | re.M)
_INLINE_QUERY = re.compile(r"(?<!`)(?P<ticks>`+)(?!`)[\s>]*=(?!=)|(?P<block>^[ \t>]*(?:```|~~~)[^\n]*\n)?^[ \t>]*=(?!=)", re.M)
_FENCE_LINE = re.compile(r"\n[ \t>]*(?:```|~~~)")
_TASKS_CODE = re.compile(r"by[\s\\>]+function|\{\{", re.I)     # {{...}} can expand to "by function"
_INLINE_JS = re.compile(r"(?<!`)(?P<ticks>`+)(?!`)[\s>]*\$="
                        r"|(?:^[ \t>]*(?:```|~~~)[^\n]*\n)?^(?:[ \t>]|[-*+][ \t]|\d+[.)][ \t])*\$=", re.M)
_BLANK_LINE = re.compile(r"\n[ \t>]*\n")
_KEY_NAMES = r"(?:excalidraw-onload-script|TQ_extra_instructions)\b[^\n]*(?:\n[ \t:]+[^\n]*)*"
_KEYS = re.compile(r"^[ \t]*[\"']?" + _KEY_NAMES, re.I | re.M)
_ANY_KEYS = re.compile(_KEY_NAMES, re.I)
_HEAD = re.compile(r"\ufeff?---[ \t]*\n.*?(?:^---[ \t]*$|\Z)", re.M | re.S)
_ESCAPED = re.compile(r"\\(?:x([0-9a-f]{2})|u([0-9a-f]{4})|U([0-9a-f]{8})|\n[ \t]*|/)", re.I)
# A property that themes, plugins and card views show as a picture.
_PICTURE_KEY = re.compile(r"(?<![\w-])(?:cover|banner|image|img|thumbnail|poster|photo|picture)[\w -]{0,20}[\"']?[ \t]*:"
                          r"([^\n]*(?:\n[ \t-]+[^\n]*)*)", re.I)
_DRAWING_FILE = re.compile(r"^[0-9a-f]{6,}:[ \t]*[\"'<]?[a-z][a-z0-9+.-]*:[^\n]*", re.I | re.M)
# In any HTML tag: an event handler, or an address that loads by itself.
_HTML_ACTIVE = re.compile(r"(?:[\s\"'/]on[a-z]{3,30}\s*=|\bsrcdoc\b|\burl\s*\(|@import\b|\bbackground\s*=)[^\n]{0,200}", re.I)
_TAG_START = re.compile(r"<[a-z]", re.I)
_TAG = re.compile(r"<\s*([a-z][\w-]*)", re.I)
_TAG_ALWAYS = frozenset({"style", "webview", "meta", "base", "portal"})
_CSS_ESCAPE = re.compile(r"/\*.*?\*/|\\(?:([0-9a-f]{1,6})[ \t\n]?|\n|(.))", re.I | re.S)
_CSS_CALL = re.compile(r"([\w-]+)\s*\(")
_CSS_SAFE = frozenset("""rgb rgba hsl hsla hwb lab lch oklab oklch color color-mix var calc min max clamp minmax repeat translate
    translatex translatey rotate scale blur linear-gradient radial-gradient conic-gradient cubic-bezier""".split())
_HTML_CODE = re.compile(r"<\s*code\b", re.I)
_REMOTE_TAG = re.compile(r"<\s*(?:img|image|iframe|frame|video|audio|source|track|embed|object|link|base|input)\b", re.I)
_TAG_REST = re.compile(r"(?:\"[^\"]*\"|'[^']*'|[^'\">])*>")
_TAG_MOST = 1000            # characters; a longer tag is treated as remote
_BRACKET = re.compile(r"\\.|!\[\[|!\[|\[|\]|\n[ \t>]*\n", re.S)
_ADDRESS = re.compile(r"\(\s*<?([^\s>)]{0,200})")
_REF_DEF = re.compile(r"\]:\s*<?([^\s>]{1,200})")


def _char(code: str) -> str:
    n = int(code, 16)
    return chr(n) if n <= 0x10FFFF else "?"


def _decoded(text: str) -> str:
    """Text in quotes as YAML reads it: escapes, and a line that goes on after a backslash."""
    return _ESCAPED.sub(lambda m: _char(m[1] or m[2] or m[3]) if m[1] or m[2] or m[3] else "/" if m[0] == "\\/" else "", text)


def _remote(address: str) -> bool:
    a = re.sub(r"[\t\n\r]", "", html.unescape(address)).strip(" ".join(map(chr, range(33)))).lower()     # a browser drops these too
    # A backslash is an escape in Markdown and a slash in an address, so try both.
    return any(x.startswith("//") or re.match(r"(?!data:image/(?!svg))[a-z][a-z0-9+.-]*:", x)
               for x in (a.replace("\\", "/"), re.sub(r"\\(?=[^\w\s])", "", a)))


def _plain(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _fences(text: str) -> Iterator[Span]:
    lines = text.split("\n")
    at = [0]                                # where each line starts
    for line in lines:
        at.append(at[-1] + len(line) + 1)
    closers = []                            # line, character, length, quote depth, column
    for i, line in enumerate(lines):
        c = _CLOSER.match(line)
        if c:
            closers.append((i, c[2][0], len(c[2]), c[1].count(">"), len(c[1].expandtabs(4))))
    covered: Counter[str] = Counter()       # the furthest line that an earlier piece holds
    first = 0
    for i, line in enumerate(lines):
        m = _FENCE.search(line)
        lang = _LANGUAGE.match(html.unescape(m[2])) if m else None
        if not lang:
            continue
        end = i + 1
        before = line[:m.start()]
        if _MARKERS.match(before):          # otherwise it is code inside a sentence: that line only
            depth, column = before.count(">"), len(before.expandtabs(4))
            while first < len(closers) and closers[first][0] <= i:
                first += 1
            end = next((n + 1 for n, char, length, d, col in islice(closers, first, None)
                        if char == m[1][0] and length >= len(m[1]) and d == depth and col <= column), len(lines))
        # A script may start inside another one's range: a list can end the first without a closing fence.
        kind = lang[1].lower() if lang[1] else "plugin_code"
        if end > covered[kind]:
            covered[kind] = end
            span = at[i], min(at[end] - 1, len(text))
            piece = text[span[0]:span[1]]
            if kind in ("dataviewjs", "plugin_code"):
                yield kind, *span
            elif kind == "tasks":
                if _TASKS_CODE.search(piece):
                    yield "tasks_function", *span
            elif kind == "mermaid":
                if _DIAGRAM_LOADS.search(html.unescape(_decoded(piece))):
                    yield "remote_diagram", *span
            elif kind in ("cardlink", "embed", "leaflet", "chartsview"):
                if _CARD_LOADS.search(_decoded(piece)):
                    yield "remote_card", *span
            elif _query_embeds(text[min(at[i + 1], span[1]):span[1]]) if kind == "dataview" else _BASE_EMBED.search(_decoded(piece)):
                yield "query_embed", *span
        if end == len(lines) and kind == "dataviewjs":
            return                          # the rest of the note is in this piece


def _query_embeds(query: str) -> bool:
    """The query holds a text with Markdown, HTML or an address, or it can join texts into one."""
    query = _QUERY_COMMENT.sub("", query)
    code, pos = [], 0
    for m in _QUERY_TEXT.finditer(query):
        if not m[2] or _QUERY_EMBED.search(m[1]):
            return True
        code.append(query[pos:m.start()] + '""')
        pos = m.end()
    rest = "".join(code) + query[pos:]
    return bool(_QUERY_JOIN.search(rest)) or any(m[1].lower() not in _QUERY_SAFE for m in _QUERY_CALL.finditer(rest))


def _spans(text: str, start: re.Pattern, end: str, kind: str) -> Iterator[Span]:
    pos = 0
    closing = re.compile(end, re.I)
    while m := start.search(text, pos):
        stop = closing.search(text, m.end())
        pos = stop.end() if stop else len(text)
        yield kind, m.start(), pos


def _inline_js(text: str) -> Iterator[Span]:
    pos = 0
    while m := _INLINE_JS.search(text, pos):
        ticks = m["ticks"]
        if ticks and len(ticks) < 3:
            stop = re.compile(rf"(?<!`){ticks}(?!`)").search(text, m.end())
            limit = stop.end() if stop else len(text)
            blank = _BLANK_LINE.search(text, m.end(), limit)
            end = blank.start() if blank else limit
        else:                               # a code block that starts with $=: rare, so take the rest of the note
            end = len(text)
        yield "inline_js", m.start(), end
        pos = m.end() if end < len(text) else end       # the next one may start inside this one


def _inline_queries(text: str) -> Iterator[Span]:
    pos = 0
    while m := _INLINE_QUERY.search(text, pos):
        closing = re.compile(rf"(?<!`){m['ticks']}(?!`)") if m["ticks"] else _FENCE_LINE if m["block"] else _BLANK_LINE
        stop = closing.search(text, m.end())
        end = stop.start() if stop else len(text)
        if m["ticks"] and len(m["ticks"]) < 3 and (blank := _BLANK_LINE.search(text, m.end(), end)):
            end = blank.start()
        if _query_embeds(text[m.end():end]):
            yield "query_embed", m.start(), end
        pos = m.end() if m["ticks"] else max(end, m.end())     # a later line of the same block was in this piece


def _html_code(text: str) -> Iterator[Span]:
    for kind, start, end in _spans(text, _HTML_CODE, r"</\s*code\s*>", "inline_js"):
        piece = text[start:end]
        tag = html.unescape(piece.split(">", 1)[0])
        shown = html.unescape(re.sub(r"<[^<>]*>", "", piece))
        if shown.strip().startswith("=") and _query_embeds(shown.strip()[1:]):
            yield "query_embed", start, end
        if (re.search(r"dataview|tasks|language-(?:base|mermaid)", tag, re.I) or re.sub(r"[\s\\*_~=]", "", shown).startswith("$")
                or "<" in shown and "$" in shown):
            yield kind, start, end


def _off(text: str) -> list[tuple[int, int]]:
    """The ranges that a code block or a comment keeps off, in order."""
    ranges, opened, at = [], None, 0
    for line in text.split("\n"):
        m = _FENCE.search(line)
        if m and _MARKERS.match(line[:m.start()]):
            if opened is None:
                if m[1][0] == "~" or "`" not in m[2]:
                    opened = m[1], at + len(line) + 1
            elif m[1].startswith(opened[0]) and not m[2].strip():
                ranges.append((opened[1], at))
                opened = None
        at += len(line) + 1
    if opened:
        ranges.append((opened[1], len(text) + 1))
    blocks, pos = list(ranges), 0
    for m in re.finditer(r"%%.*?(?:%%|\Z)|<!--.*?(?:-->|\Z)", text, re.S):
        while pos < len(blocks) and blocks[pos][1] < m.start():
            pos += 1
        if pos == len(blocks) or m.start() < blocks[pos][0]:       # not a comment sign inside a code block
            ranges.append(m.span())
    return sorted(ranges)


def scripts(text: str) -> Counter[Piece]:
    text = _plain(text)
    spans = [*_fences(text), *_inline_js(text), *_inline_queries(text), *_html_code(text), *_spans(text, re.compile(r"<%"), r"%>", "templater"),
             *_spans(text, re.compile(r"<\s*script", re.I), r"</\s*script\s*>", "script_tag"),
             *(("plugin_key", *m.span()) for m in _KEYS.finditer(text))]
    found: Counter[Piece] = Counter()
    off, i, reach = _off(text) if spans else [], 0, 0
    for kind, start, end in sorted(spans, key=lambda s: s[1]):
        while i < len(off) and off[i][0] <= start:
            reach = max(reach, off[i][1])
            i += 1
        piece = text[start:end]
        found[(kind, hash(piece), len(piece), start < reach)] += 1
    head = _HEAD.match(text)
    if head:                                # a key that YAML reads but that does not start its line, or is escaped
        found.update(("plugin_key", hash(m[0]), len(m[0]), False) for m in _ANY_KEYS.finditer(_decoded(head[0])))
    return found


def _images(text: str) -> Iterator[str]:
    """Markdown images with a remote address. Brackets are matched in one pass, because the text of an image
    may hold brackets of its own."""
    defs = str(hash(tuple(sorted({m[1] for m in _REF_DEF.finditer(text) if _remote(m[1])})))) if any(
        _remote(m[1]) for m in _REF_DEF.finditer(text)) else ""
    opened: list[tuple[bool, int]] = []     # image or not, where it starts
    loose = None                            # an image whose closing bracket was unclear, for example in `code`
    for m in _BRACKET.finditer(text):
        token = m[0]
        if token.startswith("\n"):
            opened, loose = [], None
        elif token in ("![", "[", "![["):
            opened.append((token != "[", m.start()))
            if token == "![[":
                opened.append((False, m.start() + 2))
        elif token == "]":
            image, start = opened.pop() if opened else (loose is not None, loose)
            address = _ADDRESS.match(text, m.end())
            if image and address and _remote(address[1]):
                yield text[start:address.end()]
            elif image and not address:
                loose = start
                if defs and not text.startswith("![[", start):
                    yield text[start:m.end()] + defs


def _css_loads(tag: str) -> bool:
    """The style of a tag, after HTML codes and CSS escapes, calls something that can load."""
    plain = _CSS_ESCAPE.sub(lambda m: _char(m[1]) if m[1] else m[2] or "", html.unescape(tag))
    style = re.search(r"\bstyle\s*=", plain, re.I)
    return bool(style) and any(m[1].lower() not in _CSS_SAFE for m in _CSS_CALL.finditer(plain, style.end()))


def _tags(text: str) -> Iterator[str]:
    done = 0
    for m in _TAG.finditer(text):
        if m.start() < done:                # inside a style element
            continue
        if m[1].lower() in _TAG_ALWAYS:
            stop = re.compile(r"</\s*style", re.I).search(text, m.end()) if m[1].lower() == "style" else m
            done = stop.end() if stop else len(text)
            yield text[m.start():done]
            continue
        window = text[m.end():m.end() + _TAG_MOST]
        rest = _TAG_REST.match(window) if ">" in window else None
        tag = rest[0] if rest else window
        if ("(" in tag or "\\" in tag or "&" in tag) and _css_loads(tag):
            yield m[0] + tag


def remote_embeds(text: str) -> Counter[str]:
    text = _plain(text)
    found = _loads(text)
    head = _HEAD.match(text)
    if head:
        plain = _decoded(head[0])
        found.update(m[0] for m in _PICTURE_KEY.finditer(plain) if re.search(r"//|\b(?!data:image)[a-z][a-z0-9+.-]*:(?=\S)", m[1], re.I))
        if plain != head[0]:                # an address in a property that is written with escapes
            found.update({f"property {k}": n for k, n in _loads(plain).items()})
        if "excalidraw" in plain.lower():
            found.update(m[0] for m in _DRAWING_FILE.finditer(text))
    return found


def _loads(text: str) -> Counter[str]:
    found: Counter[str] = Counter([*_images(text), *_tags(text)])
    for m in _REMOTE_TAG.finditer(text):
        window = text[m.end():m.end() + _TAG_MOST]
        rest = _TAG_REST.match(window)
        tag = rest[0] if rest else window
        if not rest or re.search(r"//|\\|&|url\(|=\s*[\"']?\s*(?!data:image/(?!svg))[a-z][a-z0-9+.-]*:", tag, re.I):
            found[m[0] + tag] += 1
    for m in _HTML_ACTIVE.finditer(text):
        if _TAG_START.search(text, max(0, m.start() - _TAG_MOST), m.start() + 1):
            found[m[0]] += 1
    return found


def problem(before: str, after: str, trusted: Callable[[], Iterable[str]] = tuple) -> Optional[tuple[str, str]]:
    """Why the note may not change from `before` to `after`: (kind, message), or None.
    `trusted` gives the notes whose scripts may be copied; it is called only for a new script."""
    old, new = scripts(before), scripts(after)
    added = new - old
    if old - new:
        kind = next(iter(old - new))[0]
        return kind, ("this edit would change, remove or switch on or off a script that is already in the note. Scripts stay exactly as "
                      "they are: edit the text around it with append or replace, and leave the script out of the edit")
    if added:
        known = set()
        for text in trusted():
            known.update(p[:3] for p in scripts(text) if p[0] != "templater")     # placeholders are filled in, not copied
        for piece in added:
            if piece[:3] not in known:
                return piece[0], (f"the text adds {piece[0]}, which runs or loads something on devices. A ```dataview query "
                                  "that selects or compares is fine, but not one that joins texts, or with JavaScript, images "
                                  "or HTML. A script copied exactly from a template is fine too")
    if remote_embeds(after) - remote_embeds(before):
        return "remote_embed", ("the text loads something from the web, or runs, when the note is opened. "
                                "Write it as a normal link instead")
    return None
