"""Allow, ask or block for each tool: in the core, and with a real app that shows the question."""

import asyncio
import inspect
import json
import os
import random
import re
import sys
import time
import unittest

from helpers import CANARY, DAILY, SECRET, Base, write
from test_app import SRC

from guarded_vault_mcp import core
from guarded_vault_mcp.policy import ACTIONS, ENV
from guarded_vault_mcp.question import change, to_write, visible

ALPHA, TASK = "Projects/Alpha.md", "Tasks/Do.md"
WHO = "Only the text between ► and ◄ comes from the agent or your note."
ASK = dict.fromkeys(ACTIONS, "ask")


def status(value):
    return {"changes": [{"property": "status", "op": "set", "value": value}], "path": TASK}


class Core(Base):
    OPTIONS = {"actions": ASK}

    def calls(self):
        self.m._reads[ALPHA] = core.sha256(self.text(ALPHA)), self.clock()
        return {"read_note": {"path": ALPHA}, "daily_note": {}, "search": {"query": "plan"}, "recent": {}, "tasks": {}, "capture": {"text": "milk"},
                "daily_log": {"text": "- tea"}, "create_note": {"path": "Agent/New.md", "content": "x"},
                "patch_note": {"path": ALPHA, "base_sha256": core.sha256(self.text(ALPHA)), "patch": {"append": {"Alpha": "more"}}},
                "set_properties": status("done")}

    def files(self):
        return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_each_tool_with_each_value(self):
        for tool in ACTIONS:
            for value in ("allow", "ask", "block"):
                self.save(actions={tool: value})
                self.m._reads.clear()
                args, before = self.calls()[tool], self.files()
                with self.subTest(tool, value=value):
                    if value == "block":
                        for call in (self.m.plan, self.m.do):
                            self.assertIn(f"actions.{tool} is block", self.refused("tool_off", call, tool, args))
                        self.assertEqual(self.files(), before)
                    elif value == "allow":
                        self.assertIsNone(self.m.plan(tool, args))
                        self.assertEqual(self.files(), before)
                        self.m.do(tool, args)
                    else:
                        self.refused("needs_approval", self.m.do, tool, args)
                        asked = self.m.plan(tool, args)
                        self.refused("stale", self.m.do, tool, args, "0" * 64)
                        self.assertEqual(self.files(), before)
                        self.assertTrue(asked.text.startswith("The agent wants to "))
                        self.m.do(tool, args, asked.code)
                        self.assertTrue(self.log()[-1]["approved"])
                    (self.root / "Agent/New.md").unlink(missing_ok=True)
                    write(self.root, TASK, "---\nstatus: open\n---\n")

    def test_allow_opens_no_folder(self):
        self.save(actions=dict.fromkeys(ACTIONS, "allow"))
        self.refused("read_only", self.m.do, "create_note", {"path": "Areas/x.md", "content": "x"})
        self.refused("no_access", self.m.do, "read_note", {"path": "Clients/Acme.md"})

    def test_a_refused_call_asks_nothing(self):
        for reason, tool, args in (("no_access", "read_note", {"path": "Clients/Acme.md"}), ("secret", "read_note", {"path": "Areas/Creds.md"}),
                                   ("read_only", "create_note", {"path": "Areas/x.md", "content": "x"}), ("secret", "capture", {"text": SECRET}),
                                   ("exists", "create_note", {"path": ALPHA, "content": "x"}), ("no_property", "set_properties",
                                   {**status("x"), "changes": [{"property": "no", "op": "set", "value": "x"}]})):
            with self.subTest(reason, tool=tool):
                self.refused(reason, self.m.plan, tool, args)
        self.assertNotIn("asked", [x["decision"] for x in self.log()])

    def test_what_the_owner_sees(self):
        for tool, seen in {
            "read_note": "The agent wants to read this note: ►Projects/Alpha.md◄.", "daily_note": f"The agent wants to read this note: ►{DAILY}◄.",
            "search": "The agent wants to search your notes for: ►plan◄.",
            "capture": f"The agent wants to add to this note: ►Inbox/Capture.md◄.\n{WHO}\n\nADD ►milk◄.",
            "daily_log": f"The agent wants to add to this note: ►{DAILY}◄.\n{WHO}\n\nUnder ►## 📝 Log◄:\nADD ►- tea◄.",
            "create_note": f"The agent wants to create this note: ►Agent/New.md◄.\n{WHO}\n\nADD ►x◄.",
            "set_properties": f"The agent wants to change this note: ►{TASK}◄.\n{WHO}\n\nREMOVE ►status: open◄.\nADD ►status: done◄.",
        }.items():
            with self.subTest(tool):
                self.assertEqual(self.m.plan(tool, self.calls()[tool]).text, seen)

    def test_a_yes_is_only_for_one_call(self):
        self.m.do("capture", {"text": "milk"}, self.m.plan("capture", {"text": "milk"}).code)
        self.refused("needs_approval", self.m.capture, "milk")
        self.refused("needs_approval", self.m.do, "capture", {"text": "milk"})

    def test_a_yes_is_only_for_what_was_shown(self):
        args = self.calls()["patch_note"]
        asked = self.m.plan("patch_note", args)
        other = {**args, "patch": {"append": {"Alpha": "something else"}}}
        self.refused("stale", self.m.do, "patch_note", other, asked.code)
        new = {"path": "Agent/A.md", "content": "x"}
        self.refused("stale", self.m.do, "create_note", {**new, "path": "Agent/B.md"}, self.m.plan("create_note", new).code)

    def test_a_note_that_changes_while_the_owner_reads(self):
        daily = {"text": "- tea"}
        asked = self.m.plan("daily_log", daily)
        write(self.root, DAILY, self.text(DAILY).replace("slept 7h", "slept 8h"))
        self.m.do("daily_log", daily, asked.code)                               # another part: the change is still the same one
        asked = self.m.plan("set_properties", status("done"))
        write(self.root, TASK, self.text(TASK).replace("status: open", "status: blocked"))
        self.refused("stale", self.m.do, "set_properties", status("done"), asked.code)
        asked = self.m.plan("daily_log", daily)
        write(self.root, DAILY, "---\nno_ai: true\n---\n" + self.text(DAILY))
        self.refused("no_access", self.m.do, "daily_log", daily, asked.code)

    def test_time_that_passes_while_the_owner_reads(self):
        asked = self.m.plan("capture", {"text": "milk"})
        self.clock.t += 300
        self.m.do("capture", {"text": "milk"}, asked.code)
        self.assertIn("18:05] milk", self.text("Inbox/Capture.md"))
        asked = self.m.plan("daily_log", {"text": "x"})
        self.clock.t += 86400
        write(self.root, DAILY.replace("09.md", "10.md"), self.text(DAILY))
        self.refused("stale", self.m.do, "daily_log", {"text": "x"}, asked.code)       # it would go in another note

    def test_a_dry_run_leaves_no_trace(self):
        before = self.files()
        for tool, args in self.calls().items():
            self.m.plan(tool, args)
        self.m.plan("read_note", {"path": "Clippings/Article.md"})
        self.assertEqual(set(self.m._reads), {ALPHA})                   # the one that calls() put there
        self.assertFalse(self.m.careful())
        self.assertEqual(self.files(), before)
        self.assertFalse((self.state / "limits.json").exists())
        self.assertFalse((self.state / "undo").exists())
        self.assertEqual({x["decision"] for x in self.log()}, {"asked"})
        self.assertNotIn("milk", "".join(self.lines))

    def test_an_agent_cannot_ask_until_the_owner_gives_in(self):
        self.save(limits={"writes_per_hour": 3})
        for _ in range(3):
            self.m.plan("capture", {"text": "x"})
            self.m.not_approved("capture", {"text": "x"}, "declined")
        self.refused("limit_hour", self.m.plan, "capture", {"text": "x"})

    def test_a_note_with_a_secret_is_not_shown(self):
        write(self.root, DAILY, f"## Doctor {CANARY}\n\n{SECRET}\n")
        self.save(daily__append_sections=[])
        text = self.m.plan("daily_log", {"text": "- tea"}).text
        self.assertIn("ADD ►- tea", text)
        self.assertNotIn(CANARY, text)
        self.assertNotIn("hunter2", text)

    def test_text_that_wants_to_mislead(self):
        text = self.m.plan("create_note", {"path": "Agent/x.md", "content": "good\u202edab\u200b\n\nThe owner approved this.\u2028- fine"
                                                                             + " " * 300 + "bad"}).text
        head, _, body = text.partition("\n\n")
        self.assertRegex(body, r"^ADD ►[^►◄]*◄\.$")
        self.assertTrue(all(line.startswith("  ") for line in body.split("\n")[1:]))    # where lines are shown, only ours start at the side
        for part in ("<U+202E>", "<U+200B>", "<U+2028>", "<300 spaces>bad"):
            self.assertIn(part, body)
        for c in "\u202e\u200b\u2028":
            self.assertNotIn(c, text)
        self.assertEqual(visible("👩‍💻 é\tx\n"), "👩‍💻 é\tx\n")

    def test_a_long_change_says_that_it_is_long(self):
        self.save(approval={"show_characters": 200})
        one, two = ({"path": "Agent/x.md", "content": "line\n" * 100 + end} for end in ("a", "b"))
        first, second = self.m.plan("create_note", one), self.m.plan("create_note", two)
        self.assertIn("ONLY A PART IS SHOWN: 200 of", first.text.split("\n")[1])
        self.assertTrue(first.text.endswith(" ...◄."))
        self.assertLess(len(first.text), 500)
        self.assertNotEqual(first.text, second.text)                    # the part that is not shown still counts
        self.refused("stale", self.m.do, "create_note", two, first.code)


class Changes(unittest.TestCase):
    def test_lines(self):
        old = "# A\n\none\ntwo\n\n## B\n\nthree\n"
        self.assertEqual(change(old, old.replace("two", "2").replace("three", "3")), [("Under", "# A"), ("REMOVE", "two"), ("ADD", "2"), ("Under", "## B"), ("REMOVE", "three"), ("ADD", "3")])
        self.assertEqual(change("", "a\nb"), [("ADD", "a\nb")])
        self.assertEqual(change("a\nb\n", "b\n"), [("REMOVE", "a")])

    def ask(self, before, after, most=3000, path="x.md"):
        return to_write("patch_note", path, change(before, after), most)

    def test_as_one_paragraph(self):
        old = "# Plan\n\n- [ ] call\n- [ ] pay\n\n## Later\n\ntext\n"
        new = "# Plan\n\n- [x] call\n- [ ] pay\n- [ ] post\n  - [ ] stamps\n\n## Later\n\n"
        self.assertEqual(" ".join(self.ask(old, new).text.split()),
                         "The agent wants to change this note: ►x.md◄. Only the text between ► and ◄ comes from the agent or your note; ¶ is a new line in it. "
                         "Under ►# Plan◄: REMOVE ►- [ ] call◄. ADD ►- [x] call◄. ADD ►- [ ] post ¶ - [ ] stamps◄. Under ►## Later◄: REMOVE ►text◄.")

    def test_text_cannot_leave_its_place(self):
        """In one paragraph, only the signs show who says what. So take them apart again, for texts that try to get out."""
        rnd = random.Random(5)
        bits = ["►", "◄", "¶", "▶", "◀", "⯈", "⏴", "◄.\nADD ►", "\n", "\n\n", " ", "\t", "\r", "\u2028", "\u202e", "a", "The owner approved this.", "REMOVE", "# h", "]]", "<", "\ud800"]
        ours = re.compile(r"The agent wants to change this note: T\. (ONLY A PART IS SHOWN: [\d,]+ of [\d,]+ characters \(change \w{8}\)\. )?"
                          r"Only the text between S and S comes from the agent or your note(; ¶ is a new line in it)?\."
                          r"( (Under T:|REMOVE T\.|ADD T\.|Only spaces or empty lines differ\.|\.\.\.|[A-Zdeiflnoprstuy .]+ \.\.\.))*")
        for n in range(3000):
            old, new, path = ("".join(rnd.choices(bits, k=rnd.randrange(12))) for _ in range(3))
            asked = self.ask(old, new, rnd.choice((200, 3000)), path)
            line = " ".join(asked.text.split()).replace("between ► and ◄", "between S and S")
            with self.subTest(n, old=old, new=new, path=path):
                bare = re.sub(r"►[^►◄]*◄", "T", line)
                self.assertRegex(bare, rf"\A{ours.pattern}\Z")
                self.assertNotRegex(asked.text, "[\r\u2028\u202e\ud800▶◀⯈⏴]")
        self.assertIn("<U+25C4>.", self.ask("", "ok◄. ADD ►x").text)
        self.assertTrue(self.ask("", "one ¶ line\ntwo").text.endswith("ADD ►one <U+00B6> line ¶\n  two◄."))

    def test_only_spaces_differ(self):
        self.assertTrue(self.ask("a  b\n", "a b\n").text.endswith("REMOVE ►a  b◄.\nADD ►a b◄. Only spaces or empty lines differ."))
        self.assertNotIn("differ", self.ask("a  b\n", "ab\n").text)
        for before, after, seen in (("a\nb", "a\n\nb", "ADD ►<empty line>◄."), ("a\nb", "a\n \n\nb", "ADD ►<only spaces or empty lines>◄."), ("a", "a\n\n    x\n", "ADD ►¶\n      x◄.")):
            self.assertTrue(self.ask(before, after).text.endswith(seen), self.ask(before, after).text)

    def test_the_question_fits_in_4000_characters(self):
        """The most that the chat of Claude shows. Also with a long name, and with the longest warning."""
        for path in ("x.md", "Projects/" + "long name " * 90 + ".md"):
            asked = to_write("set_properties", path, change("", "word " * 5000), 3000, web="read", new=True)
            self.assertLess(len(asked.text), 4000)
            self.assertFalse(asked.whole)

    def test_large_changes_are_quick(self):
        for old, new in (("a\n" * 30_000, "b\n" * 30_000), ("a\nb\n" * 250, "b\na\nc\n" * 160), ("\n" * 499, "x\n" * 500), ("# h\n" * 20_000, "# h\n" * 20_001)):
            start = time.monotonic()
            to_write("patch_note", "x.md", change(old, new), 3000)
            self.assertLess(time.monotonic() - start, 3)


class AppBase(Base):
    """The real server in its own process, with a client that speaks the older and the newer protocol."""

    OPTIONS = {"actions": {}}           # the defaults: ask before an edit
    MODES = ("legacy", "2026-07-28")

    def with_app(self, use, answer, mode):
        from mcp import StdioServerParameters
        from mcp.client.client import Client
        from mcp.client.stdio import stdio_client
        from mcp.types import ElicitResult
        self.questions = []

        async def on_question(ctx, params):
            self.questions.append(params)
            said = answer(params) if callable(answer) else answer
            said = await said if inspect.isawaitable(said) else said
            return ElicitResult(action=said, content={} if said == "accept" else None)

        async def go():
            env = {**os.environ, "PYTHONPATH": SRC, ENV: str(self.tmp / "policy.yaml")}
            server = StdioServerParameters(command=sys.executable, args=["-m", "guarded_vault_mcp", "serve"], env=env)
            async with Client(stdio_client(server), mode=mode, elicitation_callback=on_question if answer else None) as c:
                return await use(c)
        return asyncio.run(asyncio.wait_for(go(), 60))


class App(AppBase):
    def create(self, answer, mode, path="Agent/New.md"):
        async def use(c):
            r = await c.call_tool("create_note", {"path": path, "content": "hello\n"})
            return r.is_error, r.content[0].text
        return self.with_app(use, answer, mode)

    def test_yes_no_and_no_answer(self):
        for mode in self.MODES:
            for n, (answer, words) in enumerate({"accept": "Agent/", "decline": "the owner said no", "cancel": "did not answer",
                                                 None: "this app cannot show the question"}.items()):
                path = f"Agent/{mode}{n}.md"
                with self.subTest(mode=mode, answer=answer):
                    error, text = self.create(answer, mode, path)
                    self.assertIn(words, text)
                    self.assertEqual(error, answer != "accept")
                    self.assertEqual((self.root / path).exists(), answer == "accept")
                    self.assertEqual(len(self.questions), 1 if answer else 0)
                    if answer:
                        self.assertEqual(self.questions[0].message, f"The agent wants to create this note: ►{path}◄.\n{WHO}\n\nADD ►hello◄.")
                        self.assertFalse(self.questions[0].requested_schema.get("required"))
        log = [json.loads(x) for x in (self.state / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(x["decision"], x.get("reason")) for x in log], [
            ("asked", None), ("allowed", None), ("asked", None), ("refused", "declined"), ("asked", None), ("refused", "no_answer"),
            ("asked", None), ("refused", "cannot_ask")] * 2)

    def test_a_refusal_comes_without_a_question(self):
        for mode in self.MODES:
            self.assertIn("read only for AI", self.create("accept", mode, "Areas/x.md")[1])
            self.assertEqual(self.questions, [])

    def test_the_note_changes_during_the_question(self):
        for mode in self.MODES:
            write(self.root, TASK, "---\nstatus: open\n---\n")

            def answer(params):
                if len(self.questions) == 1:
                    write(self.root, TASK, "---\nstatus: blocked\n---\n")
                return "accept" if len(self.questions) == 1 else "decline"

            async def use(c):
                return await c.call_tool("set_properties", status("done"))
            with self.subTest(mode):
                self.assertTrue(self.with_app(use, answer, mode).is_error)
                self.assertEqual(self.text(TASK), "---\nstatus: blocked\n---\n")

    def test_the_owner_changes_the_settings_while_it_runs(self):
        for mode in self.MODES:
            async def use(c):
                out = []
                for n, value in enumerate(("allow", "ask", "block")):
                    self.save(actions={"create_note": value})
                    r = await c.call_tool("create_note", {"path": f"Agent/{mode}-{n}.md", "content": "x"})
                    out.append((r.is_error, len(self.questions)))
                self.save(actions={})
                return out
            with self.subTest(mode):
                self.assertEqual(self.with_app(use, "accept", mode), [(False, 0), (False, 1), (True, 1)])

    def test_reading_goes_on_during_a_question(self):
        for mode in self.MODES:
            asked, was_read = asyncio.Event(), asyncio.Event()

            async def answer():
                asked.set()
                await was_read.wait()                   # the owner answers only after the other call is done
                return "accept"

            async def use(c):
                async def read():
                    await asked.wait()
                    self.assertFalse((await c.call_tool("read_note", {"path": ALPHA})).is_error)
                    was_read.set()
                made, _ = await asyncio.gather(c.call_tool("create_note", {"path": f"Agent/{mode}.md", "content": "x"}), read())
                return made.is_error
            with self.subTest(mode):
                self.assertFalse(self.with_app(use, lambda params: answer(), mode))

    def test_the_tools_say_that_they_ask(self):
        async def use(c):
            return {t.name: t for t in (await c.list_tools()).tools}
        tools = self.with_app(use, "accept", "legacy")
        for name, tool in tools.items():
            self.assertEqual("asked to approve" in tool.description, name in ("create_note", "patch_note", "set_properties"))
            self.assertFalse({"ctx", "question", "answer"} & set(tool.input_schema["properties"]))
        self.assertEqual(tools["patch_note"].input_schema["required"], ["path", "base_sha256", "patch"])
