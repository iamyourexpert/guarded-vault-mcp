"""Through the real command and the real MCP client, as an app would start it."""

import asyncio
import contextlib
import io
import json
import os
import sys
import unittest
from pathlib import Path

import yaml
from helpers import CANARY, Base, write

from guarded_vault_mcp.cli import main
from guarded_vault_mcp.policy import ENV

SRC = str(Path(__file__).resolve().parents[1] / "src")


class Check(Base):
    def run_check(self, *args, policy=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["check", "--policy", str(policy or self.tmp / "policy.yaml"), *args])
        return code, out.getvalue() + err.getvalue()

    def test_what_the_agent_may_do(self):
        code, text = self.run_check()
        self.assertEqual(code, 0, text)
        for name, level in {"Agent/": "read and write", "Areas/": "read only", "Clients/": "no access", "Projects/Secret plan": "no access",
                            "anything else": "read only"}.items():
            self.assertRegex(text, rf"(?m)^  {name} +{level}$")
        self.assertRegex(text, r"create_note +offered")
        self.assertNotIn(CANARY, text)

    def test_writes_off_shows_no_write(self):
        self.save(write__enabled=False)
        text = self.run_check()[1]
        self.assertNotIn("read and write", text)
        self.assertRegex(text, r"create_note +not offered: write.enabled is off")
        self.assertIn("read only (write.enabled is off)", self.run_check("--note", "Agent/Notes.md")[1])

    def test_a_tool_without_a_place_to_write_is_not_offered(self):
        self.save(access__folders={"write": ["Agent/"], "none": ["Clients/"]})
        text = self.run_check()[1]
        self.assertRegex(text, r"daily_log +not offered: the agent may not write Daily/")
        self.assertRegex(text, r"capture +not offered: the agent may not write Inbox/Capture.md")
        self.assertRegex(text, r"create_note +offered")

    def test_which_tools_ask(self):
        self.assertNotIn("asks you", self.run_check()[1])
        self.save(actions={"capture": "block"})
        text = self.run_check()[1]
        self.assertRegex(text, r"patch_note +offered, asks you first")
        self.assertRegex(text, r"read_note +offered\n")
        self.assertRegex(text, r"capture +not offered: actions.capture is block")
        self.assertIn("needs an app that can show its question", text)

    def test_one_note(self):
        write(self.root, "Projects/P.md", "---\nai_access: read\n---\n")
        for rel, answer in {"Agent/Notes.md": "read and write (access.folders, Agent)", "Clients/Acme.md": "no access (access.folders, Clients)",
                            "Projects/P.md": "read only (the property ai_access in the note)", "Areas/None.md": "read only (access.default). There is"}.items():
            self.assertIn(f"{rel}: {answer}", self.run_check("--note", rel)[1])
        self.assertEqual(self.run_check("--note", "../x.md")[0], 2)

    def test_risky_values_and_lines_without_effect(self):
        self.assertNotIn("Good to know", self.run_check()[1])
        self.save(access__default="write", secrets={"groups": [], "password_word": "off"}, web_caution={"enabled": False},
                  undo={"method": "off"}, limits={"writes_per_hour": "none"})
        self.settings["access"]["folders"]["none"].append("Diary.md")
        self.save()
        text = self.run_check()[1]
        for name in ("access.default:", "secrets.groups:", "secrets.password_word:", "web_caution.enabled:", "undo.method:",
                     "limits.writes_per_hour:", "no note Diary.md"):
            self.assertIn(name, text)

    def test_text_from_the_web(self):
        self.assertIn("If your agent can search the web, set web_caution.always to on", self.run_check()[1])
        for settings in ({"always": True}, None):                           # it is the default
            self.settings["web_caution"] = settings or {}
            (self.tmp / "policy.yaml").write_text(yaml.safe_dump({k: v for k, v in self.settings.items() if v}), encoding="utf-8")
            self.assertIn("The server is always careful", self.run_check()[1])
        self.save(web_caution={"always": True, "enabled": False})
        text = self.run_check()[1]
        self.assertIn("web_caution.always: has no effect", text)
        self.assertNotIn("always careful", text)

    def test_a_renamed_private_folder(self):
        os.rename(self.root / "Clients", self.root / "Customers")
        code, text = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("gone or holds no notes: Clients", text)
        self.assertIn("New folders: customers", text)
        self.assertRegex(text, r"(?m)^  Customers/ +no access$")
        self.assertEqual(self.run_check()[0], 1)                            # a check alone confirms nothing
        self.assertEqual(self.run_check("--confirm-folders")[0], 1)
        self.assertRegex(self.run_check()[1], r"(?m)^  Customers/ +read only$")     # the owner said that it is fine

    def test_wrong_settings(self):
        for text in ("a: [", "x: 1\n"):
            (self.tmp / "bad.yaml").write_text(text, encoding="utf-8")
            self.assertEqual(self.run_check(policy=self.tmp / "bad.yaml")[0], 2)
        self.assertEqual(self.run_check(policy=self.tmp / "none.yaml")[0], 2)


class RealClient(Base):
    def session(self, use):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def go():
            env = {**os.environ, "PYTHONPATH": SRC, ENV: str(self.tmp / "policy.yaml")}
            server = StdioServerParameters(command=sys.executable, args=["-m", "guarded_vault_mcp", "serve"], env=env)
            async with stdio_client(server) as (r, w), ClientSession(r, w) as s:
                await s.initialize()
                return await use(s)
        return asyncio.run(asyncio.wait_for(go(), 60))

    def test_tools_and_calls(self):
        async def use(s):
            tools = {t.name: t for t in (await s.list_tools()).tools}
            self.assertEqual(len(tools), 10)
            self.assertTrue(tools["read_note"].annotations.read_only_hint)
            self.assertTrue(tools["patch_note"].annotations.destructive_hint)
            self.assertFalse(tools["patch_note"].annotations.read_only_hint)
            ok = await s.call_tool("read_note", {"path": "Projects/Alpha.md"})
            self.assertFalse(ok.is_error)
            sha = json.loads(ok.content[0].text)["sha256"]
            done = await s.call_tool("patch_note", {"path": "Projects/Alpha.md", "base_sha256": sha, "patch": {"append": {"Alpha": "é ✅ more"}}})
            self.assertFalse(done.is_error, done)
            for path in ("Clients/Acme.md", "Areas/Creds.md"):
                no = await s.call_tool("read_note", {"path": path})
                self.assertTrue(no.is_error)
                self.assertIn("Refused:", no.content[0].text)
                self.assertNotIn(CANARY, no.content[0].text)
        self.session(use)
        self.assertIn("é ✅ more", self.text("Projects/Alpha.md"))
        self.assertIn("audit.jsonl", os.listdir(self.state))

    def test_only_tools_that_the_settings_allow(self):
        self.save(write__enabled=False, tasks={})

        async def use(s):
            return {t.name for t in (await s.list_tools()).tools}
        self.assertEqual(self.session(use), {"read_note", "daily_note", "search", "recent"})


if __name__ == "__main__":
    unittest.main()
