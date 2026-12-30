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

Three rules stand behind the patterns for one trick each, so that the next trick meets them too:

  * a tag is read as a browser reads it, and each value in it must be text or a place in the vault;
  * an image whose brackets could be read in two ways counts as remote if a web address follows in its paragraph;
  * everything is looked at twice, with and without the ">" signs at the start of quoted lines.
"""

from __future__ import annotations

import html
import re
import textwrap
from collections import Counter
from itertools import islice
from typing import Callable, Iterable, Iterator, Optional

from . import frontmatter as fm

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
_ALIAS = re.compile(r"(?:^|[\s\[{,:?-])[&*][^\s&*=]", re.M)
_BASE_KEYS = frozenset(("formulas", "summaries", "image"))
_BASE_EMBED = re.compile(r"<[a-z/!\"']|!\[|\]\(|//|\b(?:image|html)\s*\(|\b(?:formulas|summaries|image)\b[\"']?\s*:", re.I)
_DIAGRAM_LOADS = re.compile(r"\bimg\b[\"']?\s*:|&\S+\s+[\"']?img\b|themeCSS|\burl\s*\(|@import", re.I)
_CARD_LOADS = re.compile(r"^(?![ \t>]*[\"']?url[\"']?\s*:)[^\n]*(?:[/\\]{2}|(?:https?|file):[^\s\"'])|dataviewjs", re.I | re.M)
# Before its prefix, Dataview drops what JavaScript calls white space. That is \s and the unseen U+FEFF.
_INLINE_QUERY = re.compile(r"(?<!`)(?P<ticks>`+)(?!`)[\s\ufeff>]*=(?!=)|"
                           r"(?P<block>^(?:[ \t>]|[-*+][ \t]|\d+[.)][ \t])*(?:```|~~~)[^\n]*\n(?:[ \t>]*+\n)*+)?^(?:[^\S\n]|[\ufeff>]|[-*+][ \t]|\d+[.)][ \t])*=(?!=)", re.M)
_FENCE_LINE = re.compile(r"\n[ \t>]*(?:```|~~~)")
_INDENT_END = re.compile(r"\n[ \t>]*\n[ >]{0,3}(?![ \t>\n])")       # indented code goes on after an empty line
_TASKS_CODE = re.compile(r"by[\s\\>]+function|\{\{", re.I)     # {{...}} can expand to "by function"
_INLINE_JS = re.compile(r"(?<!`)(?P<ticks>`+)(?!`)[\s\ufeff>]*\$="
                        r"|(?:^[ \t>]*(?:```|~~~)[^\n]*\n)?^(?:[^\S\n]|[\ufeff>]|[-*+][ \t]|\d+[.)][ \t])*\$=", re.M)
_BLANK_LINE = re.compile(r"\n[ \t>]*\n")
_KEY_NAMES = r"(?:excalidraw-onload-script|TQ_extra_instructions)\b[^\n]*(?:\n[ \t:]+[^\n]*)*"
_KEYS = re.compile(r"^[ \t]*[\"']?" + _KEY_NAMES, re.I | re.M)
_ANY_KEYS = re.compile(_KEY_NAMES, re.I)
_HEAD = re.compile(r"\ufeff?---[ \t]*\n.*?(?:^---[ \t]*$|\Z)", re.M | re.S)
_ESCAPED = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|\n[ \t]*|([0abtnvfre \"/\\N_LP\t]))")
_SHORT = dict(zip('0abtnvfre "/\\N_LP\t', '\0\a\b\t\n\v\f\r\x1b "/\\\x85\xa0\u2028\u2029\t'))      # all that YAML knows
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
_CODE_END = re.compile(r"</code\b[^<>]*>?", re.I)
_NEW_BLOCK = re.compile(r"\n[ \t>]*(?:\n|(?:```|~~~)[^\n]*\n)")
_ANY_TAG = re.compile(r"<[a-z/!?]", re.I)
_NORMAL_TAG = re.compile(r"<[a-z/!?](?:\n[ \t>]*+|[^<>\"'\n]|\"[^\"<>]*+\"|'[^'<>]*+')*+>", re.I)
# "$" and "=" that come together when something unseen between them goes. It counts anywhere after a code tag.
_SPLIT_JS = re.compile(r"(?:\$|&#0*36(?!\d);?|&#x0*24(?![\da-f]);?|&dollar;)(?:[*_~\\`\[\]!]|%%[^%\n]*+%%)*+"
                       r"(?:=|&#0*61(?!\d);?|&#x0*3d(?![\da-f]);?|&equals;|<[a-z/!?]|(?<=\])[(])", re.I)
_TAG_MOST = 1000            # characters; a longer tag is treated as remote
_UNSEEN = re.compile(r"\A[\s\ufeff]*")
_BRACKET = re.compile(r"\\.|!\[\[|!\[|\[|\]|\n[ \t>]*\n", re.S)
_ADDRESS = re.compile(r"\(\s*<?\s*([^\s>)]{0,200})")
_REF_DEF = re.compile(r"\]:(?=\s*<?\s*([^\s>]{1,200}))")       # only looks ahead, or an empty one would hide the next one
# An address between brackets that every program reads the same way, and one that at least holds no bracket that could count.
_CLEAN_ADDRESS = re.compile(r"\(\s*(?:<[^<>\n\\]*+>|[^\s<>()\[\]\\`]++)?(?:\s++(?:\"[^\"\\]*+\"|'[^'\\]*+'))?\s*+\)")
_WHOLE_ADDRESS = re.compile(r"\((?:[^()\[\]\\`<]|<[^<>\[\]\n]*+>|\([^()\[\]\\`<]*+\))*+\)")
_QUOTED_LINE = re.compile(r"^[ \t]*>[ \t>]*", re.M)
_EMBED = re.compile(r"!\[\[(?:(?!%%)[^\[\]`<$\n])*\]\]")       # of a file in the vault, with nothing odd in its name
# Code, a formula, a comment or a tag can hold a bracket that does not count.
_ODD = re.compile(r"[`$\\]|%%|<[a-z/!?]", re.I)
# A tag from "<" to ">", as the HTML standard reads it. White space is only this in HTML, so not \s.
_W = r" \t\n\r\f"
_ATTRIBUTE = (rf"(?P<name>=[^{_W}/>=]*+|[^{_W}/>=]++)"
              rf"(?:[{_W}]*+=[{_W}]*+(?:\"(?P<double>[^\"]*+)\"|'(?P<single>[^']*+)'|(?=>)|(?P<bare>[^{_W}>\"'][^{_W}>]*+))|(?![{_W}]*+=))")
_ATTRIBUTES = re.compile(_ATTRIBUTE)
_OPEN_TAG = re.compile(rf"<(?P<tag>[a-z][^{_W}/>]*+)(?P<rest>(?:[{_W}/]++|{re.sub('[?]P<[a-z]+>', '?:', _ATTRIBUTE)})*+)>", re.I)
_TAG_OVER_LINES = frozenset({"pre", "textarea"})        # an empty line does not end these
# Values that are only text, or a drawing. In every other attribute, a web address or a CSS call counts as something that loads.
_TEXT_VALUES = frozenset("title alt class id name value label summary placeholder datetime lang d points transform viewbox".split())
_SCRIPT_ADDRESS = re.compile(r"(?:javascript|vbscript|data):")
# Commands of MathJax that take CSS or attributes, or load more commands.
_FORMULA = re.compile(r"\\(?:(?:style|mmlToken|require|includegraphics|html[A-Z][a-z]+)(?![A-Za-z])"
                      r"|bbox(?![A-Za-z])(?!\s*(?:\{|\[[\w\s,.:#-]*\])))[^$]{0,500}")
_PICTURE_NAME = re.compile(r"(?<![\w-])(?:cover|banner|image|img|thumbnail|poster|photo|picture)", re.I)


def _char(code: str) -> str:
    n = int(code, 16)
    return chr(n) if n <= 0x10FFFF else "?"


def _decoded(text: str) -> str:
    """Text in quotes as YAML reads it: escapes, and a line that goes on after a backslash."""
    return _ESCAPED.sub(lambda m: _char(m[1] or m[2] or m[3]) if m[1] or m[2] or m[3] else _SHORT[m[4]] if m[4] else "", text)


def _readings(piece: str) -> set[str]:
    """A code block with YAML in it, in the ways that a program can read it: as it is, without the signs of a quote, with its
    escapes read once or twice (a text in a formula has its own), and as an address, where tabs and new lines do not count."""
    bare = _QUOTED_LINE.sub("", piece)
    once = _decoded(bare)
    joined = _ESCAPED.sub(lambda m: "" if _decoded(m[0]) in "\t\n\r" else m[0], bare)
    return {piece, bare, once, _decoded(once), html.unescape(once), _decoded(joined).replace("\t", "")}


def _yaml_values(piece: str) -> Iterable[tuple[str, str]]:
    """The names and values in a code block, with aliases filled in. If it cannot be read, but seems to hold aliases, another
    program could still fill them in."""
    lines = _QUOTED_LINE.sub("", piece).split("\n")[1:]
    block = textwrap.dedent("\n".join(lines[:-1] if lines and _CLOSER.match(lines[-1]) else lines))
    found = fm.block_nodes(block)
    if found is None and _ALIAS.search(block):
        raise fm.TooMuchText
    return found or ()


def _base_embeds(piece: str) -> bool:
    return any(map(_BASE_EMBED.search, _readings(piece))) or any(
        name.strip().lower() in _BASE_KEYS or _BASE_EMBED.search(value) for name, value in _yaml_values(piece))


def _card_loads(piece: str) -> bool:
    """Only the address of the card itself, `url`, is a link. An alias can bring it to another name."""
    return any(map(_CARD_LOADS.search, _readings(piece))) or any(
        name.strip().lower() != "url" and _web_value(value) for name, value in _yaml_values(piece))


def _diagram_loads(piece: str) -> bool:
    return any(_DIAGRAM_LOADS.search(x) for text in _readings(piece) for x in (text, html.unescape(text), _css_plain(text)))


def _css_plain(text: str) -> str:
    return _CSS_ESCAPE.sub(lambda m: _char(m[1]) if m[1] else m[2] or "", text)


def _remote(address: str) -> bool:
    a = re.sub(r"[\t\n\r]", "", html.unescape(address)).lower()                          # a browser drops these too, and what is
    a = re.sub(r"\A[\x00-\x20\s\ufeff\u200b-\u200f\u2028-\u202e\u2060-\u206f]+", "", a)      # not seen in front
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
                if _diagram_loads(piece):
                    yield "remote_diagram", *span
            elif kind in ("cardlink", "embed", "leaflet", "chartsview"):
                if _card_loads(piece):
                    yield "remote_card", *span
            elif _query_embeds(text[min(at[i + 1], span[1]):span[1]]) if kind == "dataview" else _base_embeds(piece):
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
    pos = block_end = 0
    while m := _INLINE_QUERY.search(text, pos):
        closing = re.compile(rf"(?<!`){m['ticks']}(?!`)") if m["ticks"] else _FENCE_LINE if m["block"] else _INDENT_END
        stop = closing.search(text, m.end())
        end = stop.start() if stop else len(text)
        if m["ticks"] and len(m["ticks"]) < 3 and (blank := _BLANK_LINE.search(text, m.end(), end)):
            end = blank.start()
        if _query_embeds(text[m.end():end]):
            yield "query_embed", m.start(), end
        elif m["ticks"] and len(m["ticks"]) > 2 and m.start() >= block_end and _MARKERS.match(
                text[max(text.rfind("\n", 0, m.start()) + 1, m.start() - _TAG_MOST):m.start()]):
            fence = _FENCE_LINE.search(text, m.end())       # it can also be a code block, and that ends at a line. Once for each block
            block_end = fence.start() if fence else len(text)
            if _query_embeds(text[m.end():block_end]):
                yield "query_embed", m.start(), block_end
        pos = m.end() if m["ticks"] else max(end, m.end())     # a later line of the same block was in this piece


def _html_code(text: str) -> Iterator[Span]:
    for kind, start, end in _spans(text, _HTML_CODE, r"</code[ \t\n\f]*>", "inline_js"):
        piece = text[start:end]
        bare = _QUOTED_LINE.sub("", piece)
        for found in sorted({k for p in {piece, bare} for k in _code_kinds(p)}):
            yield found, start, end
    first = _HTML_CODE.search(text)
    if first:
        yield from _odd_html_code(text, first.start())


def _code_kinds(piece: str) -> Iterator[str]:
    """What a program can make of one code tag with its content."""
    tag = html.unescape(piece.split(">", 1)[0])
    shown = html.unescape(re.sub(r"<[^<>]*>", "", piece))
    whole = _OPEN_TAG.match(piece)
    inner = html.unescape(re.sub(r"</code[ \t\n\f]*>\Z", "", piece[whole.end() if whole else 1:], flags=re.I))
    for content in (shown, inner):
        for text in {content, re.sub(r"[\\*_~`]", "", content)}:       # Markdown takes these away
            if "<" in text:                 # part of it may be unseen, so the prefix can stand anywhere
                query = re.sub(r"<[^<>]*>", "", text).partition("=")[2]
            else:
                query = _UNSEEN.sub("", text, count=1)
                query = query[1:] if query.startswith("=") else ""
            if query and _query_embeds(query):
                yield "query_embed"
    if (re.search(r"dataview|tasks|language-(?:base|mermaid)", tag, re.I) or re.sub(r"[\s\\*_~=]", "", shown).startswith("$")
            or "<" in shown and "$" in shown or "=" in inner.partition("$")[2]):
        yield "inline_js"


def _odd_html_code(text: str, first: int) -> Iterator[Span]:
    """Code tags that programs may close at another place than `_spans` does. An open one goes on in the paragraphs after it."""
    for m in _SPLIT_JS.finditer(text, first):
        yield "inline_js", text.rfind("\n", 0, m.start()) + 1, m.end()
    last_equals, done = text.rfind("="), first
    for m in _HTML_CODE.finditer(text, first):
        if m.start() < done:
            continue
        closing = _CODE_END.search(text, m.end())
        done = closing.end() if closing else len(text)
        odd = next((t for t in _ANY_TAG.finditer(text, m.start(), done) if not _NORMAL_TAG.match(text, t.start())), None)
        odd = odd or _HTML_CODE.search(text, m.end(), done)             # one in another
        if odd and m.start() < last_equals:
            blank = _BLANK_LINE.search(text, odd.start())
            yield "inline_js", m.start(), blank.start() if blank else len(text)
        for blank in _NEW_BLOCK.finditer(text, m.end(), done):
            if re.match(r"(?:[\s\ufeff>\\*_~`]|<[^<>]*>)*(?:=|&)", text[blank.end():blank.end() + _TAG_MOST]):
                query = re.sub(r"<[^<>]*>", "", html.unescape(text[blank.end():done])).partition("=")[2]
                if _query_embeds(query):
                    yield "query_embed", blank.end(), done
                break                       # this was all the rest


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
            unclear = not opened
            image, start = opened.pop() if opened else (loose is not None, loose)
            address = _ADDRESS.match(text, m.end())
            if image and address and _remote(address[1]):
                yield text[start:address.end()]
                loose = address.end() if unclear else loose         # each part once, or a long line would take all memory
            elif image and not _CLEAN_ADDRESS.match(text, m.end()):
                loose = loose if address else start
                if defs and (not _EMBED.match(text, start) or text.startswith("[", m.end())):       # ![[a]][r] is an image elsewhere
                    yield text[start:m.end()] + defs
                    loose = m.end() if unclear else loose


def _unclear_images(text: str) -> Iterator[str]:
    """An image whose closing bracket this module cannot be sure of, with a web address after it in the same paragraph."""
    defs = "".join(sorted({m[1] for m in _REF_DEF.finditer(text) if _remote(m[1])}))
    start = 0
    for end in [*(m.start() for m in _BLANK_LINE.finditer(text)), len(text)]:
        opened: list[tuple[bool, int]] = []
        unclear: list[int] = []
        last = 0                                # the end of the last link or image with a web address
        for m in _BRACKET.finditer(text, start, end):
            if m[0] in ("![", "[", "![["):
                if m[0] == "![[" and not _EMBED.match(text, m.start()):
                    unclear.append(m.start())
                opened.append((m[0] == "![", m.start()))
                if m[0] == "![[":
                    opened.append((False, m.start() + 2))
            elif m[0] == "]":
                image, at = opened.pop() if opened else (False, 0)
                if image and _ODD.search(text, at, m.start()):
                    unclear.append(at)
                address = _ADDRESS.match(text, m.end())
                if address and not _WHOLE_ADDRESS.match(text, m.end(), end):
                    unclear += [at for inner, at in opened if inner]
                if address and _remote(address[1]):
                    last = address.end()
        unclear += [at for image, at in opened if image]
        for at in sorted(unclear):
            if at < last or defs:
                yield f"{text[at:max(at + 3, last)]} {defs}" if at < last else f"{text[at:end]} {defs}"
                break                           # one is enough to refuse, and the text from here on is in it
        start = end


def _value_loads(tag: str, name: str, value: str) -> bool:
    """An attribute with something else than text or a place in the vault."""
    if name.startswith("on") and len(name) > 4:
        return True
    if name in _TEXT_VALUES or name.startswith(("aria-", "xmlns")) or ":" in name and not name.startswith(("xlink:", "xml:")):
        return False
    value = html.unescape(value)
    if name.startswith("data-"):
        return "//" in re.sub(r"[\t\n\r]", "", value)
    if name.removeprefix("xlink:") in ("href", "cite") and tag in ("a", "area", "blockquote", "q"):      # opens only with a click
        return bool(_SCRIPT_ADDRESS.match(re.sub(r"[\x00-\x20]", "", value).lower()))
    plain = _css_plain(value)
    if any(m[1].lower() not in _CSS_SAFE for m in _CSS_CALL.finditer(plain)):
        return True
    if name == "style":
        return False
    joined = re.sub(r"[\t\n\r]", "", value)
    return "//" in joined or any(map(_remote, (value, *re.split(r"[\s,;]+", value), *re.split(r"[\s,;]+", joined))))


def _tag_values(text: str) -> Iterator[str]:
    """Tags with a value that can load something, and tags that cannot be read to their end."""
    blanks, n, closes, known = [m.start() for m in _BLANK_LINE.finditer(text)], 0, False, -1
    for m in _TAG_START.finditer(text):
        at = m.start()
        whole = _OPEN_TAG.match(text, at, at + _TAG_MOST)
        if whole:
            tag, rest = whole["tag"].lower(), whole["rest"]
            if "=" in rest and (_BLANK_LINE.search(rest) or re.search(r"[:(&\\/]|\bon", rest, re.I) and any(
                    _value_loads(tag, a["name"].lower(), a["double"] or a["single"] or a["bare"] or "") for a in _ATTRIBUTES.finditer(rest))):
                yield whole[0]
            continue
        while n < len(blanks) and blanks[n] <= at:
            n += 1
        end = blanks[n] if n < len(blanks) else len(text)
        if re.split(r"[\s/>]", text[at + 1:at + 12], maxsplit=1)[0].lower() in _TAG_OVER_LINES:
            end, known = len(text), -1
        if end - at < _TAG_MOST and end < len(text) or at + _TAG_MOST >= len(text):
            continue                            # it is never closed, so it is no tag
        if known != end:                        # once for each paragraph
            known, close = end, text.rfind(">", at, end)
            closes = close > 0 and "=" in text[at:close]
        if closes:
            yield text[at:end]


def _css_loads(tag: str) -> bool:
    """The style of a tag, after HTML codes and CSS escapes, calls something that can load."""
    plain = _css_plain(html.unescape(tag))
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
        window = _BLANK_LINE.split(text[m.end():m.end() + _TAG_MOST], maxsplit=1)[0]         # or a later edit would count as a change of it
        rest = _TAG_REST.match(window) if ">" in window else None
        tag = rest[0] if rest else window
        if ("(" in tag or "\\" in tag or "&" in tag) and _css_loads(tag):
            yield m[0] + tag


def remote_embeds(text: str) -> Counter[str]:
    text = _plain(text)
    found = _loads(text)
    bare = _QUOTED_LINE.sub("", text)
    if bare != text:
        found |= _loads(bare)
    found.update(f"property {name}: {value}" for name, value in fm.nodes(text) if _PICTURE_NAME.search(name) and _web_value(value))
    head = _HEAD.match(text)
    if head:
        plain = _decoded(head[0])
        found.update(m[0] for m in _PICTURE_KEY.finditer(plain) if re.search(r"//|\b(?!data:image)[a-z][a-z0-9+.-]*:(?=\S)", m[1], re.I))
        if plain != head[0]:                # an address in a property that is written with escapes
            found.update({f"property {k}": n for k, n in _loads(plain).items()})
        if "excalidraw" in plain.lower():
            found.update(m[0] for m in _DRAWING_FILE.finditer(text))
    return found


def _web_value(value: str) -> bool:
    return "//" in value or any(map(_remote, (value, *value.split())))


def _loads(text: str) -> Counter[str]:
    found: Counter[str] = Counter([*_images(text), *_unclear_images(text), *_tags(text), *_tag_values(text)])
    if text.count("$") > 1:
        found.update(m[0] for m in _FORMULA.finditer(text))
    for m in _REMOTE_TAG.finditer(text):
        window = _BLANK_LINE.split(text[m.end():m.end() + _TAG_MOST], maxsplit=1)[0]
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
    try:
        return _problem(before, after, trusted)
    except fm.TooMuchText:
        return "unclear_yaml", ("the properties or a code block of the note cannot be checked: too long, or with & and * references. "
                                "Write each value in full, and leave the references out")


def _problem(before: str, after: str, trusted: Callable[[], Iterable[str]]) -> Optional[tuple[str, str]]:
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
