"""The read filter, the write rules and the edits."""

import json
import os
import shutil
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import yaml
from helpers import CANARY, DAILY, SECRET, Base, write

from guarded_vault_mcp import core
from guarded_vault_mcp.frontmatter import entries, properties

TASK = "Tasks/Do.md"


def ch(prop, op, value):
    return {"property": prop, "op": op, "value": value}


class Reading(Base):
    def test_a_note_with_its_hash_and_links_as_written(self):
        r = self.m.read_note("Projects/Alpha.md")
        self.assertIn("![[Clients/Acme]]", r["content"])
        self.assertNotIn(CANARY, r["content"])
        self.assertEqual(len(r["sha256"]), 64)
        self.refused("not_found", self.m.read_note, "Projects/None.md")

    def test_a_note_with_a_secret_is_not_served_at_all(self):
        self.assertNotIn("hunter2", self.refused("secret", self.m.read_note, "Areas/Creds.md"))
        self.assertNotIn("Areas/Creds.md", [n["path"] for n in self.m.recent(limit=100)["notes"]])
        write(self.root, "Tasks/S.md", f"---\nstatus: open\nnote: {SECRET}\n---\n")
        self.assertEqual([t["title"] for t in self.m.tasks()["tasks"]], ["Do"])

    def test_recent(self):
        os.utime(self.root / "Areas/Health.md", (self.clock.t - 9 * 86400,) * 2)
        os.utime(self.root / "Projects/Alpha.md", (self.clock.t - 60,) * 2)
        paths = [n["path"] for n in self.m.recent(limit=100)["notes"]]
        self.assertIn("Projects/Alpha.md", paths)
        self.assertFalse({"Areas/Health.md", "Clients/Acme.md", "Projects/Secret plan/Idea.md"} & set(paths))
        self.assertEqual(len(self.m.recent(limit=1)["notes"]), 1)

    def test_tasks(self):
        self.assertEqual(self.m.tasks()["tasks"], [{"path": TASK, "title": "Do", "status": "open", "priority": "high", "due": "2026-12-10"}])
        self.assertEqual([t["title"] for t in self.m.tasks("Done, x")["tasks"]], ["Done"])
        write(self.root, "Tasks/Sub/Bad.md", "---\nstatus: open\nx: [\n---\n")      # not YAML: left out, no error
        write(self.root, "Tasks/Sub/Good.md", '---\nstatus: open\npriority:\n  - a\n  - "[[B]]"\n---\n')
        write(self.root, "Tasks/Sub/Odd.md", "---\nstatus: open\npriority: .nan\ndue: {a: 2026-01-01}\n---\n")
        self.assertEqual([t["priority"] for t in self.m.tasks()["tasks"]], ["high", ["a", "[[B]]"], "nan"])

    def test_daily_note(self):
        self.assertEqual(self.m.daily_note()["path"], DAILY)
        self.clock.t += 7 * 3600                                                    # 1:00 the next day in Perth
        self.refused("not_found", self.m.daily_note)
        self.assertEqual(self.m.daily_note("2026-12-09")["path"], DAILY)
        for bad in ("9 Dec", "2026-13-01", "../x", 5):
            self.refused("bad_args", self.m.daily_note, bad)


class LargeInput(unittest.TestCase):
    def test_properties_are_read_quickly(self):
        for unit in ("a:\n", "a: b\n", "  a:\n", "- a: b\n", "{a: ", "a:\n - b\n", '"a": ', "- ", "a: [", "? a\n"):
            start = time.monotonic()
            list(entries("---\n" + unit * (100_000 // len(unit)) + "\n---\n"))
            with self.subTest(unit):
                self.assertLess(time.monotonic() - start, 2)


class Log(Base):
    def test_one_line_for_each_call_and_never_note_text(self):
        self.m.capture("hello world")
        for rel in ("Clients/Acme.md", "Areas/Creds.md", "Projects/\u2028" + SECRET + ".md"):
            with self.assertRaises(core.Refused):
                self.m.read_note(rel)
        log = self.log()
        self.assertEqual([(x["tool"], x["decision"], x.get("reason")) for x in log],
                         [("capture", "allowed", None), ("read_note", "refused", "no_access"), ("read_note", "refused", "secret"),
                          ("read_note", "refused", "not_found")])
        for text in ("hello", CANARY, "hunter2"):
            self.assertNotIn(text, "".join(self.lines))

    def test_an_error_does_not_show_note_text(self):
        (self.root / "Projects/Bin.md").write_bytes(b"\xff" + CANARY.encode())
        self.assertNotIn(CANARY, self.refused("error", self.m.read_note, "Projects/Bin.md"))

    def test_the_log_file(self):
        m = core.Vault(self.m._source, clock=self.clock)
        m.recent()
        self.assertEqual(json.loads((self.state / "audit.jsonl").read_text(encoding="utf-8"))["tool"], "recent")


class WriteRules(Base):
    def test_writes_off(self):
        self.save(write__enabled=False)
        for tool in core.WRITE_TOOLS:
            with self.subTest(tool):
                args = {"create_note": ("a", "b"), "patch_note": ("a", "b", {}), "set_properties": ([],)}.get(tool, ("x",))
                self.assertIn("write.enabled", self.refused("tool_off", getattr(self.m, tool), *args))

    def test_there_is_no_way_to_delete_or_move(self):
        self.assertEqual({n for n in dir(self.m) if not n.startswith("_") and callable(getattr(self.m, n))} - {"clock", "careful", "plan", "do", "not_approved"},
                         set(core.READ_TOOLS + core.WRITE_TOOLS))

    def test_capture_lands_in_its_section(self):
        self.m.capture("buy\n batteries {date}")
        self.assertEqual(self.text("Inbox/Capture.md"), "# Capture\n\n## 🗒 Quick Captures\n\n- old\n"
                         "- [agent 2026-12-09 18:00] buy batteries {date} #new\n\n---\n\n## Later\n")
        self.save(capture__section="Later", capture__format="{text}")
        self.m.capture("- plain")
        self.assertTrue(self.text("Inbox/Capture.md").endswith("## Later\n\n- plain\n"))
        self.save(capture__section="")
        self.m.capture("- at the end")
        self.assertTrue(self.text("Inbox/Capture.md").endswith("- plain\n- at the end\n"))
        self.refused("bad_args", self.m.capture, " \n")

    def test_daily_log(self):
        self.m.daily_log("- 10:00 walk")
        self.assertTrue(self.text(DAILY).endswith("- 08:00 up\n- 10:00 walk\n"))
        self.m.daily_log("- 11:00 tea", "log")
        self.refused("bad_args", self.m.daily_log, "x", "💤 Health")
        self.refused("heading_not_found", self.m.daily_log, "x", "Reflection")
        self.refused("heading_in_text", self.m.daily_log, "x\n# New")
        self.save(daily__append_sections=[])
        self.m.daily_log("at the end")
        self.assertTrue(self.text(DAILY).endswith("- 11:00 tea\n\nat the end\n"))

    def test_a_line_in_a_note_with_a_secret_is_not_a_read(self):
        write(self.root, DAILY, self.text(DAILY) + SECRET + "\n")
        self.assertNotIn("sha256", self.m.daily_log("- fine"))
        self.refused("stale", self.m.patch_note, DAILY, core.sha256(self.text(DAILY)), {"append": {"Log": "x"}})

    def test_what_may_not_be_saved(self):
        token = "AKIA" + "ABCDEFGHIJKLMNOP"
        for text, reason in {SECRET: "secret", token: "secret", "4111 1111 1111 " + "1111": "secret", "<% x %>": "active_content:templater",
                             "```dataviewjs\nx\n```": "active_content:dataviewjs", "a `$= 1` b": "active_content:inline_js",
                             "<script>1</script>": "active_content:script_tag", "![](https://e.example/x)": "active_content:remote_embed",
                             "a\x1bb": "bad_args", "a\ud800b": "bad_args"}.items():
            with self.subTest(text):
                self.refused(reason, self.m.create_note, "Agent/x.md", text)
                self.refused(reason, self.m.patch_note, "Agent/Notes.md", self.sha("Agent/Notes.md"), {"append": {"Agent notes": text}})
                self.refused(reason, self.m.daily_log, text)
                if "```" not in text:
                    self.refused(reason, self.m.capture, text)
        self.refused("too_large", self.m.create_note, "Agent/x.md", "a " * 40000)
        self.assertFalse((self.root / "Agent/x.md").exists())

    def test_secret_options(self):
        cases = {"tokens": "AKIA" + "ABCDEFGHIJKLMNOP", "cards": "4111 1111 1111 " + "1111", "india": "2345 6789 0123", "words": "my bank account"}
        for on in cases:
            self.save(secrets={"groups": [on], "password_word": "off"})
            for group, text in cases.items():
                write(self.root, "Areas/S.md", text)
                with self.subTest(on=on, text=group):
                    if on == group:
                        self.refused("secret", self.m.read_note, "Areas/S.md")
                    else:
                        self.m.read_note("Areas/S.md")
        for option, hidden in {"off": [], "with_value": [SECRET], "any": [SECRET, "a password manager"]}.items():
            self.save(secrets={"password_word": option})
            for text in (SECRET, "a password manager"):
                write(self.root, "Areas/S.md", text)
                with self.subTest(option, text=text):
                    self.refused("secret", self.m.read_note, "Areas/S.md") if text in hidden else self.m.read_note("Areas/S.md")

    def test_limits(self):
        self.save(limits={"writes_per_hour": 2, "writes_per_day": 3, "property_writes_per_hour": 1})
        self.m.capture("1")
        self.m.capture("2")
        self.refused("limit_hour", self.m.capture, "3")
        self.start()                                                    # a restart does not clear the count
        self.refused("limit_hour", self.m.create_note, "Agent/x.md", "3")
        self.m.set_properties([ch("status", "set", "a")], path=TASK)    # has its own limit
        self.assertFalse(self.m.set_properties([ch("status", "set", "a")], path=TASK)["changed"])      # nothing to do, nothing counted
        self.refused("limit_hour", self.m.set_properties, [ch("status", "set", "b")], path=TASK)
        self.clock.t += 3601
        self.m.capture("3")
        self.clock.t += 3601
        self.refused("limit_day", self.m.capture, "4")
        self.save(limits={"writes_per_hour": "none", "writes_per_day": "none"})
        self.m.capture("4")

    def test_parallel_calls_keep_to_the_limit(self):
        self.save(limits={"writes_per_hour": 5})

        def go(i):
            try:
                return bool(self.m.capture(f"n{i}"))
            except core.Refused:
                return False
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(go, range(16))), 5)
        self.assertEqual(self.text("Inbox/Capture.md").count("#new"), 5)

    def test_sync_flag(self):
        flag = self.tmp / "ready"
        self.save(sync={"ready_file": str(flag), "ready_file_max_age_seconds": 60})
        self.refused("not_in_sync", self.m.capture, "x")
        flag.touch()
        self.m.capture("x")
        os.utime(flag, (time.time() - 90,) * 2)
        self.refused("not_in_sync", self.m.capture, "y")


class WebCaution(Base):
    def test_after_a_web_note_only_some_writes_work(self):
        self.save(web_caution={"other_writes": "refuse"})
        sha = self.sha("Projects/Alpha.md")
        sha_inbox = self.sha("Inbox/Capture.md")
        self.m.read_note("Clippings/Article.md")
        for call in (lambda: self.m.daily_log("x"), lambda: self.m.create_note("Projects/x.md", "x"),
                     lambda: self.m.patch_note("Projects/Alpha.md", sha, {"append": {"Alpha": "x"}}),
                     lambda: self.m.patch_note("Inbox/Capture.md", sha_inbox, {"append": {"Later": "x"}}),
                     lambda: self.m.set_properties([ch("status", "set", "two words")], path=TASK)):
            self.refused("web_caution", call)
        self.m.capture("fine")
        self.m.create_note("Agent/x.md", "fine")
        self.save(web_caution={"still_allowed": [], "other_writes": "refuse"})
        self.refused("web_caution", self.m.create_note, "Agent/y.md", "x")
        self.clock.t += 15 * 60 + 1
        self.m.daily_log("later")

    def test_what_makes_a_web_note(self):
        for head, web in {"source: https://e.example/x": True, "Source-URL: 'http://e.example'": True, "source: a book": False,
                          "tags: [a, Clippings]": True, "tags:\n  - '#web-clip'": True, "tags: clipping": True, "tags: [clip]": False,
                          "source:\n  - https://e.example": True, "link: https://e.example": False}.items():
            write(self.root, "Areas/W.md", f"---\n{head}\n---\nx\n")
            self.calm()
            self.m.read_note("Areas/W.md")
            with self.subTest(head):
                self.assertEqual(self.m.careful(), web)

    def test_options(self):
        self.save(web_caution={"folders": ["Areas/"], "properties": ["from"], "tags": ["x"], "minutes": 1})
        self.m.read_note("Clippings/Article.md")
        self.assertFalse(self.m.careful())
        self.m.read_note("Areas/Health.md")
        self.assertTrue(self.m.careful())
        self.clock.t += 61
        self.assertFalse(self.m.careful())
        self.save(web_caution={"enabled": False})
        self.m.read_note("Clippings/Article.md")
        self.m.daily_log("x")

    def test_the_mark_cannot_be_removed(self):
        rel = "Agent/W.md"
        write(self.root, rel, "---\nstatus: a\ntags: [web-clip, b]\n---\nx\n")
        self.refused("locked_property", self.m.patch_note, rel, self.sha(rel), {"frontmatter": {"tags": ["b"]}})
        self.refused("locked_property", self.m.set_properties, [ch("tags", "remove", "web-clip")], path=rel)
        self.m.set_properties([ch("tags", "remove", "b")], path=rel)

    def test_a_change_to_a_web_note_starts_it(self):
        write(self.root, "Projects/W.md", "---\nstatus: a\nsource: https://e.example\n---\n")
        self.refused("needs_approval", self.m.set_properties, [ch("status", "set", "two words")], path="Projects/W.md")
        self.assertTrue(self.m.careful())


class Undo(Base):
    def test_copies(self):
        before = self.text("Inbox/Capture.md")
        name = self.m.capture("x")["undo"]
        self.assertEqual((self.state / "undo" / name / "Inbox/Capture.md").read_text(encoding="utf-8"), before)
        self.assertEqual(self.m.create_note("Agent/n.md", "x")["undo"], "")
        self.save(undo={"keep_copies": 2})
        for i in range(3):
            self.clock.t += 60
            last = self.m.capture(str(i))["undo"]
        kept = sorted(p.name for p in (self.state / "undo").iterdir())
        self.assertEqual((len(kept), kept[-1]), (2, last))

    def test_no_copy_no_write(self):
        before = self.text("Inbox/Capture.md")
        for method, name in (("copies", "undo"), ("git", "git")):
            self.save(undo={"method": method})
            (self.state / name).write_text("in the way", encoding="utf-8")
            self.refused("undo_failed", self.m.capture, "x")
            self.assertEqual(self.text("Inbox/Capture.md"), before)
        self.save(undo={"method": "off"})
        self.assertEqual(self.m.capture("x")["undo"], "")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git(self):
        # The owner's own Git may change line ends (the default on Windows). A revert must give the note back as it was.
        write(self.tmp, "gitconfig", "[core]\n\tautocrlf = true\n")
        self.enterContext(mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(self.tmp / "gitconfig")))
        self.save(undo={"method": "git", "author": "helper"})
        before = self.text("Inbox/Capture.md")
        commit = self.m.capture("x")["undo"]
        git = ["git", f"--git-dir={self.state / 'git'}", f"--work-tree={self.root}", "-c", "user.name=t", "-c", "user.email=t@t"]
        log = subprocess.run([*git, "log", "--format=%an|%s"], capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(log, ["helper|capture: Inbox/Capture.md", "helper|before capture: Inbox/Capture.md"])
        subprocess.run([*git, "revert", "--no-edit", commit], check=True, capture_output=True)
        self.assertEqual(self.text("Inbox/Capture.md"), before)
        self.assertFalse((self.root / ".git").exists())


class PatchNote(Base):
    P = "Projects/Edit.md"
    NOTE = "---\ntype: x\n# comment\n---\n# Edit\n\n## 📝 Log\n\n- one\n\n### Child\n\nkeep me\n\n## Next steps\n\n- a\n"

    def patched(self, patch, text=NOTE):
        write(self.root, self.P, text)
        self.clock.t += 600
        self.m.patch_note(self.P, self.sha(self.P), patch)
        return self.text(self.P)

    def refuses(self, reason, patch, text=NOTE):
        write(self.root, self.P, text)
        message = self.refused(reason, self.m.patch_note, self.P, self.sha(self.P), patch)
        self.assertEqual(self.text(self.P), text)
        return message

    def test_headings(self):
        for h in ("## Next steps", "## next STEPS", "Next steps", "##   Next  steps ##"):
            self.assertIn("## Next steps\n\n- b\n", self.patched({"sections": {h: "- b"}}))
        for h in ("## 📝 Log", "log"):
            self.assertIn("- one\n- two\n\n### Child", self.patched({"append": {h: "- two"}}))
        self.assertIn("## 📝 Log", self.refuses("heading_not_found", {"sections": {"## Risks": "x"}}))
        self.refuses("heading_ambiguous", {"sections": {"a": "x"}}, "## A\n\n## a\n")
        self.refuses("bad_args", {"sections": {"## Log": "a", "log": "b"}})
        self.refuses("heading_in_text", {"sections": {"Next steps": "## B"}})
        self.assertTrue(self.patched({"append": {"Risks": "- r"}, "create_missing": True}).endswith("\n\n## Risks\n\n- r\n"))

    def test_subsections_and_code(self):
        self.assertNotIn("Sub" + "odh", self.refuses("would_drop_subsections", {"sections": {"Log": "- x"}}))
        self.assertNotIn("keep me", self.patched({"sections": {"Log": "- x"}, "remove_subsections": True}))
        t = "## Setup\n\n```bash\n# install\n```\nend\n\n## B\n"
        self.assertEqual(self.patched({"sections": {"Setup": "new"}}, t), "## Setup\n\nnew\n\n## B\n")
        self.refuses("open_code_block", {"append": {"A": "x"}}, "## A\n\n```\ncode\n")

    def test_append_keeps_a_dividing_line_below(self):
        self.assertEqual(self.patched({"append": {"A": "- b"}}, "## A\n\n- a\n\n---\n\n## B\n"), "## A\n\n- a\n- b\n\n---\n\n## B\n")
        self.assertEqual(self.patched({"append": {"A": "b"}}, "## A\n\n---\n"), "## A\n\nb\n\n---\n")
        self.assertEqual(self.patched({"append": {"A": "b"}}, "## A\n\ntitle\n---\n"), "## A\n\ntitle\n---\n\nb\n")     # an old-style heading

    def test_replace_and_all_or_nothing(self):
        self.assertTrue(self.patched({"replace": [{"old_text": "- a", "new_text": "- b"}]}).endswith("- b\n"))
        self.refuses("text_not_found", {"replace": [{"old_text": "type: x", "new_text": "y"}]})
        self.refuses("text_ambiguous", {"replace": [{"old_text": "- ", "new_text": "x"}]})
        self.refuses("heading_not_found", {"replace": [{"old_text": "- a", "new_text": "- z"}], "append": {"No": "x"}})

    def test_shape(self):
        for bad in ({}, [], "x", None, {"other": {}}, {"sections": []}, {"replace": {}}, {"replace": [{"old_text": "a"}]},
                    {"append": {"Log": "x"}, "create_missing": "yes"}, {"append": {"Log": 5}}, {"replace": [{"old_text": "", "new_text": "x"}]}):
            with self.subTest(bad):
                self.refuses("bad_args", bad)

    def test_joined_text_is_checked(self):
        self.refuses("active_content:templater", {"replace": [{"old_text": "X", "new_text": "%"}]}, "<X now %>\n")
        self.refuses("secret", {"replace": [{"old_text": "colour", "new_text": "password"}]}, "my colour is hunter2\n")
        self.assertIn("- b", self.patched({"append": {"B": "- b"}}, "<% old %>\n\n## B\n"))

    def test_locked_parts_of_a_daily_note(self):
        note = self.text(DAILY)
        for patch in ({"sections": {"Health": "x"}}, {"append": {"💤 Health": "x"}}, {"replace": [{"old_text": "7h", "new_text": "9h"}]},
                      {"append": {"## Health": "x"}, "create_missing": True}):
            self.refused("locked_section", self.m.patch_note, DAILY, self.sha(DAILY), patch)
        for patch in ({"frontmatter": {"sleep_score": 99}}, {"frontmatter": {"Sleep-hours": 9}}, {"frontmatter": {"date": "2026-01-01"}}):
            self.refused("locked_property", self.m.patch_note, DAILY, self.sha(DAILY), patch)
        self.assertEqual(self.text(DAILY), note)
        self.m.patch_note(DAILY, self.sha(DAILY), {"replace": [{"old_text": "- 08:00 up", "new_text": "- 06:00 up"}], "frontmatter": {"place": "Pune"}})
        write(self.root, "Projects/H.md", "## Health\n\nx\n")
        self.m.patch_note("Projects/H.md", self.sha("Projects/H.md"), {"append": {"Health": "y"}})     # only in Daily/

    def test_when_the_note_changed_after_the_read(self):
        other = self.NOTE.replace("keep me", "edited on the phone")
        for patch, ok in (({"append": {"Next steps": "- b"}}, True), ({"replace": [{"old_text": "- a", "new_text": "- b"}]}, True),
                          ({"sections": {"Next steps": "- b"}}, False), ({"frontmatter": {"type": "y"}}, False)):
            for option in ("merge", "refuse"):
                self.save(write={"enabled": True, "if_note_changed": option})
                write(self.root, self.P, self.NOTE)
                sha = self.sha(self.P)
                write(self.root, self.P, other)
                with self.subTest(patch, option=option):
                    if ok and option == "merge":
                        self.assertTrue(self.m.patch_note(self.P, sha, patch)["merged"])
                        self.assertIn("edited on the phone", self.text(self.P))
                    else:
                        self.refused("stale", self.m.patch_note, self.P, sha, patch)
                        self.assertEqual(self.text(self.P), other)

    def test_a_read_is_needed_and_gets_old(self):
        write(self.root, self.P, self.NOTE)
        self.refused("stale", self.m.patch_note, self.P, core.sha256(self.NOTE), {"append": {"Log": "x"}})
        sha = self.sha(self.P)
        self.clock.t += 5 * 3600
        self.assertNotIn("merged", self.m.patch_note(self.P, sha, {"append": {"Log": "x"}}))      # old, but the note is the same
        sha = self.sha(self.P)
        self.clock.t += 5 * 3600
        write(self.root, self.P, self.NOTE)
        self.refused("stale", self.m.patch_note, self.P, sha, {"append": {"Log": "y"}})

    def test_a_note_made_private_after_the_read_gives_nothing(self):
        for text in (f"---\nno_ai: true\n---\n## {CANARY}\n", f"## {CANARY}\n{SECRET}\n"):
            write(self.root, self.P, self.NOTE)
            sha = self.sha(self.P)
            write(self.root, self.P, text)
            with self.assertRaises(core.Refused) as cm:
                self.m.patch_note(self.P, sha, {"append": {"No": "y"}})
            self.assertNotIn(CANARY, cm.exception.message)

    def test_windows_line_ends_stay(self):
        text = self.patched({"append": {"Next steps": "- b\r\n- c"}, "frontmatter": {"type": "z"}}, self.NOTE.replace("\n", "\r\n"))
        self.assertTrue(text.endswith("- a\r\n- b\r\n- c\r\n"))
        self.assertNotIn("\n", text.replace("\r\n", ""))
        self.assertIn("type: z\r\n", text)

    def test_property_values_come_back_the_same(self):
        values = {"a": "[[X]]", "b": "a: b", "c": "#tag", "d": "yes", "e": "null", "f": " x", "g": "", "h": "10:30", "i": "42", "j": "0x1F", "k": "1e3",
                  "l": "1_000", "m": "2026-13-45", "n": 'say "hi" \\ ', "o": "- dash", "p": 3, "q": 1.5, "r": True, "s": ["[[A]]", "b: c", 1],
                  "t": [], "u": "Buy milk", "w": "~", "x1": "=", "z": "é ✅", "nan": ".nan", "oct": "0755", "sex": "1:30"}
        text = self.patched({"frontmatter": values}, "---\nother: keep\ntags:\n  - a\n---\nbody\n")
        self.assertEqual(yaml.safe_load(text.split("---\n")[1]), {"other": "keep", "tags": ["a"], **values})
        self.assertTrue(text.endswith("---\nbody\n"))
        self.assertIn("due: 2026-12-09\n", self.patched({"frontmatter": {"due": "2026-12-09"}}))
        self.assertIn("tags: [c]\n---", self.patched({"frontmatter": {"tags": ["c"]}}, "---\ntags:\n  - a\n  - b\n---\n"))

    def test_property_values_that_are_refused(self):
        for bad in ("a\nb", "a\tb", "a\x85b", "a\u2028b", "a\x7fb", float("nan"), float("inf"), {"a": 1}, [["x"]], None):
            self.refuses("bad_args", {"frontmatter": {"k": bad}})
        for name in ("bad key", "true", "", "1x", "k:"):
            self.refuses("bad_args", {"frontmatter": {name: "v"}})
        self.refuses("bad_args", {"frontmatter": {"k": "v"}}, "no block\n")


class SetProperties(Base):
    def lp(self, *changes, **where):
        return self.m.set_properties(list(changes), **(where or {"path": TASK}))

    def test_change_and_report(self):
        r = self.lp(ch("status", "set", "done"), ch("due", "set", "2026-12-11"), ch("tags", "add", "c"), ch("tags", "remove", "a"))
        self.assertEqual(r["changes"], {"status": {"old": "open", "new": "done"}, "due": {"old": "2026-12-10", "new": "2026-12-11"},
                                        "tags": {"old": ["a", "b"], "new": ["b", "c"]}})
        self.assertEqual(self.text(TASK), "---\nstatus: done\npriority: high\ndue: 2026-12-11\ndateModified: 2026-12-09\ntags: [b, c]\n---\nBody\n")
        self.assertEqual(self.lp(ch("status", "set", "done")), {"path": TASK, "changed": False, "changes": {}, "undo": ""})
        self.lp(ch("priority", "remove", "high"))
        self.assertIsNone(properties(self.text(TASK))["priority"])

    def test_by_day(self):
        self.lp(ch("energy", "set", 6), day="2026-12-09")
        self.assertIn("energy: 6\n", self.text(DAILY))
        self.refused("bad_args", self.lp, ch("energy", "set", 6), day="2026-12-09", path=TASK)
        self.refused("not_found", self.lp, ch("energy", "set", 6), day="2026-12-01")
        self.save(daily={})
        self.refused("bad_args", self.lp, ch("energy", "set", 6), day="2026-12-09")

    def test_refused_and_nothing_written(self):
        before = self.text(TASK)
        for reason, change in (("no_property", ch("stauts", "set", "x")), ("bad_args", ch("status", "set", ["a"])), ("bad_args", ch("status", "set", 1)),
                               ("bad_args", ch("due", "set", "soon")), ("bad_args", ch("tags", "add", ["x"])), ("bad_args", ch("status", "add", "x")),
                               ("bad_args", ch("status", "set", "a\nb")), ("secret", ch("status", "set", SECRET)), ("bad_args", ch("status", "bump", 1)),
                               ("bad_args", {"property": "status"}), ("bad_args", ch("status", "set", {"a": 1}))):
            with self.subTest(change):
                self.refused(reason, self.lp, ch("tags", "add", "ok"), change)
                self.assertEqual(self.text(TASK), before)
        self.assertIn("status", self.refused("no_property", self.lp, ch("stauts", "set", "x")))
        self.refused("locked_property", self.lp, ch("sleep_score", "set", 9), path=DAILY)
        self.refused("locked_property", self.lp, ch("Date", "set", "2026-01-01"), path=DAILY)
        write(self.root, "Projects/S.md", f"---\nx: 0\ny: {SECRET}\n---\n")
        self.refused("secret", self.lp, ch("x", "set", 1), path="Projects/S.md")

    def test_the_date_of_the_change_keeps_its_kind(self):
        for old, new in {"2026-12-01T08:00:00+05:30": "2026-12-09T15:30:00+05:30", "2026-12-01T08:00:00": "2026-12-09T18:00:00",
                         "2026-12-01": "2026-12-09", '"2026-12-01"': '"2026-12-09"'}.items():
            write(self.root, TASK, f"---\nstatus: a\ndateModified: {old}\n---\n")
            self.lp(ch("status", "set", "b"))
            got, want = properties(self.text(TASK))["dateModified"], yaml.safe_load(new)
            self.assertEqual((type(got), str(got)), (type(want), str(want)))

    def test_the_body_stays_byte_for_byte(self):
        for text in ("---\r\nstatus: a\r\n---\r\nline\r\n\r\n  trailing  \r\nno newline", "---\nstatus: a\n--- \n\n \t\u00fc  \nno newline"):
            write(self.root, TASK, text)
            self.lp(ch("status", "set", "b"))
            end = "\r\n" if "\r" in text else "\n"
            self.assertEqual(self.text(TASK).split(end, 3)[3], text.split(end, 3)[3])

    def test_a_block_that_cannot_be_changed_safely(self):
        for head in ("status: a\nstatus: b", "status: &x a\ny: *x", "status: [", "{status: a}"):
            write(self.root, TASK, f"---\n{head}\n---\n")
            with self.subTest(head):
                self.refused("bad_args", self.lp, ch("status", "set", "c"))


class AnotherVault(Base):
    """Other folder names, plain headings, another time zone, no templates, and the defaults for the rest."""

    def notes(self):
        super().notes()
        shutil.rmtree(self.root) if hasattr(self, "m") else None
        write(self.root, "journal/2026-12-09.md", "Woke up early.\n")
        write(self.root, "work/plan.md", "Plan\n====\n\ntext\n")
        write(self.root, "private/diary.md", CANARY)
        write(self.root, "todo/call.md", "---\nstate: next\nwhen: 2026-12-10\n---\n")

    def setUp(self):
        super().setUp()
        self.settings = {"policy_version": 1, "vault": {"folder": str(self.root), "state_folder": str(self.state), "timezone": "America/New_York"},
                         "access": {"default": "write", "folders": {"none": ["private"]}, "property": "robots"}, "write": {"enabled": True},
                         "actions": {"create_note": "allow", "patch_note": "allow", "set_properties": "allow"},
                         "daily": {"path": "journal/{YYYY-MM-DD}.md"}, "capture": {"note": "inbox.md"},
                         "tasks": {"folder": "todo", "status_property": "state", "open_statuses": ["next"], "show": ["when"]}}
        self.notes()
        write(self.root, "inbox.md", "")
        self.save()
        shutil.rmtree(self.state, ignore_errors=True)
        self.start()

    def test_a_day_of_use(self):
        self.m.daily_log("Had tea.")
        self.assertEqual(self.text("journal/2026-12-09.md"), "Woke up early.\n\nHad tea.\n")
        self.m.capture("milk")
        self.assertEqual(self.text("inbox.md"), "- 2026-12-09 05:00 milk\n")
        self.assertEqual(self.m.tasks()["tasks"], [{"path": "todo/call.md", "title": "call", "state": "next", "when": "2026-12-10"}])
        self.m.set_properties([ch("state", "set", "done")], path="todo/call.md")
        self.m.patch_note("work/plan.md", self.sha("work/plan.md"), {"replace": [{"old_text": "text", "new_text": "new text"}]})
        self.m.create_note("ideas/one.md", "x\n")
        self.refused("no_access", self.m.read_note, "private/diary.md")
        write(self.root, "work/r.md", "---\nrobots: none\n---\n")
        self.refused("no_access", self.m.read_note, "work/r.md")
