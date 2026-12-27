"""The third security review: images and code that the checks read in another way than a browser or Obsidian does,
private folders with a new name, and properties that only some programs can read."""

import json
import shutil
import time
import unittest

from helpers import CANARY, Base, write

from guarded_vault_mcp import access
from guarded_vault_mcp import active_content as ac
from guarded_vault_mcp import frontmatter as fm
from guarded_vault_mcp.policy import PolicyFile

U = "https://e.example/x"
REMOTE = {
    "brackets that do not count": [
        f"![a `[` b]({U})", f"![a `]` [b]({U})", f"![a $]$ b]({U})", f"![a <b title=']'> b]({U})", f"![a ![b](]]x.png) c]({U})",
        f"![a [b](a](x.png)c) d]({U})", f"![[a] b]({U})"],
    "references": [
        f"![[a] b][r]\n\n[r]: {U}", f"![[a]][r]\n\n[r]: {U}", f"![r](\n\n[r]: {U}", f"![r](]\n\n[r]: {U}", f"![a][r][r]:\n\n\n[r]: {U}"],
    "quoted lines": [
        f"> ![a](\n> {U})", f"> ![a][r]\n>\n> [r]:\n> {U}", f"> <img\n> src='{U}'>", f"> <img alt='a\n> b' src='{U}'>"],
    "tags": [
        f"<img srcset='a.png 1x, {U} 2x'>", f"<img srcset='{U} 2x'>", "<img src='ht\ttps://e.example/x'>", "<iframe src='ht\ntps://e.example/x'></iframe>",
        "<img src='/\t/e.example/x'>", f"<img alt=a' src={U}>", f"<svg><filter><feImage href='{U}'/></filter></svg>", f"<svg><image xlink:href='{U}'/></svg>",
        f"<svg><rect fill='url({U}#a)'/></svg>", f"<table background='{U}'>", f"<b title='{'a' * 1200}' style='background:url({U})'>x</b>",
        r"<rect fill='\75 rl(//e.example/x)'/>", "<a href='java\nscript:run()'>x</a>"],
    "unseen signs": [f"![a](\ufeff{U})", "![a](\u200b//e.example/x)"],
    "formulas": [r"$\style{background-image:url(//e.example/x)}{x}$", "$$\n\\style{a:b}{x}\n$$", r"$\bbox[background:url(//e.example/x)]{x}$",
                 r"$\mmlToken{mi}[style='a']{x}$", r"$\require{html}$"],
    "properties": [f"---\na: &a {U}\ncover: *a\n---\n", f"---\n? cover\n: {U}\n---\n", f"---\ncover: x\n1: b\nbanner:\n  - {U}\n---\n",
                   f"---\nx:\n  cover: &c\n    - {U}\n  y: *c\n---\n"],
}
CODE = {
    "inline_js": ["`\ufeff$= 1`", "`\u2003\ufeff $= 1`", "```\n\ufeff$= 1\n```", "<code title='>'>$= 1</code>", "<code title='</code>'>$= 1</code>",
                  "<code><b title='</code>'>$</b>= 1</code>", "<code><b hidden>x</b>$= 1</code>", "<code>$<!-- a -->= 1</code>", "<code>$`= 1`</code>",
                  "<code>a\n\n$**=** 1", "> <code\n> title='>'>$= 1</code>"],
    "query_embed": ["`\ufeff= a + b`", "<code title='>'>= a + b</code>", "> <code\n> title='a'>= a + b</code>", "<code>\u2003= a + b</code>", "<code>\\= a + b</code>",
                    "-     = a + b", "- ```\n  = a + b\n  ```", "```\n= ```\na + b\n```", "```\n\n= a\n\n+ b\n```", "    = a\n\n    + b", "    = a\n\n\t + b", "<code>a\n\n= a + b",
                    "<code class=x>`= a `+ b`"],
}
FINE = [
    "<details><summary>More</summary>\n\ntext\n\n</details>", '<img src="Images/a.png" width="300">', '<a href="https://example.com/x?a=1&b=2" target="_blank">x</a>',
    "<https://example.com/a>", '<table><tr><td align="right" style="width:50%">1</td></tr></table>', "<!-- a comment: https://example.com -->",
    '<mark style="background: var(--x); color: rgb(1,2,3)">hi</mark>', '<blockquote cite="https://example.com">x</blockquote>', '<span data-time="due:today">x</span>',
    '```xml\n<project xmlns="http://example.com/POM/4.0.0">\n</project>\n```', "```java\nMap<String, List<Integer>> m = f(\"a: b\");\n```",
    "![[a.png|300]] then https://example.com", "![[Note]] and [a](https://example.com)", "![a](a_(1).png) and [b](https://example.com)",
    "![a](my photo.png) and [b](https://example.com)", '![x](a.png "t") [b](https://example.com)\n\n[r]: https://example.com', "![Bob's `x`](a.png)",
    "> [!note] T\n> text with `code` and [l](https://example.com)\n> ![[a.png]]", "[^1]: https://example.com\n\ntext[^1] ![[a.png]]", "![a][b]\n\n[b]: a.png",
    "$E = mc^2$ and $$\\frac{a}{b}$$", "$\\bbox[5px, yellow]{x}$", "cost $5 in C:\\style\\x", "`a $= b`", "<code>a=1; echo b</code>", "<code>price = $5</code>",
    "<code class='a'>x = 1</code> and a + b", "a <b and c = \"d\"> e", "---\ncover: '[[a.png]]'\nsource: https://example.com\n---\n"]


class Loads(unittest.TestCase):
    def test_it_is_refused_and_an_old_one_may_stay(self):
        for name, texts in REMOTE.items():
            for text in texts:
                with self.subTest(name, text=text[:80]):
                    self.assertEqual((ac.problem("", text) or [None])[0], "remote_embed")
                    self.assertIsNone(ac.problem(text, text + "\n\nmore\n"))
                    if not text.startswith("---"):
                        self.assertEqual((ac.problem("# A\n", f"# A\n\n{text}\n") or [None])[0], "remote_embed")
                        self.assertIsNone(ac.problem(f"# A\n\n{text}\n", f"# B\n\n{text}\n"))

    def test_code(self):
        for kind, texts in CODE.items():
            for text in texts:
                with self.subTest(text):
                    self.assertIn(kind, {p[0] for p in ac.scripts(text)})
                    self.assertIsNotNone(ac.problem("", text))
                    self.assertIsNone(ac.problem(f"# A\n\n{text}", f"# B\n\n{text}"))

    def test_ordinary_text_passes(self):
        for text in FINE:
            with self.subTest(text):
                self.assertIsNone(ac.problem("", text))

    def test_large_input_is_quick(self):
        for unit in ("![a [", "![[a]][r]", "![r](\n", "](", "]:", "[r]:\n\n", "<b a='x' ", "<b a ", "<b\n> a=", "<pre a=\"", "<code> $", "<code>\n\n= a", "$[a]", "$%%a",
                     "$\\style", "\\bbox [a", "\u200b", "<code><b>=</b>", "&#0", "```\n=", "```\n= a\n", "    = a\n\n"):
            for start in ("", "<code>x</code> ![z] $ = \n[r]: https://e.example\n"):
                with self.subTest(unit, start=start):
                    begin = time.process_time()
                    ac.problem("", start + unit * (100_000 // len(unit)))
                    self.assertLess(time.process_time() - begin, 3)
        aliases = "".join(f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]\n" for i in range(1, 1000))
        begin = time.process_time()
        ac.problem("", f"---\na0: &a0 [x]\n{aliases}---\n")
        self.assertLess(time.process_time() - begin, 3)


class ThroughTheTools(Base):
    def test_capture_and_daily_log(self):
        for text, kind in ((f"![a `[` b]({U})", "remote_embed"), ("`\ufeff$= 1`", "inline_js"), ("<code title='>'>$= 1</code>", "inline_js")):
            before = self.text("Inbox/Capture.md")
            self.refused(f"active_content:{kind}", self.m.capture, text)
            self.refused(f"active_content:{kind}", self.m.daily_log, text)
            self.assertEqual(self.text("Inbox/Capture.md"), before)

    def test_a_password_with_windows_line_ends(self):
        for end in ("\n", "\r\n", "\r"):
            with self.subTest(repr(end)):
                write(self.root, "Areas/W.md", end.join(["# x", "Password:", "tiger", ""]))
                self.assertNotIn("tiger", self.refused("secret", self.m.read_note, "Areas/W.md"))
        write(self.root, "Areas/W.md", "# x\r\nplain\r\n")
        self.assertEqual(self.m.read_note("Areas/W.md")["content"], "# x\r\nplain\r\n")         # served as it is

    def test_properties_that_only_some_programs_read(self):
        self.save(properties={})                        # the real default: publish is locked
        for i, block in enumerate(('"publ\\u0069sh": true\n1: a', "publish:\n\n  true\n1: a", "a: &a true\npublish: *a", "publish: true\n1: a",
                                   "publish: false\npublish: true", "a: [")):
            with self.subTest(block):
                with self.assertRaises(Exception) as e:
                    self.m.create_note(f"Agent/P{i}.md", f"---\n{block}\n---\nx\n")
                self.assertIn(e.exception.reason, ("bad_args", "locked_property"))
                self.assertFalse((self.root / f"Agent/P{i}.md").exists())
        self.m.create_note("Agent/Line.md", "---\nonly a line of text\n---\nx\n")
        write(self.root, "Agent/Old.md", "---\n1: a\nb: x\n---\n## A\n\nx\n")                   # an old one is no obstacle
        self.m.patch_note("Agent/Old.md", self.sha("Agent/Old.md"), {"append": {"A": "- b"}})
        self.refused("locked_property", self.m.patch_note, "Agent/Old.md", self.sha("Agent/Old.md"), {"frontmatter": {"publish": True}})

    def test_private_marks_in_such_properties(self):
        for block in ('"no\\u005fai": true\n1: a', "a: &a none\nai_access: *a\n1: b", "classification:\n\n  restricted\nx: [", "classification:\n# note\n  restricted\nx: ["):
            with self.subTest(block):
                write(self.root, "Areas/M.md", f"---\n{block}\n---\n{CANARY}\n")
                self.assertNotIn(CANARY, self.refused("no_access", self.m.read_note, "Areas/M.md"))

    def test_nodes(self):
        self.assertEqual(dict(fm.nodes("---\na: &a [x, y]\nb: *a\n1: c\n---\n")), {"a": "x y", "b": "x y", "1": "c"})
        self.assertEqual(fm.nodes("no properties"), ())
        self.assertTrue(fm.nodes("---\na: &a [*a]\n---\n"))


class RenamedFolders(Base):
    def rename(self):
        (self.root / "Clients").rename(self.root / "Customers")

    def closed(self):
        self.assertNotIn(CANARY, self.refused("no_access", self.m.read_note, "Customers/Acme.md"))

    def test_a_note_with_the_same_name_does_not_stand_for_the_folder(self):
        write(self.root, "Clients.md", "index\n")
        self.rename()
        self.closed()
        self.start()
        self.closed()

    def test_an_open_folder_inside_does_not_stand_for_it(self):
        write(self.root, "Clients/Agent/Inbox.md", "# I\n\n## In\n")
        self.save(access__folders={"none": ["Clients/"], "write": ["Agent/", "Clients/Agent/"]}, capture={"note": "Clients/Agent/Inbox.md", "section": "In"})
        self.start()
        self.rename()
        self.closed()
        write(self.root, "Clients/Agent/Inbox.md", "# I\n\n## In\n")        # as a new note would do
        self.closed()
        self.start()
        self.closed()

    def test_no_false_alarm(self):
        """A folder that holds only open notes, and a line that means a note."""
        shutil.rmtree(self.root / "Clients")
        write(self.root, "Clients/Agent/N.md", "x")
        write(self.root, "Diary.md", CANARY)
        shutil.rmtree(self.state)
        self.save(access__folders={"none": ["Clients/", "Diary"], "write": ["Agent/", "Clients/Agent/"]})
        self.start()
        self.assertEqual(self.m.view.missing, ())
        write(self.root, "New/x.md", "x")
        self.m.read_note("New/x.md")
        self.refused("no_access", self.m.read_note, "Diary.md")
        write(self.root, "Clients/Acme.md", CANARY)                         # now it holds a private note, and the next start sees it
        self.start()
        self.rename()
        write(self.root, "Clients/Agent/N.md", "x")
        self.closed()

    def test_the_list_of_the_first_version(self):
        path = self.state / access.SEEN_FILE
        path.write_text(json.dumps({"seen": json.loads(path.read_text(encoding="utf-8"))["seen"]}), encoding="utf-8")
        write(self.root, "Clients.md", "index\n")
        self.start()
        self.assertEqual(self.m.view.missing, ())
        self.rename()
        self.closed()
        access.save_seen(PolicyFile(self.tmp / "policy.yaml")())            # check --confirm-folders: the owner says that it is right
        self.assertIn(CANARY, self.m.read_note("Customers/Acme.md")["content"])
