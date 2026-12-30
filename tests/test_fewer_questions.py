"""What goes on without a question by default: the agent's own folder, and today's log. And a new daily note."""

import unittest
from datetime import date, datetime

import test_app
from helpers import CANARY, DAILY, SECRET, Base, write
from test_approval import AppBase

from guarded_vault_mcp import daily_template
from guarded_vault_mcp.policy import ACTIONS, OPTIONS

LOG = "## 📝 Log"


class Real(Base):
    """The defaults of the product for questions and for the web caution."""
    OPTIONS = {"actions": {}, "approval": {"no_question_in": list(OPTIONS["approval.no_question_in"][0])},
               "web_caution": {"always": True, "still_allowed_tools": list(OPTIONS["web_caution.still_allowed_tools"][0])}}


class OwnFolder(Real):
    A = "Agent/Notes.md"

    def test_no_question_but_the_mark(self):
        self.assertEqual(ACTIONS["create_note"], "ask")
        self.assertEqual(self.m.create_note("Agent/New.md", "x\n")["marked"], "from-web")
        self.assertEqual(self.m.patch_note(self.A, self.sha(self.A), {"append": {"Agent notes": "x"}})["marked"], "from-web")
        write(self.root, "Agent/P.md", "---\nstate: a\n---\n")
        self.m.set_properties([{"property": "state", "op": "set", "value": "two words"}], path="Agent/P.md")
        self.assertIn("from-web: true", self.text("Agent/P.md"))

    def test_only_there(self):
        self.save(access={"default": "write"})
        for path in ("Projects/x.md", "Projects/Agent/x.md", "Agents/x.md", "Agent/../Projects/x.md"):
            with self.subTest(path), self.assertRaises(Exception) as e:
                self.m.create_note(path, "x")
            self.assertIn(e.exception.reason, ("needs_approval", "bad_path"))

    def test_the_level_still_counts(self):
        self.settings["access"]["folders"]["write"].remove("Agent/")
        self.save()
        self.refused("read_only", self.m.create_note, "Agent/x.md", "x")

    def test_after_a_web_note_and_without_the_option(self):
        self.m.read_note("Clippings/Article.md")
        self.assertEqual(self.m.create_note("Agent/New.md", "x\n")["marked"], "from-web")
        self.save(approval={"no_question_in": []})
        self.refused("needs_approval", self.m.create_note, "Agent/New2.md", "x")
        self.save(approval={"no_question_in": ["Agent/"]}, web_caution={"always": True, "still_allowed": []})
        self.refused("needs_approval", self.m.create_note, "Agent/New2.md", "x")

    def test_block_wins(self):
        self.save(actions={"create_note": "block"})
        self.refused("tool_off", self.m.create_note, "Agent/x.md", "x")


class Log(Real):
    def test_no_question_but_the_mark(self):
        for _ in range(2):
            self.assertEqual(self.m.daily_log("- 10:00 walk")["marked"], "from-web")
            self.m.read_note("Clippings/Article.md")            # also after a web note
        self.assertIn("- 08:00 up\n- 10:00 walk #from-web\n", self.text(DAILY))
        self.assertNotIn("from-web: true", self.text(DAILY))

    def test_the_owner_can_be_asked(self):
        self.save(web_caution={"always": True, "still_allowed_tools": []})
        for call in (self.m.daily_log, self.m.capture):
            self.refused("needs_approval", call, "x")
        self.save(web_caution={"always": True, "still_allowed_tools": [], "still_allowed": [], "other_writes": "refuse"})
        self.assertIn("nothing can be changed", self.refused("web_caution", self.m.capture, "x"))
        self.save(actions={"daily_log": "ask"}, web_caution={"always": True, "still_allowed_tools": ["daily_log"]})
        self.assertNotIn("marked", self.m.do("daily_log", {"text": "x"}, self.m.plan("daily_log", {"text": "x"}).code))

    def test_where_the_mark_goes(self):
        tag = "#from-web"
        for text, seen in {"- a\n- b": f"- a\n- b {tag}", "a %%b": f"{tag} a %%b", "- a <!-- b": f"{tag}\n\n- a <!-- b", "```\nx\n```": f"{tag}\n\n```\nx\n```",
                           "a\n    b": f"{tag}\n\na\n    b", "| a |": f"{tag}\n\n| a |", "a `b`": f"{tag} a `b`", "a\n---": f"{tag}\n\na\n---",
                           "a\n[x]: y": f"{tag}\n\na\n[x]: y", "a\\": f"{tag} a\\", "# a": f"# a {tag}"}.items():
            with self.subTest(text):
                self.assertEqual(self.m._tagged(text), seen)
        self.m.capture("milk %%")
        self.assertIn("] #from-web milk %% #new\n", self.text("Inbox/Capture.md"))
        self.assertTrue(self.m._is_web("Inbox/Capture.md", self.text("Inbox/Capture.md")))


class NewDay(Real):
    T = "Templates/Day.md"
    TEXT = ("---\ndate: <% tp.date.now(\"YYYY-MM-DD\", 0, tp.file.title, \"YYYY-MM-DD\") %>\nenergy:\n---\n# {{title}}, {{date:dddd D MMMM}}\n\n"
            f"```dataviewjs\ndv.list()\n```\n\n{LOG}\n\n## 💭 Reflection\n<% tp.file.cursor() %>\n")

    def setUp(self):
        super().setUp()
        (self.root / DAILY).unlink()

    def template(self, text=TEXT, **more):
        write(self.root, self.T, text)
        self.save(daily={**self.settings["daily"], "template": self.T, **more})

    def test_without_a_template(self):
        self.assertTrue(self.m.daily_log("- a")["changed"])
        self.assertEqual(self.text(DAILY), f"{LOG}\n\n- a #from-web\n")
        self.m.daily_log("- b")
        self.assertEqual(self.text(DAILY), f"{LOG}\n\n- a #from-web\n- b #from-web\n")
        self.clock.t += 40 * 86400                                      # a new year folder
        self.save(daily={**self.settings["daily"], "append_sections": []})
        self.m.daily_log("- c")
        self.assertEqual(self.text("Daily/2027/01/2027-01-18.md"), "- c #from-web\n")

    def test_from_the_template(self):
        self.template()
        self.m.daily_log("- a")
        self.assertEqual(self.text(DAILY), "---\ndate: 2026-12-09\nenergy:\n---\n# 2026-12-09, Wednesday 9 December\n\n```dataviewjs\ndv.list()\n```\n\n"
                                           f"{LOG}\n\n- a #from-web\n\n## 💭 Reflection\n\n")
        self.assertEqual(self.text(self.T), self.TEXT)

    def test_a_heading_that_the_template_does_not_have(self):
        self.template("# Day\n")
        self.m.daily_log("- a", "reflection")
        self.assertEqual(self.text(DAILY), "# Day\n\n## 💭 Reflection\n\n- a #from-web\n")

    def test_the_text_of_the_agent_is_still_checked(self):
        self.template()
        for reason, text in (("active_content:inline_js", "`$= 1`"), ("active_content:templater", "<% tp.date.now() %>"), ("secret", SECRET)):
            self.refused(reason, self.m.daily_log, text)
        self.assertFalse((self.root / DAILY).exists())

    def test_a_template_that_cannot_be_used_says_nothing_about_itself(self):
        for text in (f"# {CANARY}\n<%* 1 %>", f"<% {CANARY} %>", f"# {CANARY}\n<% tp.file.include('x') %>", "{{" + CANARY + "}}", "{{date:QQQ}}", f"# {CANARY}\n<% x"):
            with self.subTest(text):
                self.template(text)
                self.assertNotIn(CANARY, self.refused("no_template", self.m.daily_log, "x"))
        self.template(f"## {CANARY}\n\n{LOG}\n\n{LOG}\n\n{SECRET}\n")
        self.assertNotIn(CANARY, self.refused("heading_ambiguous", self.m.daily_log, "x"))
        (self.root / self.T).unlink()
        self.refused("no_template", self.m.daily_log, "x")
        self.assertFalse((self.root / DAILY).exists())

    def test_a_private_template_makes_no_open_note(self):
        self.template("---\nno_ai: true\n---\n")
        self.refused("no_template", self.m.daily_log, "x")
        self.assertFalse((self.root / DAILY).exists())

    def test_options(self):
        self.save(daily={**self.settings["daily"], "create_missing": False})
        self.refused("not_found", self.m.daily_log, "x")
        self.save(actions={"daily_log": "ask"}, daily={**self.settings["daily"], "create_missing": True})
        asked = self.m.plan("daily_log", {"text": "- a"})
        self.assertIn(f"create this note: ►{DAILY}◄.\nThe name comes from your settings", asked.text)
        self.assertTrue(asked.text.endswith(f"\n\nUnder ►{LOG}◄:\nADD ►- a◄."), asked.text)
        write(self.root, DAILY, f"{LOG}\n")                             # another device made it while the owner was reading
        self.refused("stale", self.m.do, "daily_log", {"text": "- a"}, asked.code)

    def test_the_limits_and_levels_count(self):
        self.save(limits={"writes_per_hour": 1})
        self.m.capture("x")
        self.refused("limit_hour", self.m.daily_log, "x")
        self.settings["access"]["folders"]["write"].remove("Daily/")
        self.save(limits={})
        self.refused("tool_off", self.m.daily_log, "x")


class Fill(unittest.TestCase):
    def test_formats(self):
        when = datetime(2027, 1, 3, 7, 5)
        for pattern, seen in {"YYYY-MM-DD": "2027-01-03", "[W]WW GGGG": "W53 2026", "ddd Do MMM YY": "Sun 3rd Jan 27", "dddd, D MMMM": "Sunday, 3 January",
                              "H:mm HH": "7:05 07", "[Day] D/M": "Day 3/1"}.items():
            self.assertEqual(daily_template.show(when, pattern), seen)
        for pattern in ("QQ", "x", "YYYY-MM-DDTHH"):
            with self.assertRaises(ValueError):
                daily_template.show(when, pattern)

    def test_commands(self):
        def fill(text):
            return daily_template.fill(text, date(2026, 12, 31), "2026-12-31", datetime(2026, 12, 31, 9, 30))
        for text, seen in {"{{date}} {{time}} {{ Title }}": "2026-12-31 09:30 2026-12-31", "<% tp.date.now() %>": "2026-12-31",
                           "<% tp.date.now('YYYY', 1) %>": "2027", "<% tp.date.tomorrow('DD') %>": "01", "<% tp.date.yesterday() %>": "2026-12-30",
                           "[[<% tp.date.now(\"YYYY-MM-DD\", -1, tp.file.title, \"YYYY-MM-DD\") %>]]": "[[2026-12-30]]"}.items():
            with self.subTest(text):
                self.assertEqual(fill(text), seen)
        for text in ("<% tp.date.tomorrow('DD', 1) %>", "<%* tR += 1 %>", "<%+ tp.file.title %>", "<% tp.date.now(x) %>", "<% tp.date.now('YYYY', 99999) %>",
                     "<% a", "{{x}}"):
            with self.subTest(text), self.assertRaises(ValueError):
                fill(text)


class Report(Base):
    run_check = test_app.Check.run_check

    def test_check_says_it(self):
        self.save(approval={"no_question_in": ["Agent/", "Areas/"]}, actions={})
        self.assertIn("In Agent/ the agent creates and changes notes without a question", self.run_check()[1])
        write(self.root, "Templates/Day.md", "<%* x %>")
        self.save(daily={**self.settings["daily"], "template": "Templates/Day.md"})
        self.assertIn("only Templater can run: <%* x %>", self.run_check()[1])


class InAnApp(AppBase):
    OPTIONS = Real.OPTIONS

    def test_a_new_user_with_an_app_that_cannot_ask(self):
        (self.root / DAILY).unlink()

        async def use(c):
            tools = {t.name: t.description for t in (await c.list_tools()).tools}
            self.assertIn("except in Agent/", tools["create_note"])
            return [(await c.call_tool(name, args)).is_error for name, args in (
                ("capture", {"text": "x"}), ("daily_log", {"text": "x"}), ("create_note", {"path": "Agent/x.md", "content": "x"}),
                ("create_note", {"path": "Projects/x.md", "content": "x"}))]
        for mode in self.MODES:
            with self.subTest(mode):
                (self.root / "Agent/x.md").unlink(missing_ok=True)
                self.assertEqual(self.with_app(use, None, mode), [False, False, False, True])


class NewInbox(Real):
    def test_the_first_line_makes_the_note(self):
        for section, seen in {"": r"^- \[.*\] milk #new #from-web\n$", "New": r"^## New\n\n- \[.*\] milk #new #from-web\n$"}.items():
            (self.root / "Inbox/Capture.md").unlink()
            self.save(capture={**self.settings["capture"], "section": section})
            self.m.capture("milk")
            self.assertRegex(self.text("Inbox/Capture.md"), seen)
        self.save(capture={"note": "Inbox/New/Lines.md"}, actions={"capture": "ask"})
        self.assertIn("wants to create this note: ►Inbox/New/Lines.md◄.\nThe name comes from your settings", self.m.plan("capture", {"text": "a"}).text)
        self.assertFalse((self.root / "Inbox/New").exists())
