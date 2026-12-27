"""Word search: what it finds, and that it gives away nothing about notes that the agent may not see."""

import json
import os
import random
import time
import unittest
from unittest import mock

from helpers import CANARY, SECRET, Base, write

from guarded_vault_mcp import core, search
from guarded_vault_mcp.search import LINE_LENGTH, common, fold, look, passages, words

WEB = "Clippings/Article.md"


class Finds(Base):
    def paths(self, query, **more):
        return [n["path"] for n in self.m.search(query, **more)["notes"]]

    def test_names_text_and_order(self):
        w = lambda rel, text: write(self.root, rel, text)  # noqa: E731
        w("Projects/Garden plan.md", "x\n")
        w("Projects/Budget.md", "# Budget\n\n## Garden\n\nA garden plan for the garden.\n")
        w("Areas/Shed.md", "The shed is in the garden.\n")
        w("Areas/Kitchen.md", "Kitchen\n")
        self.assertEqual(self.paths("garden plan"), ["Projects/Garden plan.md", "Projects/Budget.md", "Areas/Shed.md", "Projects/Alpha.md"])
        self.assertEqual(self.m.search("garden plan")["notes"][2]["missing"], ["plan"])
        self.assertEqual(self.paths("GARD"), ["Projects/Garden plan.md", "Projects/Budget.md", "Areas/Shed.md"])
        self.assertEqual(self.paths("arden"), [])
        self.assertEqual(self.paths('"garden plan"'), ["Projects/Garden plan.md", "Projects/Budget.md"])
        self.assertEqual(self.paths("garden", folder="Areas"), ["Areas/Shed.md"])
        self.assertEqual(self.paths("garden", folder="Areas/"), ["Areas/Shed.md"])
        found = self.m.search("garden", limit=1)
        self.assertEqual((len(found["notes"]), found["more"]), (1, 2))

    def test_a_note_with_all_words_comes_first(self):
        write(self.root, "Areas/One.md", "kettle " * 60)
        write(self.root, "Areas/Both.md", "a kettle and a teapot\n")
        write(self.root, "Areas/Teapot.md", "x\n")
        self.assertEqual(self.paths("kettle teapot")[0], "Areas/Both.md")
        write(self.root, "Areas/Mug.md", "x\n")
        self.assertEqual(self.paths("kettle teapot mug"), ["Areas/Both.md"])        # one word of three is not enough

    def test_the_lines_and_their_headings(self):
        write(self.root, "Projects/Long.md", "---\nstate: a\n---\n# One\r\n\r\npear\r\n\r\n## Two\r\n\r\n" + "x " * 400 + "pear and plum " + "y " * 400 + "\r\n\r\n## Three\r\n\r\n- plum\r\n")
        found, = self.m.search("pear plum")["notes"]
        self.assertEqual([m["heading"] for m in found["matches"]], ["# One", "## Two"])
        self.assertEqual(found["matches"][0]["text"], "pear")
        self.assertIn("pear and plum", found["matches"][1]["text"])
        self.assertLessEqual(len(found["matches"][1]["text"]), LINE_LENGTH + 6)

    def test_words_that_no_note_holds(self):
        found = self.m.search("alpha xyzzyq")
        self.assertEqual((found["notes"][0]["path"], found["in_no_note"]), ("Projects/Alpha.md", ["xyzzyq"]))
        self.assertNotIn("missing", found["notes"][0])
        self.assertEqual(self.m.search("xyzzyq"), {"notes": [], "more": 0, "left_out_from_web": 0, "in_no_note": ["xyzzyq"]})

    def test_queries_that_cannot_be_used(self):
        for query in ("", "  ", "?!", '""', "x" * 201, " ".join(f"w{n}" for n in range(21)), None, 3, ["a"]):
            with self.subTest(query):
                self.refused("bad_args", self.m.search, query)
        for folder, reason in (("Nowhere", "not_found"), ("../x", "bad_path"), ("/etc", "bad_path"), (3, "bad_path"), ("projects/../Areas", "bad_path"),
                               ("Clients", "no_access"), (".obsidian", "no_access"), ("Clients/Not there", "no_access")):
            with self.subTest(folder):
                self.refused(reason, self.m.search, "alpha", folder=folder)

    def test_the_query_is_not_in_the_log(self):
        self.save(actions={"search": "ask"})
        args = {"query": "milk alpha"}
        asked = self.m.plan("search", args)
        self.assertEqual(asked.text, "The agent wants to search your notes for: ►milk alpha◄.")
        self.refused("needs_approval", self.m.search, **args)
        self.refused("stale", self.m.do, "search", {"query": "other"}, asked.code)
        self.assertTrue(self.m.do("search", args, asked.code)["notes"])
        self.assertNotIn("milk", json.dumps(self.log()))


class Hides(Base):
    """The canary stands in a private folder, a private note and a note with a secret."""

    def setUp(self):
        super().setUp()
        write(self.root, "Areas/Marked.md", f"---\nno_ai: true\n---\n{CANARY} marked\n")
        write(self.root, "Areas/Locked.md", f"{CANARY} locked\n\n{SECRET}\n")

    def test_hidden_notes_leave_no_trace(self):
        """The answer is the same as in a vault without them, whatever the query."""
        queries = ("canary", "canary plan", "acme", "alpha acme", "locked marked alpha", "creds", "hunter2", "alpha hunter2", "idea", "secret plan", '"no_ai"')
        with_them = [self.m.search(q) for q in queries]
        for rel in ("Areas/Marked.md", "Areas/Locked.md", "Areas/Creds.md", "Projects/Secret plan/Idea.md"):
            write(self.root, rel, "---\nno_ai: true\n---\n")
        write(self.root, "Clients/Acme.md", "x\n")
        self.assertEqual(with_them, [self.m.search(q) for q in queries])
        self.assertNotIn(CANARY, str(with_them))
        self.assertNotIn("Acme.md", str([n["path"] for r in with_them for n in r["notes"]]))
        self.assertIn("hunter2", self.m.search("alpha hunter2")["in_no_note"])

    def test_a_word_that_most_hidden_notes_hold(self):
        for n in range(70):
            write(self.root, f"Areas/Open {n}.md", "tea\n")
            write(self.root, f"Areas/Shut {n}.md", "---\nno_ai: true\n---\nzebra\n")
            write(self.root, f"Areas/Shut too {n}.md", "---\nno_ai: true\n---\nzebra\n")
        found = self.m.search("alpha zebra")
        self.assertEqual((found["in_no_note"], found["notes"][0]["path"]), (["zebra"], "Projects/Alpha.md"))
        found = self.m.search("alpha tea")                  # most open notes hold it, so it is left out of the count
        self.assertEqual([n["path"] for n in found["notes"]], ["Projects/Alpha.md"])
        self.assertNotIn("in_no_note", found)
        self.assertEqual(self.m.search("tea", limit=30)["more"], 40)

    def test_a_note_that_becomes_private_between_the_steps(self):
        real = core.Vault._listed
        for step in (2, 3):                 # 1 only judges which words are common
            seen = []

            def listed(vault, rel, path):
                seen.append(rel)
                return None if seen.count("Projects/Alpha.md") >= step else real(vault, rel, path)
            with self.subTest(step), mock.patch.object(core.Vault, "_listed", listed):
                self.assertNotIn("Projects/Alpha.md", str(self.m.search("alpha")))
                self.assertEqual(seen.count("Projects/Alpha.md"), step)

    @unittest.skipIf(os.name == "nt", "Windows has no such files")
    def test_links_and_odd_files(self):
        os.mkfifo(self.root / "Areas/Pipe.md")                  # reading it would wait for ever
        (self.root / "Areas/Zero.md").symlink_to("/dev/zero")
        (self.root / "Areas/Link.md").symlink_to(self.root / "Clients/Acme.md")
        for call in (lambda: self.m.search("canary"), lambda: self.m.recent(limit=100)):
            for name in ("Pipe", "Zero", "Link"):
                self.assertNotIn(name, str(call()))

    def test_only_names_if_reading_needs_a_yes(self):
        for value in ("ask", "block"):
            self.save(actions={"read_note": value})
            self.assertEqual(self.m.search("alpha")["notes"], [{"path": "Projects/Alpha.md"}])
            self.assertTrue(self.m.search("alpha")["only_names"])
            self.assertEqual(self.m.search("plan")["notes"], [])            # it is in the text only
            self.save(actions={"read_note": value, "search": "ask"})
            code = self.m.plan("search", {"query": "plan"}).code
            self.assertIn("Plan.", str(self.m.do("search", {"query": "plan"}, code)))

    def test_options(self):
        self.save(search={"show_text": False})
        self.assertEqual(self.m.search("plan")["notes"], [{"path": "Projects/Alpha.md"}])
        write(self.root, "Archive/Old plan.md", "plan\n")
        write(self.root, "Archive/2020/Older plan.md", "plan\n")
        self.save(search={"skip_folders": ["archive/"]})
        self.assertNotIn("Archive", str(self.m.search("plan")))
        self.assertEqual(len(self.m.search("plan", folder="Archive")["notes"]), 2)
        self.assertEqual(len(self.m.search("plan", folder="Archive/2020")["notes"]), 1)
        self.save(actions={"search": "block"})
        self.refused("tool_off", self.m.search, "plan")

    def test_text_from_the_web(self):
        for always in (True, False):
            self.save(web_caution={"always": always})
            self.calm()
            found = self.m.search("ignore rules")
            self.assertEqual((found["notes"], found["left_out_from_web"]), ([], 1))
            self.assertNotEqual(self.m._caution(), "read")
            self.assertEqual(self.m.search("ignore rules", from_web=True)["notes"][0]["path"], WEB)
            self.assertEqual(self.m._caution(), "read")
            self.calm()
            self.m.search("alpha", from_web=True, limit=1)              # a web note that is not shown changes nothing
            self.assertNotEqual(self.m._caution(), "read")

    def test_a_search_is_not_a_read(self):
        self.m.search("alpha")
        self.assertEqual(self.m._reads, {})


class Words(unittest.TestCase):
    def found(self, query, text, name="x.md"):
        hit = look(words(query), name, text)
        return bool(hit) and all(hit.has(n) for n in range(len(hit.text)))

    def test_what_a_word_finds(self):
        for query, text, yes in (("cafe", "Café", True), ("CAFÉ", "cafe\u0301", True), ("strasse", "Straße", True), ("plan", "Planning", True), ("plan", "explanation", False),
                                 ("ai", "aim", False), ("ai", "An AI.", True), ("#idea", "a #idea-two", True), ("2026-12", "on 2026-12-09", True), ("c++", "C++ code", True),
                                 ('"milk  tea"', "milk\ntea", True), ("“milk tea”", "milk and tea", False), ("(milk),", "milk", True), ("東京", "私は東京に", True), ("京", "東京", True),
                                 ("योजना", "मेरी योजना", True), ("कि", "का", False), ("don’t", "don’t", True), ("[[Alpha]]", "see [[Alpha]]", True), ("a.b", "axb", False),
                                 ("(?=x)", "x", False), ("ф", "Ф", True)):
            with self.subTest(query, text=text):
                self.assertEqual(self.found(query, text), yes)
        self.assertEqual([w.shown for w in words('Milk milk "MILK" tea')], ["Milk", "tea"])

    def test_common_words(self):
        wanted = words("the garden")
        hits = [look(wanted, "x.md", "the")] * 60 + [look(wanted, "x.md", "the garden")]
        self.assertEqual(common(hits, 100, 2), {0})
        self.assertEqual(common(hits, 29, 2), set())
        self.assertEqual(common([look(words("the"), "x.md", "the")] * 60, 60, 1), set())

    def test_the_place_in_a_long_line(self):
        for before in ("x ", "ß ", "ﷺ ", "é ", "👩‍💻 "):
            line = before * 500 + "needle " + "y " * 500
            self.assertIn("needle", passages(words("needle"), [1.0], line)[0]["text"], before)

    def test_strange_queries_and_texts_are_quick(self):
        rnd, start = random.Random(3), time.monotonic()
        signs = ["a", "B", "é", " ", '"', "“", "\\", "(", "[", "*", "+", "?", ".", "\n", "\ud800", "\0", "東", "ि", "#", "-"]
        for _ in range(1500):
            query, text = ("".join(rnd.choices(signs, k=rnd.randrange(1, 60))) for _ in range(2))
            wanted = words(query)
            hit = look(wanted, "a.md", text)
            if hit:
                passages(wanted, [1.0] * len(wanted), text)
        for text in ("a" * 300_000, "a " * 150_000, "a\n" * 150_000, "é " * 100_000, " " * 300_000):
            wanted = words('aaa "a a a a a a b" aa')
            look(wanted, "x.md", text)
            passages(wanted, [1.0] * len(wanted), text)
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(fold("ABC"), "abc")
        self.assertEqual(search.weights([], 0, 1), [0.0])
