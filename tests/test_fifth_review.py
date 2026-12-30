"""The fifth security review: names that look the same, YAML that grows, other ways to write an address, and hidden notes in a search."""

import contextlib
import io
import os
import time
import tracemalloc
import unittest

from helpers import CANARY, Base, write

from guarded_vault_mcp import access, core
from guarded_vault_mcp import active_content as ac
from guarded_vault_mcp import frontmatter as fm
from guarded_vault_mcp.cli import main

SLASH, WIDE_O, WIDE_A = "\uff0f", "\uff2f", "\uff21"           # they look like / O A
# A few lines that stand for a very long text
GROWS = "a: &a " + "x" * 2000 + "\nb: &b [" + ",".join(["*a"] * 33) + "]\n" + "".join(f"k{i}: *b\n" for i in range(3000))


class Names(Base):
    """A rule closes everything with nearly the same name. It opens only the folder that the owner means."""

    def setUp(self):
        super().setUp()
        self.save(access={"default": "read", "folders": {"none": ["Private/", "Clients/", "Projects/"], "read": ["Private/Open/"], "write": ["Agent/"]}},
                  approval={"no_question_in": ["Agent/"], "window": False}, actions={"create_note": "ask"})
        write(self.root, "Private/x.md", CANARY)
        write(self.root, "Private/Open/a.md", "open")
        self.start()

    def test_a_private_note_with_a_similar_name(self):
        self.assertEqual(self.m.read_note("Private/Open/a.md")["content"], "open")
        for rel in (f"Private/Open{SLASH}secret.md", f"Private/{WIDE_O}pen/s.md", f"Private/{WIDE_O}pen{SLASH}s.md"):
            with self.subTest(rel):
                write(self.root, rel, CANARY)
                self.assertNotIn(CANARY, self.refused("no_access", self.m.read_note, rel))
        self.assertEqual(self.m.search(CANARY)["notes"], [])

    def test_other_capitals_on_a_disk_that_keeps_both(self):
        if (self.root / "Private/OPEN").exists():
            self.skipTest("this disk ignores capitals")
        write(self.root, "Private/OPEN/s.md", CANARY)
        self.refused("no_access", self.m.read_note, "Private/OPEN/s.md")
        self.assertEqual(self.m.read_note("Private/Open/a.md")["content"], "open")

    def test_no_new_note_outside_the_folder(self):
        self.assertTrue(self.m.create_note("Agent/New.md", "x")["changed"])                 # no question here
        for rel in (f"Agent{SLASH}Root.md", f"{WIDE_A}gent/x.md"):
            with self.subTest(rel):
                self.refused("read_only", self.m.create_note, rel, "x")
                self.assertFalse((self.root / rel).exists())

    def test_the_question_is_left_out_only_in_the_folder_itself(self):
        self.save(access={"default": "write", "folders": {}})
        self.start()
        self.assertTrue(self.m.create_note("Agent/New.md", "x")["changed"])
        for rel in (f"Agent{SLASH}Root.md", "Other/x.md"):
            with self.subTest(rel):
                self.refused("needs_approval", self.m.create_note, rel, "x")
        self.refused("exists", self.m.create_note, f"{WIDE_A}gent/x.md", "x")

    def test_a_similar_name_is_still_closed(self):
        for rel in ("\uff30rivate/x.md", "PRIVATE/x.md", "private/x.md"):
            with self.subTest(rel):
                self.assertEqual(self.m.view.level(rel).name, "none")

    def test_other_capitals_in_the_settings(self):
        """The owner wrote agent/ and the folder is Agent/: that is the only one, so it is meant."""
        self.save(access={"default": "read", "folders": {"write": ["agent/"], "none": ["Clients/"]}})
        self.start()
        self.assertTrue(self.m.create_note("Agent/New.md", "x")["changed"])

    def test_two_folders_that_the_settings_could_mean(self):
        if (self.root / "AGENT").exists():
            self.skipTest("this disk ignores capitals")
        write(self.root, "AGENT/x.md", "x")
        self.assertFalse(access.same_place(self.root, "agent", "Agent"))
        self.assertTrue(access.same_place(self.root, "Agent", "Agent"))
        self.assertFalse(access.same_place(self.root, "Agent", "AGENT"))

    def test_accents_stored_in_two_ways(self):
        write(self.root, "Cafe\u0301/a.md", "x")
        self.assertTrue(access.same_place(self.root, "Caf\u00e9", "Cafe\u0301"))


class Growing(Base):
    def memory(self, fn, *args):
        fm._filled.cache_clear()
        fm._entries.cache_clear()
        tracemalloc.start()
        try:
            begin = time.process_time()
            with contextlib.suppress(core.Refused, fm.TooMuchText):
                fn(*args)
            self.assertLess(time.process_time() - begin, 10)
            return tracemalloc.get_traced_memory()[1] / 1e6
        finally:
            tracemalloc.stop()

    def test_memory(self):
        wide = "a: &a " + "x" * 2000 + "\nb: &b [" + ",".join(["*a"] * 33) + "]\nc: [" + ",".join(["*b"] * 19000) + "]\n"
        for name, block in (("one list", wide), ("many names", GROWS)):
            for text in (f"---\n{block}---\nx\n", f"x\n\n```base\n{block}```\n", f"x\n\n```cardlink\n{block}```\n"):
                with self.subTest(name, start=text[:12]):
                    self.assertLess(self.memory(self.m.create_note, "Agent/Big.md", text), 60)
                    (self.root / "Agent/Big.md").unlink(missing_ok=True)

    def test_the_agent_gets_a_reason(self):
        for text in (f"---\n{GROWS}---\nx\n", f"x\n\n```base\n{GROWS}```\n"):
            self.refused("active_content:unclear_yaml", self.m.create_note, "Agent/Big.md", text)

    def test_such_a_note_in_the_vault(self):
        """It could hold a private mark that nobody can check, so it is not served. The other notes are."""
        write(self.root, "Agent/Big.md", f"---\n{GROWS}---\nzebra\n")
        write(self.root, "Agent/Small.md", "zebra\n")
        self.refused("unclear_yaml", self.m.read_note, "Agent/Big.md")
        self.assertEqual([n["path"] for n in self.m.search("zebra")["notes"]], ["Agent/Small.md"])
        self.assertNotIn("Agent/Big.md", str(self.m.recent()))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["check", "--note", "Agent/Big.md", "--policy", str(self.tmp / "policy.yaml")])
        self.assertIn("cannot be checked", out.getvalue())

    def test_normal_aliases_still_count(self):
        self.assertEqual(dict(fm.nodes("---\na: &a none\nb: *a\n---\n"))["b"], "none")
        write(self.root, "Areas/Alias.md", "---\nx: &x none\nai_access: *x\n---\n" + CANARY)
        self.refused("no_access", self.m.read_note, "Areas/Alias.md")


class Addresses(unittest.TestCase):
    def kind(self, text):
        return (ac.problem("", text) or ("",))[0]

    def test_refused(self):
        for language, kind, bodies in (
                ("base", "query_embed", ('filters:\n  - "image\\t(1)"', 'filters:\n  - "image\\_(1)"', 'filters:\n  - "im\\\n  age(1)"', "x: &a formulas\n*a :\n  a: x",
                                         "? formulas\n: a: x", '"form\\x75las":\n  a: x', "x: &a image\nviews:\n  - *a : note.x")),
                ("cardlink", "remote_card", ('image: "https:/\\t/e.example/x"', "image: https:/e.example/x", "image: https:\\\\e.example/x", "image: https:e.example/x",
                                             "url: &u https://e.example\nimage: *u", '"im\\x61ge": https:/e.example/x')),
                ("mermaid", "remote_diagram", ("graph LR\nstyle A fill:u\\72l(//e)", "graph LR\nstyle A fill:url(//e)", 'graph LR\nA@{ "\\x69mg": "//e" }'))):
            for body in bodies:
                text = f"```{language}\n{body}\n```"
                for shown in (text, "\n".join("> " + line for line in text.split("\n")), "\n".join("  " + line for line in text.split("\n"))):
                    with self.subTest(shown):
                        self.assertEqual(self.kind(shown), kind)

    def test_what_cannot_be_checked(self):
        for body in ("a: [\n*b : x", "a: x\n" + "# y\n" * 20000 + "x: &a formulas\n*a :\n  b: c"):
            with self.subTest(body[:20]):
                self.assertEqual(self.kind(f"```base\n{body}\n```"), "unclear_yaml")

    def test_still_fine(self):
        for text in ('```base\nfilters:\n  and:\n    - file.hasTag("book")\n    - \'status != "done" && due < now()\'\nviews:\n  - type: table\n    name: Open\n    order:\n'
                     "      - file.name\n      - note.status\n    sort:\n      - property: due\n        direction: ASC\n```",
                     '```cardlink\nurl: https://e.example/a?b=1\ntitle: "Ratio 3:2, at 10:30: a note"\ndescription: See e.example for more\nhost: e.example\n```',
                     "```leaflet\nid: map\nimage: [[Map.png]]\nlat: 1.5\nlong: 2.5\n```",
                     "```mermaid\ngraph LR\nA[Start & go] --> B{Ok?}\nstyle A fill:#f9f,stroke:#333\n```",
                     "```mermaid\nclassDiagram\nclass Image {\n  +int size\n}\n```"):
            with self.subTest(text[:40]):
                self.assertIsNone(ac.problem("", text))


class HiddenNotes(Base):
    def test_they_change_nothing_in_a_search(self):
        write(self.root, "Areas/rare.md", "zebra\n")
        for i in range(14):
            write(self.root, f"Areas/p{i}.md", "plan budget\n" * (i + 1))
        self.start()
        queries = ("zebra plan budget", "zebra plan", "budget nothing", "plan secret")
        before = [self.m.search(q, limit=30) for q in queries]
        self.assertIn("Areas/rare.md", [n["path"] for n in before[0]["notes"]])
        for i in range(400):
            write(self.root, f"Areas/h{i}.md", f"---\nno_ai: true\n---\nplan secret {i}\n")
        self.assertEqual([self.m.search(q, limit=30) for q in queries], before)

    def test_a_rare_word_still_counts_more(self):
        for i in range(300):
            write(self.root, f"Areas/p{i}.md", f"plan {'budget' if i % 3 == 0 else 'x'}\n")
        write(self.root, "Areas/z.md", "zebra budget\n")
        self.start()
        self.assertEqual(self.m.search("zebra budget")["notes"][0]["path"], "Areas/z.md")


if __name__ == "__main__":
    unittest.main()
