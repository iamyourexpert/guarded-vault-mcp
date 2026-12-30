"""The fourth security review: notes that an edit tells about, the template of the daily note, and questions that left something out."""

import contextlib
import io
import os
import shutil
import unittest
from unittest import mock

from helpers import CANARY, DAILY, Base, write

from guarded_vault_mcp import active_content as ac
from guarded_vault_mcp import core
from guarded_vault_mcp.cli import main

INBOX, TASK, ALPHA = "Inbox/Capture.md", "Tasks/Do.md", "Projects/Alpha.md"
NOPE = {"append": {"## Nope": "x"}}
LOW = [{"property": "priority", "op": "set", "value": "low"}]


class NotRead(Base):
    """An edit does not say what is in a note that the agent did not read."""

    def closed(self, how="ask", **more):
        self.save(actions={**self.settings["actions"], "read_note": how, **more})
        self.start()

    def test_capture_is_not_a_read(self):
        for how in ("ask", "block"):
            with self.subTest(how):
                self.closed(how)
                self.assertNotIn("sha256", self.m.capture("milk"))
                for sha in ("0" * 64, core.sha256(self.text(INBOX))):
                    self.refused("stale", self.m.patch_note, INBOX, sha, NOPE)
                    self.refused("stale", self.m.plan, "patch_note", {"path": INBOX, "base_sha256": sha, "patch": NOPE})

    def test_daily_log_is_not_a_read(self):
        self.closed()
        self.assertNotIn("sha256", self.m.daily_log("hi"))
        self.assertNotIn(DAILY, self.m._reads)
        (self.root / DAILY).unlink()
        self.assertNotIn("sha256", self.m.daily_log("hi"))              # a new one, with text from the owner

    def test_set_properties_is_not_a_read(self):
        self.closed()
        self.m.set_properties(LOW, path=TASK)
        self.assertNotIn(TASK, self.m._reads)

    def test_an_old_read_says_nothing_about_a_newer_note(self):
        self.closed()
        asked = self.m.plan("read_note", {"path": INBOX})
        sha = self.m.do("read_note", {"path": INBOX}, asked.code)["sha256"]
        self.assertIn("## Later", self.refused("heading_not_found", self.m.patch_note, INBOX, sha, NOPE))
        write(self.root, INBOX, self.text(INBOX) + f"\n## {CANARY}\n")
        self.assertNotIn(CANARY, self.refused("heading_not_found", self.m.patch_note, INBOX, sha, NOPE))
        result = self.m.patch_note(INBOX, sha, {"append": {"## Later": "x"}})
        self.assertTrue(result["merged"])
        self.assertNotIn("sha256", result)

    def test_a_note_of_its_own_and_a_read_one_can_be_edited_on(self):
        self.closed()
        sha = self.m.create_note("Agent/New.md", "# A\n")["sha256"]
        sha = self.m.patch_note("Agent/New.md", sha, {"append": {"# A": "one"}})["sha256"]
        self.m.patch_note("Agent/New.md", sha, {"append": {"# A": "two"}})
        self.assertIn("one\n\ntwo", self.text("Agent/New.md"))

    def test_capture_goes_on_as_usual_if_reading_is_allowed(self):
        self.assertIn("## Later", self.refused("heading_not_found", self.m.patch_note, INBOX, self.m.capture("milk")["sha256"], NOPE))

    def test_no_old_values(self):
        for how in ("ask", "block"):
            with self.subTest(how):
                write(self.root, TASK, "---\npriority: high\ntags: [a, b]\n---\n")
                self.closed(how)
                first = self.m.set_properties([*LOW, {"property": "tags", "op": "add", "value": "c"}], path=TASK)
                self.assertIn("priority: low\ntags: [a, b, c]", self.text(TASK))
                self.assertEqual(set(first), {"path", "done", "values"})
                self.assertEqual(self.m.set_properties(LOW, path=TASK), first)     # nor that nothing changed
                self.assertEqual([line["changed"] for line in self.log()[-2:]], [True, False])         # the owner can see it
                self.assertTrue(self.log()[-2]["undo"])

    def test_old_values_after_a_read(self):
        self.assertEqual(self.m.set_properties(LOW, path=TASK)["changes"], {"priority": {"old": "high", "new": "low"}})
        self.closed()
        self.m.do("read_note", {"path": TASK}, self.m.plan("read_note", {"path": TASK}).code)
        self.assertEqual(self.m.set_properties([{**LOW[0], "value": "mid"}], path=TASK)["changes"], {"priority": {"old": "low", "new": "mid"}})


class Template(Base):
    TEMPLATE = "Daily/Template.md"

    def template(self, rel, text="# {{title}}\n\n## 📝 Log\n"):
        write(self.root, rel, text)
        (self.root / DAILY).unlink(missing_ok=True)
        self.save(daily={**self.settings["daily"], "template": rel})
        self.start()

    def test_the_agent_cannot_change_it(self):
        for text in ("`{{date:[$]}}= dv.pages()`", "![x]({{date:[https:]}}//evil.example/a.png)", "<{{date:[img]}} src='https://evil.example/a.png'>"):
            with self.subTest(text):
                self.assertIsNone(ac.problem("", text))                 # harmless, until it is filled in
                self.template(self.TEMPLATE)
                self.refused("read_only", self.m.patch_note, self.TEMPLATE, self.sha(self.TEMPLATE), {"append": {"## 📝 Log": text}})
                self.m.daily_log("hi")
                self.assertEqual((ac.scripts(self.text(DAILY)), ac.remote_embeds(self.text(DAILY))), ({}, {}))

    def test_nor_make_it_or_write_it_in_another_way(self):
        self.template(self.TEMPLATE)
        (self.root / self.TEMPLATE).unlink()
        self.refused("read_only", self.m.create_note, self.TEMPLATE, "x")
        self.refused("read_only", self.m.create_note, "Daily/TEMPLATE.md", "x")
        self.m.create_note("Daily/Other.md", "x")

    def private(self, rel, text):
        self.template(rel, text)
        self.assertNotIn(CANARY, self.refused("no_template", self.m.daily_log, "hi"))
        self.assertFalse((self.root / DAILY).exists())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(["check", "--policy", str(self.tmp / "policy.yaml")])
        self.assertIn("it is private", out.getvalue())

    def test_a_private_one_is_not_used(self):
        self.private("Clients/Day.md", f"{CANARY}\n")
        self.private("Areas/Day.md", f"---\nno_ai: true\n---\n{CANARY}\n")

    def test_one_that_only_the_default_closes_is_used(self):
        self.save(access={"default": "none", "folders": {"write": ["Daily/", "Inbox/"]}})
        self.template("Templates/Day.md")
        self.m.daily_log("hi")
        self.assertIn("# 2026-12-09\n\n## 📝 Log\n\nhi", self.text(DAILY))


class Rest(Base):
    def test_a_lost_private_folder_keeps_its_name(self):
        (self.root / "Clients").rename(self.root / "Moved")
        for call in (lambda: self.m.read_note("Moved/Acme.md"), lambda: self.m.create_note("Fresh/a.md", "x"), lambda: self.m.search("x", folder="Moved")):
            message = self.refused("no_access", call)
            self.assertIn("a protected folder is gone", message)
            self.assertNotIn("Clients", message)

    def test_a_locked_section_in_one_note(self):
        for key in ("Projects/L.md", "projects/l.MD", "Projects/"):
            with self.subTest(key):
                write(self.root, "Projects/L.md", "# L\n\n## Fixed\n\nkeep\n\n## Free\n")
                self.save(write={"enabled": True, "locked_sections": {key: ["Fixed"]}})
                self.start()
                self.refused("locked_section", self.m.patch_note, "Projects/L.md", self.sha("Projects/L.md"), {"sections": {"## Fixed": "x"}})
                self.m.patch_note("Projects/L.md", self.sha("Projects/L.md"), {"sections": {"## Free": "x"}})
        write(self.root, "Projects/L.md.md", "## Fixed\n")               # another note
        self.save(write={"enabled": True, "locked_sections": {"Projects/L.md": ["Fixed"]}})
        self.m.patch_note("Projects/L.md.md", self.sha("Projects/L.md.md"), {"sections": {"## Fixed": "x"}})

    def test_the_question_for_a_search_says_where(self):
        self.save(actions={"search": "ask"})
        calls = [{"query": "rules", **more} for more in ({}, {"folder": "Clippings"}, {"from_web": True}, {"folder": "Clippings", "from_web": True})]
        asked = [self.m.plan("search", c) for c in calls]
        self.assertEqual(asked[0].text, "The agent wants to search your notes for: ►rules◄.")
        self.assertIn("in the folder ►Clippings◄ for: ►rules◄.", asked[3].text)
        self.assertEqual(["notes from the web" in a.text for a in asked], [False, False, True, True])
        self.assertEqual(len({a.code for a in asked}), 4)
        self.refused("stale", self.m.do, "search", calls[3], asked[0].code)
        self.assertEqual(self.m.do("search", calls[3], asked[3].code)["notes"][0]["path"], "Clippings/Article.md")

    def test_so_do_the_questions_for_lists(self):
        for tool in ("recent", "tasks"):
            with self.subTest(tool):
                self.save(actions={tool: "ask"}, web_caution={"always": False})
                plain, web = self.m.plan(tool, {}), self.m.plan(tool, {"from_web": True})
                self.assertNotIn("from the web", plain.text)
                self.assertIn("from the web", web.text)
                self.refused("stale", self.m.do, tool, {"from_web": True}, plain.code)
                self.save(web_caution={"enabled": False, "always": False})         # then a list always holds them
                self.assertEqual(self.m.plan(tool, {"from_web": True}), self.m.plan(tool, {}))

    @unittest.skipIf(os.name == "nt", "Windows has no such rights")
    def test_the_copy_while_saving_is_as_private_as_the_note(self):
        note, seen, real = self.root / ALPHA, [], shutil.copymode

        def copymode(a, b):
            seen.append(os.stat(b).st_mode & 0o777)
            real(a, b)
        self.addCleanup(os.umask, os.umask(0o022))
        for mode in (0o600, 0o664):
            note.chmod(mode)
            left = note.with_name(f".{os.getpid()}.guarded.tmp")         # from a crash
            left.write_text("x")
            left.chmod(0o666)
            with mock.patch.object(shutil, "copymode", copymode):
                core._write(note, "text")
            self.assertEqual((seen.pop(), note.stat().st_mode & 0o777, note.read_text()), (0o600, mode, "text"))
        core._write(self.root / "Projects/New.md", "x")
        self.assertEqual((self.root / "Projects/New.md").stat().st_mode & 0o777, 0o644)

    def test_a_tag_below_a_web_tag(self):
        for tags, web in (("[clippings/recipes]", True), ("Clippings/a/b", True), ("\n  - webclip/x", True), ("[clippingsx]", False), ("[my/clippings]", False)):
            with self.subTest(tags):
                write(self.root, "Areas/T.md", f"---\ntags: {tags}\n---\nx\n")
                self.calm()
                self.m.read_note("Areas/T.md")
                self.assertEqual(self.m.careful(), web)
        write(self.root, "Projects/T.md", "---\ntags: [clippings/recipes, b]\n---\nx\n")
        self.save(web_caution={"enabled": False, "always": False})
        self.refused("locked_property", self.m.set_properties, [{"property": "tags", "op": "remove", "value": "clippings/recipes"}], path="Projects/T.md")


if __name__ == "__main__":
    unittest.main()
