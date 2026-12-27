import re
import unittest
from pathlib import Path

import yaml
from helpers import ROOT, Base

from guarded_vault_mcp import core
from guarded_vault_mcp.policy import ACTIONS, OPTIONS, REQUIRED, Policy, PolicyError, PolicyFile, parse

HERE = Path(__file__).resolve().parents[1]
LEAST = {"policy_version": 1, "vault": {"folder": f"{ROOT}/v"}, "access": {"default": "read"}}
# For each option: values that work, and values that must stop the server.
GOOD_AND_BAD = {
    "policy_version": ([1], [2, "1", None, True]),
    "vault.folder": ([f"{ROOT}/v", "~/v"], ["", "v", 1, None]),
    "vault.state_folder": (["", f"{ROOT}/s"], ["s", 1]),
    "vault.timezone": (["system", "America/New_York"], ["Moon/Base", "", 1]),
    "vault.owner_name": (["Kim"], ["", "a\nb", 1]),
    "access.default": (["none", "read", "write"], ["Read", "all", True, None, ""]),
    "access.folders": ([{}, {"none": ["A/"], "read": ["B", "./C/*"], "write": ["D\\E"]}],
                       [["A"], {"hidden": ["A"]}, {"none": "A"}, {"none": ["A/*/B"]}, {"none": ["../x"]}, {"none": [""]},
                        {"none": ["/"]}, {"none": ["C:/x"]}, {"none": ["A"], "write": ["a/"]}, {"none": [1]}, {"none": ["A /x"]}]),
    "access.property": (["ai"], ["", 1]),
    **{f"actions.{tool}": (["allow", "ask", "block"], ["Ask", True, None, "", "never"]) for tool in ACTIONS},
    "approval.show_characters": ([200], [0, "all", None]),
    "approval.window": ([True, False], ["on"]),
    "approval.no_question_in": ([[], ["A/"]], ["A/", ["*"]]),
    "write.enabled": ([True, False], ["on", 1, None]),
    "write.if_note_changed": (["merge", "refuse"], ["yes", True]),
    "write.read_valid_minutes": ([1, 60], [0, -1, "60", 1.5, True, "none"]),
    "write.locked_sections": ([{}, {"Daily/": ["Health"]}], [["Health"], {"Daily/": "Health"}, {"": ["x"]}]),
    "content.template_folder": (["", "T/"], ["../T", 1]),
    "secrets.groups": ([[], ["tokens", "cards", "india", "words"]], [["token"], "tokens"]),
    "secrets.password_word": (["off", False, "with_value", "any"], [True, "on"]),
    "web_caution.enabled": ([True, False], ["on"]),
    "web_caution.minutes": ([5], [0, "5"]),
    "web_caution.folders": ([[], ["A/"]], ["A/", ["*"]]),
    "web_caution.properties": ([[], ["source"]], ["source", [1]]),
    "web_caution.tags": ([[], ["web"]], ["web"]),
    "web_caution.still_allowed": ([[], ["A/"]], ["A/", ["/"]]),
    "web_caution.still_allowed_tools": ([[], ["capture", "daily_log"]], ["capture", ["patch_note"]]),
    "web_caution.always": ([True, False], ["on"]),
    "web_caution.other_writes": (["ask", "refuse"], ["allow", True]),
    "web_caution.safe_values": ([True, False], ["on"]),
    "web_caution.mark": (["", "from-web", "Web_2"], ["#web", "two words", "a:b", "yes", "1x", 5, "é-web"]),
    "search.show_text": ([True, False], ["on"]),
    "search.skip_folders": ([[], ["A/"]], ["A/", ["*"]]),
    "limits.writes_per_hour": ([1, "none"], [0, None, "many"]),
    "limits.writes_per_day": ([1, "none"], [0, None]),
    "limits.property_writes_per_hour": ([1, "none"], [0, None]),
    "limits.property_writes_per_day": ([1, "none"], [0, None]),
    "limits.write_bytes": ([1], [0, "none"]),
    "sync.ready_file": (["", f"{ROOT}/run/ready"], ["ready"]),
    "sync.ready_file_max_age_seconds": ([1], [0]),
    "undo.method": (["copies", "git", "off", False], [True, "none"]),
    "undo.keep_copies": ([1], [0]),
    "undo.author": (["me"], [""]),
    "daily.path": (["", "{YYYY-MM-DD}.md", "D/{YYYY}/{MM}/{DD}.md"], ["D/{YYYY}.md", "D/{YYYY-MM-DD}", "D/{date}.md", "../{YYYY-MM-DD}.md"]),
    "daily.append_sections": ([[], ["Log"]], ["Log"]),
    "daily.create_missing": ([True, False], ["on"]),
    "daily.template": (["", "T/Day.md"], ["T/Day", "../Day.md", 1]),
    "capture.note": (["", "In.md"], ["In", "../In.md"]),
    "capture.section": (["", "New"], [1]),
    "capture.format": (["{text}", "- {date} {time} {text}"], ["-", "{text}{text}", "{text} {who}", "a\n{text}"]),
    "tasks.folder": (["", "T/"], ["..", 1]),
    "tasks.status_property": (["state"], [""]),
    "tasks.open_statuses": ([["todo"]], ["todo"]),
    "tasks.show": ([[], ["due"]], ["due"]),
    "properties.locked": ([[], ["sleep_*"]], ["date"]),
    "properties.modified": (["", "updated"], [1]),
}


def with_option(name, value):
    given = {k: dict(v) if isinstance(v, dict) else v for k, v in LEAST.items()}
    group, _, option = name.partition(".")
    if option:
        given.setdefault(group, {})[option] = value
    else:
        given[group] = value
    return given


class Options(unittest.TestCase):
    def test_each_option_takes_its_values_and_no_other(self):
        self.assertEqual(set(GOOD_AND_BAD), set(OPTIONS))
        for name, (good, bad) in GOOD_AND_BAD.items():
            for value in good:
                with self.subTest(option=name, good=value):
                    Policy(with_option(name, value))
            for value in bad:
                with self.subTest(option=name, bad=value), self.assertRaises(PolicyError) as cm:
                    Policy(with_option(name, value))
                self.assertIn(name, str(cm.exception))

    def test_needed_options_and_unknown_ones(self):
        for name in (n for n, (default, _) in OPTIONS.items() if default is REQUIRED):
            given = with_option(name, None)
            group, _, option = name.partition(".")
            given.pop(group) if not option else given[group].pop(option)
            with self.subTest(name), self.assertRaisesRegex(PolicyError, re.escape(name)):
                Policy(given)
        with self.assertRaisesRegex(PolicyError, "Did you mean access.folders"):
            Policy(with_option("access.folder", {}))
        for bad in (None, [], "x", {**LEAST, "write": True}, {**LEAST, "acess": {}}):
            with self.subTest(bad), self.assertRaises(PolicyError):
                Policy(bad)

    def test_a_new_user_can_change_nothing_by_accident(self):
        p = Policy(LEAST)
        self.assertFalse(p["write.enabled"])
        self.assertEqual({t for t in ACTIONS if p[f"actions.{t}"] == "ask"}, {"create_note", "patch_note", "set_properties"})
        self.assertEqual(tuple(ACTIONS), core.READ_TOOLS + core.WRITE_TOOLS)
        self.assertTrue(p["web_caution.enabled"])
        self.assertEqual((p["undo.method"], p["secrets.groups"]), ("copies", ("tokens", "cards")))

    def test_file_text(self):
        good = f"policy_version: 1\nvault: {{folder: {ROOT}/v}}\naccess: {{default: read}}\n"
        parse(b"\xef\xbb\xbf" + good.encode())                      # Windows Notepad
        parse((good + "undo: {method: off}\n").encode())
        for bad in ("", "a: [", good + f"vault: {{folder: {ROOT}/w}}\n", good.replace("read}", "read, default: write}"),
                    good.replace(f"{ROOT}/v", f"&a {ROOT}/v") + "undo: {author: *a}\n", good + "write:\n- a\n", good + "x: !!python/name:os.system\n", "\xff"):
            with self.subTest(bad), self.assertRaises(PolicyError):
                parse(bad.encode("latin-1"))

    def test_daily_path(self):
        from datetime import date
        self.assertEqual(Policy(with_option("daily.path", "D/{YYYY}/{MM}/{DD}/{YYYY-MM-DD}.md")).daily_note(date(2026, 2, 3)),
                         "D/2026/02/03/2026-02-03.md")

    def test_the_example_is_valid_and_names_every_option(self):
        raw = (HERE / "src/guarded_vault_mcp/settings.yaml").read_text(encoding="utf-8")
        parse(raw.encode())
        every = parse(re.sub(r"(?m)^( *)# ?(?=[a-z_]+:(?: |$))", r"\1", raw).encode())       # with the optional lines on
        self.assertEqual(set(OPTIONS) - set(every.given), set())
        for name, (default, check) in OPTIONS.items():
            if name.split(".")[0] in ("actions", "approval", "limits", "undo", "secrets", "web_caution", "sync"):      # shown with their defaults
                self.assertEqual(every[name], check(default), name)


class TheFile(Base):
    def test_a_saved_change_counts_from_the_next_call(self):
        self.m.capture("one")
        self.save(write__enabled=False)
        self.refused("tool_off", self.m.capture, "two")
        self.m.read_note("Projects/Alpha.md")
        self.save(access__default="none", access__folders={})
        self.refused("no_access", self.m.read_note, "Projects/Alpha.md")

    def test_a_broken_or_missing_file_serves_nothing(self):
        file = self.tmp / "policy.yaml"
        good = file.read_text(encoding="utf-8")
        for bad in ("nonsense: 1\n", "", "a: [", good.replace("default: read", "default: raed")):
            file.write_text(bad, encoding="utf-8")
            for call in (lambda: self.m.read_note("Projects/Alpha.md"), self.m.recent, self.m.tasks, lambda: self.m.capture("x")):
                self.refused("bad_settings", call)
        file.unlink()
        self.refused("bad_settings", self.m.recent)
        file.write_text(good, encoding="utf-8")
        self.m.recent()

    def test_another_vault_needs_a_restart(self):
        (self.tmp / "other").mkdir()
        self.save(vault__folder=str(self.tmp / "other"))
        self.refused("bad_settings", self.m.recent)

    def test_settings_and_state_may_not_be_in_the_vault(self):
        self.save(vault__state_folder=str(self.root / "state"))
        with self.assertRaisesRegex(PolicyError, "state_folder"):
            PolicyFile(self.tmp / "policy.yaml")()
        inside = self.root / "policy.yaml"
        inside.write_text(yaml.safe_dump({**LEAST, "vault": {"folder": str(self.root)}}), encoding="utf-8")
        with self.assertRaisesRegex(PolicyError, "inside the vault"):
            PolicyFile(inside)()

    def test_no_vault_folder(self):
        self.save(vault__folder=str(self.tmp / "nowhere"))
        with self.assertRaisesRegex(PolicyError, "vault.folder"):
            PolicyFile(self.tmp / "policy.yaml")()


class NothingPersonal(unittest.TestCase):
    def test_no_name_place_or_private_reference_is_in_the_package(self):
        words = ["sub" + "odh", "melb" + "ourne", "home" + "lab", r"\bADR 0", "her" + "mes", r"\bmars\b"]
        for path in HERE.rglob("*"):
            if path.is_file() and path.suffix in (".py", ".md", ".yaml", ".toml") and ".venv" not in path.parts:
                hit = re.search("|".join(words), path.read_text(encoding="utf-8"), re.I)
                self.assertIsNone(hit, f"{path}: {hit and hit[0]}")
