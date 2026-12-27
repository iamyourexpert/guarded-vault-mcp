"""The server's own window, for an app that cannot show a question."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from helpers import Base

from guarded_vault_mcp import server, window
from guarded_vault_mcp.question import change, to_write

ALPHA = "Projects/Alpha.md"


class InAnApp(Base):
    OPTIONS = {"actions": {}, "approval": {"window": True}}
    MODES = ("legacy", "2026-07-28")

    def call(self, tool, args, said, mode, app_asks=None, possible=True):
        """The result, and the questions in the window and in the app."""
        from mcp.client.client import Client
        from mcp.types import ElicitResult
        shown, in_app = [], []

        def ask(text):
            shown.append(text)
            return said() if callable(said) else said

        async def on_question(ctx, params):
            in_app.append(params.message)
            return ElicitResult(action=app_asks, content={})

        async def go():
            async with Client(server.build(self.m), mode=mode, elicitation_callback=on_question if app_asks else None) as c:
                return await c.call_tool(tool, args)
        with mock.patch.object(window, "ask", ask), mock.patch.object(window, "possible", lambda: possible):
            return asyncio.run(asyncio.wait_for(go(), 30)), shown, in_app

    def edit(self, text="Buy fish"):
        self.m.read_note(ALPHA)
        return {"path": ALPHA, "base_sha256": self.sha(ALPHA), "patch": {"append": {"Alpha": text}}}

    def test_the_answers(self):
        for mode in self.MODES:
            for said, words in {"no": "the owner said no", "none": "did not answer", None: "cannot show the question", "yes": '"changed"'}.items():
                before = self.text(ALPHA)
                with self.subTest(mode, said=said):
                    result, shown, _ = self.call("patch_note", self.edit(f"Buy {mode}"), said, mode)
                    self.assertIn(words, result.content[0].text)
                    self.assertEqual((result.is_error, self.text(ALPHA) != before), (said != "yes", said == "yes"))
                    self.assertEqual(len(shown), 1)
                    self.assertIn(f"ADD ►Buy {mode}◄", shown[0])
        self.assertEqual([x.get("reason") for x in self.log() if x["decision"] == "refused"], ["declined", "no_answer", "cannot_ask"] * 2)

    def test_when_there_is_no_window(self):
        for mode in self.MODES:
            with self.subTest(mode):
                result, shown, in_app = self.call("patch_note", self.edit(mode), "no", mode, app_asks="accept")
                self.assertEqual((result.is_error, shown, len(in_app)), (False, [], 1))             # the app can ask
                result, shown, _ = self.call("patch_note", self.edit("x"), "yes", mode, possible=False)
                self.assertEqual((result.is_error, shown), (True, []))
                result, shown, _ = self.call("create_note", {"path": "Areas/x.md", "content": "x"}, "yes", mode)
                self.assertEqual((result.is_error, shown), (True, []))                              # refused by the rules
                result, shown, _ = self.call("read_note", {"path": ALPHA}, "no", mode)
                self.assertEqual((result.is_error, shown), (False, []))                             # allowed by the rules
                self.save(approval={"window": False})
                self.m.read_note(ALPHA)
                result, shown, _ = self.call("patch_note", self.edit("x"), "yes", mode)
                self.assertEqual((result.is_error, shown), (True, []))
                self.save(approval={"window": True})

    def test_the_note_changes_while_the_window_is_open(self):
        def said():
            (self.root / ALPHA).write_text("# Alpha\n\nnever sell the old car\n", encoding="utf-8")
            return "yes"
        for mode in self.MODES:
            (self.root / ALPHA).write_text("# Alpha\n\nold\n", encoding="utf-8")
            result, _, _ = self.call("patch_note", {**self.edit(), "patch": {"replace": [{"old_text": "old", "new_text": "new"}]}}, said, mode)
            self.assertIn("changed while the owner was asked", result.content[0].text)
            self.assertEqual(self.text(ALPHA), "# Alpha\n\nnever sell the old car\n")

    def test_a_large_change(self):
        """The window shows less than an app. What the owner did not see keeps the mark for text from the web."""
        self.save(web_caution={"always": True})
        for size, whole in ((40, True), (400, False)):
            result, shown, _ = self.call("create_note", {"path": f"Projects/{size}.md", "content": "word " * size}, "yes", "legacy")
            self.assertFalse(result.is_error, result)
            self.assertEqual("ONLY A PART IS SHOWN" in shown[0], not whole)
            self.assertLess(len(shown[0]), 1700)
            self.assertEqual("marked" in json.loads(result.content[0].text), not whole)


class Shape(unittest.TestCase):
    def test_it_fits_on_a_small_screen(self):
        for old, new in (("", "a\n" * 900), ("a\n\n" * 200, "b\n\n" * 200), ("x\ny\n" * 90, "x\nz\n" * 90), ("", "one\ntwo")):
            text = window.layout(to_write("patch_note", "x.md", change(old, new), window.ROOM, web="read").text)
            self.assertLessEqual(text.count("\n"), 17)
            self.assertLess(len(text), 1800)
        self.assertIn("ADD ►one ¶ two◄.", text)

    def test_the_text_is_never_a_part_of_the_script(self):
        text = 'x" & (do shell script "id") & "'
        for out, answer in {b"yes\n": "yes", b"no\n": "no", b"none\n": "none", b"": None, b"yes, no": None}.items():
            with mock.patch.object(window.sys, "platform", "darwin"), mock.patch.object(
                    window.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, out, b"")) as run:
                self.assertEqual(window.ask(text), answer)
            command = run.call_args[0][0]
            self.assertEqual(command[:3], ["/usr/bin/osascript", "-e", window._MAC])
            self.assertTrue(command[3].startswith(text))
        for error in (OSError(), subprocess.TimeoutExpired("x", 1)):
            with mock.patch.object(window.sys, "platform", "darwin"), mock.patch.object(window.subprocess, "run", side_effect=error):
                self.assertIsNone(window.ask("x"))
        with mock.patch.object(window.sys, "platform", "linux"):
            self.assertIsNone(window.ask("x"))

    def test_one_window_at_a_time(self):
        now, most = [], []

        def show(text, seconds):
            now.append(1)
            most.append(len(now))
            time.sleep(0.02)
            now.pop()
            return "no"
        with mock.patch.object(window.sys, "platform", "darwin"), mock.patch.object(window, "_mac", show):
            threads = [threading.Thread(target=window.ask, args=("x",)) for _ in range(5)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(most, [1] * 5)


@unittest.skipUnless(os.environ.get("GITHUB_ACTIONS") and window.possible(), "opens a real window")
class RealWindow(unittest.TestCase):
    def test_it_opens_and_closes_by_itself(self):
        start = time.monotonic()
        self.assertEqual(window.ask("A test: ►é 東京 👩‍💻 \"quotes\" \\ ¶ $HOME %PATH%◄. " + "word " * 200, 3), "none")
        self.assertGreater(time.monotonic() - start, 2)

    @unittest.skipUnless(sys.platform == "darwin", "for a Mac")
    def test_a_mac_passes_the_text_on_unchanged(self):
        text = "►é 東京 👩‍💻 \"quotes\" \\ ¶ $HOME◄\nnew line"
        run = subprocess.run(["/usr/bin/osascript", "-e", "on run argv\nreturn item 1 of argv\nend run", text], capture_output=True, env={}, timeout=20)
        self.assertEqual(run.stdout.decode().removesuffix("\n"), text)


if __name__ == "__main__":
    unittest.main()
