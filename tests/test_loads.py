"""Things that load from the web, or that join data into an address. Found by the second security review."""

import time
import unittest

from helpers import Base

from guarded_vault_mcp import active_content as ac
from guarded_vault_mcp.core import Refused

LOADS = {
    "remote_embed": [
        "<div style='background:&#117;rl(https://e.example/x)'>a</div>", r"<div style='background:u\72l(https://e.example/x)'>a</div>",
        r"<div style='background:u\000072 l(//e.example)'>a</div>", "<div style=\"background:image-set('https://e.example/x' 1x)\">a</div>",
        "<div style=\"background:-webkit-image-set('//e.example' 1x)\">a</div>", "<div style='background:ur/**/l(//e.example)'>a</div>",
        r"<div style='b:\75\72\6c\28 //e.example)'>a</div>", "<p style = 'x:cross-fade(a,b)'>", "<b style='x:src(//e.example)'>",
        "<b style='x:url&#40;//e.example&#41;'>", "![x](\x01https://e.example/x)",
        "![x](ht&Tab;tps://e.example/x)", "![x](ht&#10;tps://e.example/x)", "![x](&#1;https://e.example/x)", "![r]\n\n[r]: ht&Tab;tps://e.example/x",
        "<style>p{color:red}</style>", "<STYLE>@import '//e.example'</STYLE>", "<webview src='https://e.example'></webview>",
        "<meta http-equiv=refresh content='0;x'>", "<base href=x>",
        "---\nbanner: https://e.example/a.png\n---\nx", "---\ncover: '//e.example/a.png'\n---\nx", "---\nBanner_src:\n  - https://e.example/a\n---\nx",
        "---\n{a: 1, cover: https://e.example/a.png}\n---\nx", "---\ncover: \"\\x68ttps://e.example/a\"\n---\nx", "---\n\"c\\x6fver\": https://e.example/a\n---\nx",
        '---\nabout: "![x](\\x68ttps://e.example/a.png)"\n---\nx', '---\nabout: "![x](https:\\\n  //e.example/a.png)"\n---\nx',
        '---\nabout: "<im\\x67 src=//e.example>"\n---\nx',
        "---\nexcalidraw-plugin: parsed\n---\n## Embedded Files\nabc123: https://e.example/a.png\n"],
    "remote_diagram": ['```mermaid\nflowchart LR\n  A@{ img: "https://e.example/a.png", w: 60 }\n```', '```mermaid\n%%{init: {"themeCSS": "x"}}%%\ngraph TD\n```',
                       "> ```mermaid\n> A@{ shape: x, img : '//e.example' }\n> ```"],
    "remote_card": ["```cardlink\nurl: https://e.example/\nimage: https://e.example/a.png\n```", '```embed\n{"image": "https:\\/\\/e.example"}\n```',
                    "```leaflet\nid: x\nimage: https://e.example/a.png\n```", "```chartsview\ndata: |\n  dataviewjs:\n  return 1\n```"],
    "query_embed": [
        "`= this.a + this.b`", "`= substring(this.a, 0, 1)`", "`= join([[x]].a)`", "`` = this.a\n+ this.b ``", "a ``` = this.a + b ``` c", "```\n= a\n+ b\n```",
        "```js\n=a+b\n```", "    = a + b", "<code>= a + b</code>", "<code><i>=</i> a &#43; b</code>", "`=(string)([[x]])`", "`=sum(list(this.a, this.b))`",
        "`= reduce(x, y)`", '`= "abc`', "`= this.a + dur(this.b)`", "- [ ] `= a + b`", "> `= a\n> + b`",
        "```dataview\nTABLE a + b\n```", "```dataview\nLIST regexreplace(a, b, c)\n```", "```dataview\nLIST SUBSTRING(a, 1)\n```",
        "```dataview\nLIST embed(file.link)\n```", "```dataview\nLIST elink(a)\n```", '```dataview\nLIST\n// "\nWHERE a + b\n```',
        '```dataview\nLIST a // "\n+ b // "\n```', "~~~dataview\nLIST meta(a)\n~~~", '```dataview\nLIST "\n```',
        "```base\nformulas:\n  a: b\n```", '```base\n"formul\\x61s": {a: b}\n```', "```base\nviews:\n  - type: cards\n    image: note.x\n```"],
}
FINE = [
    '```dataview\nTABLE due, status FROM "Projects" WHERE due <= date(today) + dur(7 days) AND !completed SORT due ASC\n```',
    '```dataview\nTASK FROM #a OR (#b AND -"Archive") WHERE contains(file.name, "x") GROUP BY file.link\n```',
    '```dataview\nLIST rows.file.link WHERE due < date(today) - dur("1 week") OR (length(tags) > 2)\nFLATTEN tags AS tag\nLIMIT 5\n```',
    '```dataview\n// open tasks\nTABLE WITHOUT ID link(file.link, "Note") AS "My note", choice(done, "yes", "no") WHERE n + 1 > 2\n```',
    "`= this.status`", "`= [[Alpha]].due`", '`= dateformat(this.due, "d MMM")`', "Title\n=====\n\n2 + 3 (about)", "a = b + c", "`a = b + c`", "`== x + y`",
    "```base\nfilters:\n  and:\n    - status == \"open\"\nviews:\n  - type: table\n    order: [file.name, due]\n```",
    "```mermaid\nflowchart LR\n  A[Image: start] --> B{Is it ok?}\n```", "```cardlink\nurl: https://e.example/\ntitle: x\n```", "```chartsview\ntype: Pie\n```",
    "<span style='color:rgb(1,2,3)'>a</span>", "<b style='width:calc(1px + 2px);color:var(--x)'>a</b>",
    "<span style=\"color:red\">mail me @ home (soon)</span>", "---\ncover: Images/a.png\n---\nx",
    "---\nsource: https://e.example\nimage: \"[[a.png]]\"\n---\nx", "---\ntitle: 'My cover: a story'\n---\nx",
    "1 < 2 (or so) @ home", "a <b (c)", "cover: https://e.example is my text", "$5 = 3 + 2"]


class Loads(Base):
    def test_they_are_refused(self):
        for reason, texts in LOADS.items():
            for text in texts:
                with self.subTest(text):
                    found = ac.problem("", text)
                    self.assertEqual(found and found[0], reason)
                    if not text.startswith("---"):
                        found = ac.problem("# A\n", "# A\n\n" + text)
                        self.assertEqual(found and found[0], reason)
                    self.assertIsNone(ac.problem(text, text + "\n\nmore\n"))        # one that is in the note is no obstacle

    def test_ordinary_text_passes(self):
        for text in FINE:
            with self.subTest(text):
                self.assertIsNone(ac.problem("", text))

    def test_through_the_tools(self):
        for text in ("<div style='background:&#117;rl(https://e.example/x)'>", "`= this.a + [[Clients/Acme]].phone`", "![x](ht&Tab;tps://e.example/x)"):
            for call in (lambda: self.m.capture(text), lambda: self.m.daily_log(text), lambda: self.m.create_note("Agent/N.md", text)):
                with self.subTest(text), self.assertRaises(Refused) as e:
                    call()
                self.assertTrue(e.exception.reason.startswith("active_content:"))


class Speed(unittest.TestCase):
    def test_large_input_is_quick(self):
        for unit in ("<style", "<style>", "<b style=(", "<b style=\\", "<b style='a(' ", "<b &", "`= ", "`=\n", "`= a(", '`= "', "``= `", "```\n=", "    =a\n",
                     "```dataview\n+", '```dataview\n"', "```dataview\na(\n```\n", "```mermaid\nimg", "```embed\n//", "/*", "\\", "abcdef: a:", "cover: ", "+ ", "+ dur("):
            for start in ("", "---\nexcalidraw: 1\n"):
                with self.subTest(unit=unit, start=start):
                    begin = time.process_time()
                    ac.problem("", start + unit * (100_000 // len(unit)))
                    self.assertLess(time.process_time() - begin, 3)
