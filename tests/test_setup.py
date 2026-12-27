"""`setup` as an owner uses it: with typed answers, with options, and with the settings of Obsidian and of the apps."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from helpers import write

from guarded_vault_mcp import access, core, obsidian, setup
from guarded_vault_mcp.cli import main
from guarded_vault_mcp.policy import PolicyFile, parse

SRC = str(Path(__file__).resolve().parents[1] / "src")


class Fresh(unittest.TestCase):
    """A vault, an empty home folder, and no apps."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home, self.root = self.tmp / "home", self.tmp / "My notes"
        self.home.mkdir()
        env = {"HOME": self.home, "USERPROFILE": self.home, "APPDATA": self.home / "Roaming", "LOCALAPPDATA": self.home / "Local",
               "XDG_CONFIG_HOME": self.home / ".config", "XDG_STATE_HOME": self.home / ".state"}
        for patch in (mock.patch.dict(os.environ, {k: str(v) for k, v in env.items()}), mock.patch.object(setup.shutil, "which", return_value=None),
                      mock.patch.object(setup, "_will_vanish", return_value=False)):
            patch.start()
            self.addCleanup(patch.stop)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.home)
        for rel in ("Projects/Alpha.md", "Private/Diary.md", "Work/Clients/Acme.md", "Daily/2026-12-01.md", "00 Inbox/Old.md", "Templates/Day.md"):
            write(self.root, rel, "# x\n")
        (self.root / "Empty").mkdir()
        self.obsidian("daily-notes", {"folder": "Daily", "format": "YYYY-MM-DD", "template": "Templates/Day"})
        self.obsidian("templates", {"folder": "Templates"})
        self.file = self.tmp / "settings.yaml"

    def obsidian(self, name, data):
        write(self.root, f".obsidian/{name}.json", json.dumps(data))

    def run_setup(self, *options, answers=None):
        """(exit code, what is on the screen). Without answers, nobody types."""
        out, typed = io.StringIO(), iter(answers or [])

        def answer():
            try:
                return next(typed)
            except StopIteration:
                raise EOFError from None
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), mock.patch("builtins.input", answer):
            code = main(["setup", *options])
        self.assertEqual(list(typed), [], "answers that nobody asked for\n" + out.getvalue())
        return code, out.getvalue()

    def quick(self, *options):
        code, text = self.run_setup("--vault", str(self.root), "--policy", str(self.file), "--yes", *options)
        self.assertEqual(code, 0, text)
        self.text = text
        return parse(self.file.read_bytes())

    def untouched(self, code, text, wanted=1):
        self.assertEqual(code, wanted, text)
        self.assertFalse(self.file.exists() or (self.home / ".config").exists() or (self.home / "Roaming").exists(), text)

    def levels(self, p):
        view = access.view(p)
        return {rel: view.level(rel).name for rel in ("Projects/x.md", "Private/x.md", "Agent/x.md", "Daily/x.md", "00 Inbox/x.md", "Templates/x.md")}


class Questions(Fresh):
    ASK = ("--policy",)

    def ask(self, *answers, options=()):
        return self.run_setup("--policy", str(self.file), *options, answers=answers)

    def test_enter_for_everything(self):
        os.chdir(self.root / "Projects")                                # started in the vault
        code, text = self.ask("", "", "", "", "3", "")
        self.assertEqual(code, 0, text)
        p = PolicyFile(self.file)()
        self.assertEqual(self.levels(p), {"Projects/x.md": "read", "Private/x.md": "none", "Agent/x.md": "write", "Daily/x.md": "write",
                                          "00 Inbox/x.md": "write", "Templates/x.md": "read"})
        self.assertEqual((p["daily.path"], p["daily.template"], p["capture.note"], p["web_caution.always"], p["actions.patch_note"]),
                         ("Daily/{YYYY-MM-DD}.md", "Templates/Day.md", "00 Inbox/Capture.md", True, "ask"))
        self.assertEqual(p["vault.folder"].resolve(), self.root)
        # And the agent can start: capture and the daily log make their notes.
        vault = core.Vault(PolicyFile(self.file), emit=lambda line: None)
        vault.capture("milk")
        vault.daily_log("walk")
        vault.create_note("Agent/x.md", "x\n")
        self.assertRegex((self.root / "00 Inbox/Capture.md").read_text(), r"^- [-0-9]{10} [0-9:]{5} milk #from-web\n$")
        self.assertEqual((self.root / f"Daily/{date.today()}.md").read_text(), "# x\n\nwalk #from-web\n")

    def test_wrong_answers_are_asked_again(self):
        code, text = self.ask("/nowhere", f"'{self.root}'", "9", "Clients", "Nothing", "private, work/clients", "7", "x", "²", "2", "maybe", "n", "3", "y")
        self.assertEqual(code, 0, text)
        for said in ("There is no folder /nowhere", "There is no number 9", "Do you mean Work/Clients?", "There is no folder or note Nothing",
                     "Answer with a number from 1 to 4", "Answer y or n"):
            self.assertIn(said, text)
        p = parse(self.file.read_bytes())
        self.assertEqual({k: v[0] for k, v in p["access.folders"].items() if v[0] == "none"}, {"private": "none", "work/clients": "none"})
        self.assertEqual((p["access.default"], p["web_caution.always"]), ("write", False))

    def test_a_folder_that_looks_private_does_not_drop_out_unseen(self):
        number = str(sorted(["00 Inbox", "Daily", "Empty", "Private", "Projects", "Templates", "Work"]).index("Work") + 1)
        code, text = self.ask(str(self.root), number, "", f"{number}, Private", "", "", "3", "")
        self.assertEqual(code, 0, text)
        self.assertIn("The agent can then see Private. Is that right?", text)
        self.assertEqual([v[1] for v in parse(self.file.read_bytes())["access.folders"].values() if v[0] == "none"], ["Work", "Private"])
        code, text = self.ask(str(self.root), "none", "y", "", "", "3", "y")
        self.assertEqual(self.levels(parse(self.file.read_bytes()))["Private/x.md"], "read")

    def test_no_and_no_answer_change_nothing(self):
        self.untouched(*self.ask(str(self.root), "", "", "", "1", "n"))
        self.untouched(*self.ask(str(self.root), "", "", "", "1"))
        self.untouched(*self.ask())
        with mock.patch.object(setup.Talk, "choose", side_effect=KeyboardInterrupt):
            self.untouched(*self.ask(str(self.root), ""))

    def test_a_folder_that_is_not_a_vault(self):
        other = self.tmp / "other"
        write(other, "a.md", "x")
        code, text = self.ask(str(other), "", str(self.root), "", "", "", "3", "")
        self.assertEqual(code, 0, text)
        self.assertEqual(parse(self.file.read_bytes())["vault.folder"].resolve(), self.root)

    def test_the_vaults_that_obsidian_knows(self):
        listed = {"vaults": {"a": {"path": str(self.tmp / "gone"), "ts": 9}, "b": {"path": str(self.home), "ts": 1}, "c": {"path": str(self.root), "ts": 5}, "d": 3}}
        write(obsidian._app_folders()[0], "obsidian.json", json.dumps(listed))
        self.assertEqual(obsidian.vaults(), [self.root, self.home])
        self.assertEqual(self.ask("1", "", "", "", "3", "")[0], 0)
        for bad in ("", "[]", '{"vaults": 3}', "[" * 100000):
            write(obsidian._app_folders()[0], "obsidian.json", bad)
            self.assertEqual(obsidian.vaults(), [])

    def test_the_folder_of_the_agent_is_in_use(self):
        write(self.root, "agent/My clients.md", "x")
        code, text = self.ask(str(self.root), "", "", "Projects", "Private/AI", "Robot", "", "3", "")
        self.assertEqual(code, 0, text)
        self.assertIn("agent holds 1 note already. The agent could change them without a question", text)
        p = parse(self.file.read_bytes())
        self.assertEqual((p["approval.no_question_in"], p["web_caution.still_allowed"]), (("Robot",), ("Robot",)))
        self.assertEqual(access.view(p).level("agent/x.md").name, "read")
        self.assertEqual(self.ask(str(self.root), "", "", "same", "", "3", "y")[0], 0)
        self.assertEqual(access.view(parse(self.file.read_bytes())).level("agent/x.md").name, "write")

    def test_a_pasted_path(self):
        self.assertEqual(setup._folder(f'"{self.root}"'), self.root)
        if os.name != "nt":
            self.assertEqual(setup._folder(str(self.root).replace(" ", "\\ ")), self.root)
        for bad in ("", "\x00", "~nobody-here/x", "x" * 5000):
            with self.assertRaises(ValueError):
                setup._folder(bad)

    @unittest.skipIf(os.name == "nt", "such names do not exist there")
    def test_strange_names(self):
        for name in ("Plan: B", "a\x1b[2Jb", "x\ny"):
            write(self.root, f"{name}/a.md", "x")
        code, text = self.ask(str(self.root), "Plan: B", "", "", "", "3", "")
        self.assertEqual(code, 0, text)
        self.assertIn("The settings cannot hold the name 'Plan: B'", text)
        self.assertNotIn("\x1b", text)


class Options(Fresh):
    def test_without_a_screen(self):
        p = self.quick("--private", "Work/Clients", "--private", "private/diary.md", "--others", "closed", "--web", "no", "--agent-folder", "Bot/Notes")
        self.assertEqual({v[1]: v[0] for v in p["access.folders"].values()},
                         {"Work/Clients": "none", "Private/Diary.md": "none", "Bot/Notes": "write", "00 Inbox": "write", "Daily": "write"})
        self.assertEqual((p["access.default"], p["web_caution.always"], p["approval.no_question_in"]), ("none", False, ("Bot/Notes",)))
        self.assertIn('"mcpServers"', self.text)

    def test_the_answers_mean_what_they_say(self):
        for others, level in {"read": "read", "ask": "write", "closed": "none"}.items():
            with self.subTest(others):
                p = self.quick("--others", others, "--replace")
                self.assertEqual(self.levels(p), {"Projects/x.md": level, "Private/x.md": "none", "Agent/x.md": "write", "Daily/x.md": "write",
                                                  "00 Inbox/x.md": "write", "Templates/x.md": "none" if others == "closed" else "read"})
                self.assertTrue(p["write.enabled"])
        p = self.quick("--others", "look", "--replace")
        self.assertFalse(p["write.enabled"] or access.view(p).can_write_somewhere())
        self.assertTrue(all(core.tools(access.view(p))[t] for t in core.WRITE_TOOLS))

    def test_mistakes_change_nothing(self):
        base = ["--vault", str(self.root), "--policy", str(self.file), "--yes"]
        for wrong, said in ((["--private", "Privat"], "There is no folder or note Privat"), (["--private", "Empty"], "holds no notes yet"),
                            (["--private", "../x"], "cannot hold the name"), (["--agent-folder", "Private/x"], "is private"),
                            (["--agent-folder", "Templates"], "for templates"), (["--agent-folder", ".agent"], "starts with a dot"),
                            (["--vault", str(self.tmp / "nowhere")], "There is no folder"),
                            (["--policy", str(self.root / "s.yaml")], "must not be in the vault")):
            with self.subTest(wrong):
                code, text = self.run_setup(*base, *wrong)
                self.assertIn(said, text)
                self.untouched(code, text, 2)
        self.untouched(*self.run_setup("--yes"), 2)                     # no vault is known
        for wrong in (["--name", "a b"], ["--name", "--x"], ["--others", "all"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                main(["setup", *base, *wrong])

    def test_dry_run_prints_only_the_file(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(main(["setup", "--vault", str(self.root), "--yes", "--dry-run"]), 0)
        self.assertEqual(parse(out.getvalue().encode())["vault.folder"].resolve(), self.root)
        self.untouched(1, err.getvalue())

    def test_settings_that_exist(self):
        self.quick()
        self.file.write_text(self.file.read_text("utf-8") + "# mine\n", "utf-8")
        code, text = self.run_setup("--vault", str(self.root), "--policy", str(self.file), "--yes")
        self.assertEqual((code, "# mine" in self.file.read_text("utf-8")), (2, True), text)
        # The suggested answer keeps the old settings.
        self.run_setup("--vault", str(self.root), "--policy", str(self.file), answers=["", "", "", "3", ""])
        self.assertIn("# mine", self.file.read_text("utf-8"))
        self.quick("--replace")
        self.assertNotIn("# mine", self.file.read_text("utf-8"))
        old, = self.tmp.glob("settings.yaml.*.old")
        self.assertIn("# mine", old.read_text("utf-8"))
        if os.name != "nt":
            self.assertEqual([oct(f.stat().st_mode & 0o777) for f in (self.file, old)], ["0o600"] * 2)

    def test_two_vaults_with_the_same_name(self):
        other = self.tmp / "b/My notes"
        shutil.copytree(self.root, other)
        for vault in (self.root, other, self.root):
            code, text = self.run_setup("--vault", str(vault), "--yes", "--replace")
            self.assertEqual(code, 0, text)
        files = sorted(setup._config_folder().glob("*.yaml"))
        self.assertEqual([f.name for f in files], ["my-notes-2.yaml", "my-notes.yaml"])
        self.assertEqual([parse(f.read_bytes())["vault.folder"].resolve() for f in files], [other, self.root])

    def test_every_value_lands_and_the_explanations_stay(self):
        text = setup.fill_in({"vault.folder": 'C:/a "b" # c: d', "access.folders.read": ["ü/", "- x"], "web_caution.always": False, "tasks.folder": "T/"})
        self.assertIn('  folder: "C:/a \\"b\\" # c: d"\n', text)
        self.assertIn('    read: ["ü/", "- x"]\n', text)
        self.assertRegex(text, r"\n  always: off +# can your agent")
        self.assertIn('\n  folder: "T/"\n', text)
        with self.assertRaises(KeyError):
            setup.fill_in({"web_caution.nothing": 1})

    @unittest.skipIf(os.name == "nt", "a $ is a usual sign there")
    def test_a_vault_that_the_settings_cannot_name(self):
        os.environ["HOMEX"] = "elsewhere"
        self.addCleanup(os.environ.pop, "HOMEX")
        odd = self.tmp / "$HOMEX"
        write(odd, "a.md", "x")
        self.untouched(*self.run_setup("--vault", str(odd), "--policy", str(self.file), "--yes"), 2)
        (self.tmp / "elsewhere").mkdir()                                # the settings would mean another folder
        self.untouched(*self.run_setup("--vault", str(odd), "--policy", str(self.file), "--yes"), 2)

    def test_dry_run_into_a_file(self):
        write(self.root, "Privé 🌙/a.md", "x")
        run = subprocess.run([sys.executable, "-m", "guarded_vault_mcp", "setup", "--vault", str(self.root), "--yes", "--dry-run", "--private", "privé 🌙"],
                             capture_output=True, env={**os.environ, "PYTHONPATH": SRC, "PYTHONIOENCODING": "cp1252"}, timeout=60)
        self.assertEqual([v[1] for v in parse(run.stdout)["access.folders"].values() if v[0] == "none"], ["Privé 🌙"], run.stderr)

    def test_two_vaults_and_nobody_to_ask(self):
        with mock.patch.object(obsidian, "vaults", return_value=[self.root, self.home]):
            self.untouched(*self.run_setup("--yes"), 2)


class FromObsidian(Fresh):
    def test_date_formats(self):
        for folder, pattern, path in (("", "", "{YYYY-MM-DD}.md"), ("/D/", "YYYY/MM/YYYY-MM-DD", "D/{YYYY}/{MM}/{YYYY-MM-DD}.md"),
                                      ("D", "[Day] YYYY.MM.DD", "D/Day {YYYY}.{MM}.{DD}.md"), ("D", "YYYYMMDD", None)):
            if path:
                self.assertEqual(obsidian.date_path(folder, pattern), path)
        for pattern in ("dddd", "YYYY-MM-DD dddd", "D-M-YYYY", "YYYY/MMMM/DD", "[{x}]", "GGGG-[W]WW", "Do"):
            with self.subTest(pattern), self.assertRaises(ValueError):
                obsidian.date_path("D", pattern)

    def test_daily_notes(self):
        self.obsidian("daily-notes", {"folder": "Daily", "format": "dddd D MMMM"})
        self.assertEqual(self.quick()["daily.path"], "")
        self.assertIn("a date format that this program does not know yet (dddd D MMMM)", self.text)
        self.obsidian("daily-notes", {"template": "Templates/Gone"})
        p = self.quick("--replace")
        self.assertEqual((p["daily.path"], p["daily.template"]), ("{YYYY-MM-DD}.md", ""))
        self.assertIn("not in a folder of their own", self.text)
        self.assertTrue(core.tools(access.view(p))["daily_log"])
        self.obsidian("daily-notes", {"folder": "Private"})             # what is private stays so
        p = self.quick("--replace")
        self.assertEqual((p["daily.path"], self.levels(p)["Private/x.md"]), ("", "none"))
        for core_plugins, there in (({"daily-notes": False}, False), ([], False), (["daily-notes"], True), ({"daily-notes": True}, True)):
            self.obsidian("core-plugins", core_plugins)
            self.assertEqual(bool(obsidian.habits(self.root).daily_path), there)

    def test_plugins_count_only_if_they_are_on(self):
        self.obsidian("plugins/periodic-notes/data", {"daily": {"enabled": True, "folder": "Log", "format": "YYYY-MM-DD"}})
        self.obsidian("plugins/templater-obsidian/data", {"templates_folder": "Projects"})
        self.obsidian("plugins/tasknotes/data", {"tasksFolder": "Work", "fieldMapping": {"status": "state"},
                                                 "customStatuses": [{"value": "todo", "isCompleted": False}, {"value": "done", "isCompleted": True}, 3]})
        p = self.quick()
        self.assertEqual((p["daily.path"], p["content.template_folder"], p["tasks.folder"]), ("Daily/{YYYY-MM-DD}.md", "Templates", ""))
        self.obsidian("community-plugins", ["periodic-notes", "templater-obsidian", "tasknotes"])
        p = self.quick("--replace", "--others", "ask")
        self.assertEqual((p["daily.path"], p["content.template_folder"], p["tasks.folder"], p["tasks.status_property"], p["tasks.open_statuses"]),
                         ("Log/{YYYY-MM-DD}.md", "Projects", "Work", "state", ("todo",)))
        self.assertEqual(access.view(p).level("Templates/x.md").name, "read")       # both template folders are closed for writing
        self.assertEqual(access.view(self.quick("--replace", "--others", "closed")).level("Templates/x.md").name, "none")

    def test_strange_files_give_no_suggestion(self):
        for data in (None, [], 3, {"folder": 3, "format": [], "template": {}}, {"folder": "../x"}, {"folder": "a:b"}):
            for name in ("daily-notes", "templates", "core-plugins", "community-plugins", "plugins/tasknotes/data"):
                self.obsidian(name, data)
            self.quick("--replace")
        shutil.rmtree(self.root / ".obsidian")
        p = self.quick("--replace")
        self.assertEqual((p["daily.path"], p["content.template_folder"]), ("", "Templates"))

    def test_no_inbox(self):
        shutil.rmtree(self.root / "00 Inbox")
        self.assertEqual(self.quick()["capture.note"], "Agent/Inbox.md")
        write(self.root, "Inbox/a.md", "x")
        self.assertEqual(self.quick("--replace", "--private", "Inbox")["capture.note"], "Agent/Inbox.md")


class Apps(Fresh):
    def link(self, app, *options):
        return self.run_setup("--vault", str(self.root), "--policy", str(self.file), "--yes", "--replace", "--app", app, *options)

    def claude(self, code=0, said="", name="claude"):
        run = mock.Mock(return_value=subprocess.CompletedProcess([], code, "", said))
        return run, mock.patch.multiple(setup, shutil=mock.Mock(which=lambda _: f"/bin/{name}", copyfile=shutil.copyfile),
                                        subprocess=mock.Mock(run=run, DEVNULL=-3, SubprocessError=subprocess.SubprocessError,
                                                             list2cmdline=subprocess.list2cmdline))

    def test_claude_code(self):
        run, patch = self.claude()
        with patch:
            code, text = self.link("claude-code")
        self.assertEqual(code, 0, text)
        self.assertEqual(run.call_args.args[0], ["/bin/claude", "mcp", "add", "--scope", "user", "--transport", "stdio", "vault-my-notes", "--",
                                                 sys.executable, "-P", "-m", "guarded_vault_mcp", "serve", "--policy", str(self.file)])
        self.assertIn("can also open files by itself", text)

    def test_claude_code_that_says_no_or_is_not_there(self):
        run, patch = self.claude(1, "MCP server x already exists")
        with patch:
            code, text = self.link("claude-code", "--name", "x")
        self.assertEqual(code, 1)
        self.assertIn("already exists", text)
        for name in ("claude.cmd", "claude.PS1"):
            run, patch = self.claude(name=name)
            with patch:
                self.assertEqual(self.link("claude-code")[0], 1)
            run.assert_not_called()
        code, text = self.link("claude-code")
        self.assertEqual(code, 1)
        self.assertIn("claude mcp add --scope user --transport stdio vault-my-notes", text)
        self.assertTrue(self.file.exists())                             # the settings are there all the same

    def test_claude_desktop(self):
        config = self.tmp / "Claude/claude_desktop_config.json"
        with mock.patch.object(setup, "_desktop_file", return_value=config):
            config.parent.mkdir()
            self.assertEqual(self.link("claude-desktop")[0], 0)
            first = json.loads(config.read_text("utf-8"))["mcpServers"]["vault-my-notes"]
            self.assertEqual(first, {"command": sys.executable, "args": ["-P", "-m", "guarded_vault_mcp", "serve", "--policy", str(self.file)]})
            mine = {"theme": "dünkel", "mcpServers": {"other": {"command": "x", "env": {"A": "1"}}}}
            config.write_text(json.dumps(mine), "utf-8-sig")
            self.assertEqual(self.link("claude-desktop")[0], 0)
            now = json.loads(config.read_text("utf-8"))
            self.assertEqual(now, {**mine, "mcpServers": {**mine["mcpServers"], "vault-my-notes": first}})
            self.assertEqual(json.loads(next(config.parent.glob("*.old")).read_text("utf-8-sig")), mine)
            before = config.read_bytes()
            self.assertEqual(self.link("claude-desktop")[0], 0)          # the same again changes nothing
            self.assertEqual(self.link("claude-desktop", "--name", "other")[0], 1)
            self.assertEqual(config.read_bytes(), before)
            for broken in ("{", "[]", '{"mcpServers": []}', '{"mcpServers": {}} // x'):
                config.write_text(broken, "utf-8")
                code, text = self.link("claude-desktop")
                self.assertEqual((code, config.read_text("utf-8")), (1, broken))
                self.assertIn('"mcpServers"', text)

    def test_where_claude_desktop_keeps_its_settings(self):
        with mock.patch.object(setup.sys, "platform", "win32"):
            self.assertIsNone(setup._desktop_file())
            (self.home / "Roaming/Claude").mkdir(parents=True)
            self.assertEqual(setup._desktop_file(), self.home / "Roaming/Claude/claude_desktop_config.json")
            (self.home / "Local/Packages/Claude_abc").mkdir(parents=True)
            self.assertIsNone(setup._desktop_file())
        with mock.patch.object(setup.sys, "platform", "linux"):
            self.assertIsNone(setup._desktop_file())

    def test_a_copy_that_will_vanish_is_not_added(self):
        run, patch = self.claude()
        with patch, mock.patch.object(setup, "_will_vanish", return_value=True):
            code, text = self.link("claude-code")
        self.assertEqual(code, 1)
        self.assertIn("temporary", text)
        run.assert_not_called()

    def test_temporary_places(self):
        mock.patch.stopall()
        for where, wanted in {"/home/u/.cache/uv/archive-v0/abc": True, "/home/u/.local/share/uv/tools/guarded-vault-mcp": False,
                              "/home/u/.local/pipx/.cache/abc": True, "/home/u/.local/pipx/venvs/guarded-vault-mcp": False, "/usr": False}.items():
            with mock.patch.object(sys, "prefix", where):
                self.assertEqual(setup._will_vanish(), wanted, where)
