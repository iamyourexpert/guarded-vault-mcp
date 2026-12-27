"""One rule for every tool: each level, for a folder and for a note, with each tool."""

import json
import os
import shutil

from helpers import CANARY, DAILY, Base, write

from guarded_vault_mcp import access, core
from guarded_vault_mcp.policy import PolicyError, PolicyFile

ORDER = {"none": 0, "read": 1, "write": 2}


class EveryToolAtEveryLevel(Base):
    NOTE = "Projects/Alpha.md"

    def attempts(self, rel):
        """What each tool does with this note: True if it went through."""
        def tried(fn):
            try:
                return fn()
            except core.Refused as e:
                self.assertIn(e.reason, ("no_access", "read_only", "stale", "tool_off"), e.message)
                return False

        def patch():        # a hash from before the level changed
            self.m._reads[rel] = core.sha256(self.text(rel)), self.clock()
            return self.m.patch_note(rel, core.sha256(self.text(rel)), {"append": {"Log": "- patched"}})

        def make():
            new = rel.replace(".md", " two.md")
            done = self.m.create_note(new, "x")
            (self.root / new).unlink()
            return done

        reading = {"read_note": tried(lambda: CANARY in self.m.read_note(rel)["content"]),
                   "daily_note": tried(lambda: CANARY in self.m.daily_note()["content"]),
                   "search": rel in [n["path"] for n in self.m.search("canary", limit=30)["notes"]],
                   "recent": rel in [n["path"] for n in self.m.recent()["notes"]],
                   "tasks": rel in [n["path"] for n in self.m.tasks()["tasks"]]}
        writing = {"patch_note": tried(patch), "capture": tried(lambda: self.m.capture("x")), "daily_log": tried(lambda: self.m.daily_log("x")),
                   "set_properties": tried(lambda: self.m.set_properties([{"property": "energy", "op": "set", "value": 1}], path=rel))}
        return reading, writing, tried(make)

    def test_folder_and_note_levels(self):
        # One note that is the daily note, the capture note and a task at the same time, so that all tools reach it.
        rel = "Box/2026-12-09.md"
        for folder in ORDER:
            for inside in (None, *ORDER):
                for listed in (True, False):            # its own line, or the default
                    text = (f"---\nstatus: open\nenergy: 5\n" + (f"ai_access: {inside}\n" if inside else "")
                            + f"---\n{CANARY}\n\n## Log\n\n- a\n")
                    write(self.root, rel, text)
                    self.save(access__default="none" if listed else folder,
                              access__folders={folder: ["Box/"], "write": [*(["Box/"] if folder == "write" else []), "Agent/"]} if listed
                              else {"write": ["Agent/"]},
                              daily={"path": "Box/{YYYY-MM-DD}.md", "append_sections": ["Log"]}, tasks={"folder": "Box"},
                              capture={"note": rel, "section": "Log"}, properties={"locked": []}, limits={"writes_per_hour": "none",
                              "writes_per_day": "none", "property_writes_per_hour": "none", "property_writes_per_day": "none"})
                    shutil.rmtree(self.state, ignore_errors=True)
                    self.start()
                    level = min(ORDER[folder], ORDER[inside or "write"])
                    reading, writing, made = self.attempts(rel)
                    with self.subTest(folder=folder, note=inside, listed=listed):
                        self.assertEqual(set(map(bool, reading.values())), {level >= 1}, reading)
                        self.assertEqual(set(map(bool, writing.values())), {level == 2}, writing)
                        self.assertEqual(bool(made), folder == "write")
                        if level < 2:
                            self.assertEqual(self.text(rel), text)

    def test_the_closest_folder_decides(self):
        self.refused("no_access", self.m.read_note, "Projects/Secret plan/Idea.md")
        self.save(access__folders={"none": ["Projects/"], "write": ["projects/SECRET plan/"], "read": ["Projects/Secret plan/Idea.md"]})
        self.assertIn(CANARY, self.m.read_note("Projects/Secret plan/Idea.md")["content"])
        self.refused("read_only", self.m.create_note, "Projects/Secret plan/Idea.md", "x")
        self.m.create_note("Projects/Secret plan/New.md", "x")
        self.refused("no_access", self.m.read_note, "Projects/Alpha.md")

    def test_how_people_write_a_private_folder(self):
        for line in ("Clients", "Clients/", "/Clients/", "./clients", "Clients/*", "Clients/**", "CLIENTS\\", "Clients/Acme.md", "Clients/Acme"):
            with self.subTest(line):
                self.save(access__folders={"none": [line]})
                self.refused("no_access", self.m.read_note, "Clients/Acme.md")
        self.m.read_note("Projects/Secret plan/Idea.md")
        write(self.root, "Clients 2/x.md", "x")
        self.save(access__folders={"none": ["Clients"]})
        self.m.read_note("Clients 2/x.md")                              # a longer name is another folder

    def test_marks_in_the_note(self):
        rel = "Projects/M.md"
        for head, level in {
            "no_ai: true": 0, "no_ai:": 0, "No AI: yes": 0, "no-ai: [true]": 0, "NoAI: maybe # false": 0, "no_ai: false": 2, "no_ai: no # x": 2,
            "ai_access: none": 0, "ai_access: read": 1, "AI access: Read": 1, "ai_access: write": 2, "ai_access: full": 0, "ai_access:": 0,
            "ai_access: [read, write]": 0, "ai_access: write\nai_access: none": 0, "classification: Restricted": 0, "sensitivity: restricted": 0,
            "classification: public": 2, "{a: 1, no_ai: true}": 0, '"no\\u005fai": true': 0, "x: [\nno_ai: true": 0, "x:\n  ai_access: none": 0,
            "'ai_access': none": 0, "ai_access:\n  - none": 0, "ai_access: >\n  read": 0, "ai_access:none": 0, "- no_ai: true": 0, "...\nno_ai: true": 0, "no_ai : true": 0, "? no_ai\n: true": 0,
        }.items():
            for start, end in (("", "\n"), ("\ufeff", "\r\n")):
                write(self.root, rel, start + f"---\n{head}\n---\n{CANARY}\n".replace("\n", end))
                with self.subTest(head, end=end):
                    if level:
                        self.assertIn(CANARY, self.m.read_note(rel)["content"])
                    else:
                        self.assertNotIn(CANARY, self.refused("no_access", self.m.read_note, rel))
                    self.clock.t += 3600
                    if level == 2:
                        self.m.patch_note(rel, self.sha(rel), {"replace": [{"old_text": CANARY, "new_text": "x"}]})
                    elif level:
                        self.refused("read_only", self.m.patch_note, rel, self.sha(rel), {"replace": [{"old_text": CANARY, "new_text": "x"}]})

    def test_a_note_cannot_open_its_folder(self):
        write(self.root, "Areas/Trick.md", "---\nai_access: write\n---\n## A\n")
        self.refused("read_only", self.m.patch_note, "Areas/Trick.md", self.sha("Areas/Trick.md"), {"append": {"A": "x"}})
        write(self.root, "Clients/Trick.md", "---\nai_access: write\nno_ai: false\n---\n")
        self.refused("no_access", self.m.read_note, "Clients/Trick.md")

    def test_the_agent_cannot_change_a_mark(self):
        rel = "Projects/M.md"
        write(self.root, rel, "---\nstatus: a\nai_access: write\nsource: a book\nno_ai: false\n---\nx\n")
        for name in ("ai_access", "no_ai", "source", "AI-Access"):
            self.refused("locked_property", self.m.set_properties, [{"property": name, "op": "set", "value": "x"}], path=rel)
        for name in ("ai_access", "no_ai", "source"):
            self.refused("locked_property", self.m.patch_note, rel, self.sha(rel), {"frontmatter": {name: "x"}})
        # It may add one that is not there: that can only make the note stricter.
        write(self.root, rel, "---\nstatus: a\n---\nx\n")
        self.assertNotIn("sha256", self.m.patch_note(rel, self.sha(rel), {"frontmatter": {"no_ai": True}}))
        self.refused("no_access", self.m.read_note, rel)

    def test_places_that_are_never_open(self):
        self.save(access__default="write", access__folders={"write": [".obsidian/", "Templates/", "CLAUDE.md"]})
        write(self.root, ".obsidian/x.md", "x")
        write(self.root, "Templates/T.md", "x")
        write(self.root, "Projects/pic.png", "x")
        for rel in (".obsidian/x.md", "Projects/.x.md", "Projects/pic.png"):
            self.refused("no_access", self.m.read_note, rel)
        self.m.read_note("Templates/T.md")
        for rel in ("Templates/New.md", "templates/New.md", "CLAUDE.md", "Projects/agents.md", "Agent/x/SKILL.md"):
            self.refused("read_only", self.m.create_note, rel, "x")

    def test_a_refusal_names_the_setting(self):
        self.assertIn("access.folders, Clients", self.refused("no_access", self.m.read_note, "Clients/Acme.md"))
        self.assertIn("access.default", self.refused("read_only", self.m.create_note, "Areas/x.md", "x"))


class RenamedFolders(Base):
    """A private folder with a new name must not fall back to the default."""

    def rename(self, old, new):
        (self.root / new).parent.mkdir(parents=True, exist_ok=True)
        os.rename(self.root / old, self.root / new)

    def all_hidden(self, rel):
        self.refused("no_access", self.m.read_note, rel)
        self.assertNotIn(rel, [n["path"] for n in self.m.recent()["notes"]])
        self.refused("no_access", self.m.create_note, rel.replace(".md", " 2.md"), "x")

    def test_while_the_server_runs_and_after_a_restart(self):
        for new in ("Customers", "Projects/Customers", "Areas/Old/Customers"):
            with self.subTest(new):
                self.rename("Clients", new)
                self.all_hidden(f"{new}/Acme.md")
                self.start()
                self.all_hidden(f"{new}/Acme.md")
                self.m.read_note("Projects/Alpha.md")               # the rest works
                self.rename(new, "Clients")
                self.refused("no_access", self.m.read_note, "Clients/Acme.md")

    def test_an_empty_folder_left_behind_does_not_count(self):
        self.rename("Clients", "Customers")
        (self.root / "Clients").mkdir()
        self.all_hidden("Customers/Acme.md")

    def test_a_read_folder_does_not_become_writable(self):
        self.save(access__default="write", access__folders={"read": ["Areas/"]})
        self.rename("Areas", "Fields")
        self.refused("no_access", self.m.create_note, "Fields/x.md", "x")

    def test_the_owner_puts_it_right(self):
        self.rename("Clients", "Customers")
        write(self.root, "New/x.md", "x")
        self.refused("no_access", self.m.read_note, "New/x.md")     # nobody can tell which one is new
        self.save(access__folders={"none": ["Customers/", "Projects/Secret plan/"], "write": ["Agent/"]})
        self.m.read_note("New/x.md")
        self.all_hidden("Customers/Acme.md")

    def test_a_new_folder_with_its_own_line_is_known(self):
        self.rename("Clients", "Customers")
        write(self.root, "New/Sub/x.md", "x")
        self.settings["access"]["folders"]["read"] = ["New/Sub/"]
        self.save()
        self.m.read_note("New/Sub/x.md")

    def test_a_lost_or_broken_list_opens_nothing(self):
        self.rename("Clients", "Customers")
        for change in (lambda f: f.write_text("{", encoding="utf-8"), lambda f: f.write_text("[]", encoding="utf-8"), lambda f: f.unlink()):
            change(self.state / access.SEEN_FILE)
            self.all_hidden("Customers/Acme.md")
            self.refused("no_access", self.m.read_note, "Areas/Health.md")

    def test_a_typing_error_stops_the_first_start(self):
        shutil.rmtree(self.state)
        self.save(access__folders={"none": ["Cleints/"]})
        with self.assertRaisesRegex(PolicyError, "Cleints"):
            access.first_start(PolicyFile(self.tmp / "policy.yaml")())
        self.assertFalse((self.state / access.SEEN_FILE).exists())

    def test_no_note_text_in_the_state_folder(self):
        self.m.capture("hello there")
        self.assertNotIn(CANARY, json.dumps([p.read_text(encoding="utf-8") for p in self.state.rglob("*.json")]))


class Paths(Base):
    def test_ways_out_and_second_names(self):
        import unicodedata
        nfd = unicodedata.normalize("NFD", "Agent/Café.md")
        for rel in ("Agent/../Clients/Acme.md", "../policy.yaml", "/etc/passwd", "C:/x.md", "Agent\\x.md", "Agent//x.md", "Agent/x\x00.md",
                    "Agent/./x.md", nfd, "Agent/x.md:y.md", "", " ", None, 5):
            with self.subTest(repr(rel)):
                self.refused("bad_path", self.m.read_note, rel)
                self.refused("bad_path", self.m.create_note, rel, "x")

    def test_links_are_refused(self):
        try:
            os.symlink(self.root / "Clients", self.root / "Agent/link", target_is_directory=True)
        except OSError:
            self.skipTest("no right to make links here")
        self.refused("bad_path", self.m.read_note, "Agent/link/Acme.md")
        self.refused("bad_path", self.m.create_note, "Agent/link/x.md", "x")
        self.assertFalse(any("link" in n["path"] for n in self.m.recent(limit=100)["notes"]))

    def test_capitals_do_not_open_a_private_folder(self):
        for rel in ("clients/Acme.md", "CLIENTS/acme.md"):
            self.refused("no_access", self.m.read_note, rel)
            self.refused("no_access", self.m.create_note, rel.replace("cme", "x"), "x")

    def test_windows_short_names(self):
        if os.name != "nt":
            self.skipTest("Windows only")
        import ctypes
        buf = ctypes.create_unicode_buffer(500)
        ctypes.windll.kernel32.GetShortPathNameW(str(self.root / "Projects/Secret plan"), buf, 500)
        short = buf.value.replace("\\", "/").rsplit("/", 1)[-1]
        for name in {short, "Secret plan.", "Secret plan "} - {"Secret plan"}:
            with self.subTest(name):
                self.refused("bad_path", self.m.read_note, f"Projects/{name}/Idea.md")

    def test_a_name_that_devices_take_for_another(self):
        self.m.create_note("Agent/Trip.md", "x")
        for rel in ("Agent/trip2 .md", "Agent/Tr\u200bip.md", "Agent/x./y.md", 'Agent/a"b.md', "Agent/a?.md"):
            self.refused("bad_path", self.m.create_note, rel, "x")
        self.refused("exists", self.m.create_note, "Agent/trip.md", "x")
        self.refused("exists", self.m.create_note, "Agent/Trip.md", "x")
