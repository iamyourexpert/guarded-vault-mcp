"""What the agent may do with a folder or note: none, read or write. Every tool asks here.

The closest folder in the settings decides; without one, access.default does. After that, everything can only make it
stricter: a mark in the note, a template, a hidden folder, or a private folder that lost its name.
"""

from __future__ import annotations

import json
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, NamedTuple, Optional

from . import frontmatter as fm
from .files import private_folder, write_private
from .frontmatter import norm_key, squash
from .policy import LEVELS, Policy, PolicyError

# Other AI tools obey files with these names in any folder, and some of those tools can run commands.
AI_INSTRUCTION_FILES = frozenset({
    "claude.md", "claude.local.md", "agents.md", "agents.override.md", "agent.md", "gemini.md", "skill.md",
    "copilot-instructions.md", "qwen.md", "warp.md"})
_RESTRICTED = ("classification", "sensitivity")
SEEN_FILE = "folders.json"


class Level(NamedTuple):
    name: str
    why: str

    def at_most(self, name: str, why: str) -> Level:
        return Level(name, why) if LEVELS.index(name) < LEVELS.index(self.name) else self


def private_names(policy: Policy) -> set[str]:
    """Property names, squashed, that can make a note private."""
    return {squash(policy["access.property"]), "noai", *_RESTRICTED}


def note_level(policy: Policy, text: str) -> Level:
    """What the marks inside a note allow. A mark that cannot be understood means none."""
    level = Level("write", "")
    for name, value in fm.entries(text):
        words = fm.words(value)
        if name == squash(policy["access.property"]):
            level = level.at_most(words[0] if len(words) == 1 and words[0] in LEVELS else "none",
                                  f"the property {policy['access.property']} in the note")
        elif name == "noai" and (not words or not {"false", "no", "off", "0"} >= set(words)):
            level = level.at_most("none", "the property no_ai in the note")
        elif name in _RESTRICTED and "restricted" in words:
            level = level.at_most("none", f"the property {name} in the note")
    return level


def walk(root: Path, below: str = "") -> Iterator[tuple[str, list[str]]]:
    """(folder, note names) for each folder, without hidden ones and links."""
    for at, dirs, files in os.walk(root / below):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        rel = Path(at).relative_to(root).as_posix()
        yield "" if rel == "." else rel, sorted(f for f in files if not f.startswith(".") and f.lower().endswith(".md"))


def _nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def _on_disk(root: Path, shown: str) -> Optional[Path]:
    """The folder or note that the owner means with a name in the settings: this name, or else the only one that differs just
    by capitals. None if there are more. If there is none yet, the name as it is."""
    at = root
    for part in shown.split("/"):
        if not os.path.lexists(at / part) and at.is_dir():
            same = [e.name for e in os.scandir(at) if _nfc(e.name).casefold() == _nfc(part).casefold()]
            if len(same) > 1:
                return None
            part = same[0] if same else part
        at = at / part
    return at


def same_place(root: Path, shown: str, rel: str) -> bool:
    """`rel`, from the vault or the agent, is what the owner means with `shown` in the settings. norm_key also takes names for
    one that only look the same, or that differ by capitals where the disk keeps both. That is right to close a folder. To
    open one, or to leave out a question, it must be this one."""
    if _nfc(shown) == _nfc(rel):
        return True
    if _nfc(shown).casefold() != _nfc(rel).casefold():
        return False
    try:
        if not os.path.lexists(root / rel):
            return True
        real = _on_disk(root, shown)
        return real is not None and os.path.samefile(real, root / rel)
    except OSError:
        return False


def _parents(key: str) -> list[str]:
    parts = key.split("/")
    return ["/".join(parts[:n]) for n in range(1, len(parts))]


@dataclass(frozen=True)
class View:
    """The access rules as they stand for one call."""

    policy: Policy
    missing: tuple[str, ...] = ()               # protected folders that are gone, renamed or empty
    seen: frozenset[str] = frozenset()          # folders that the owner has seen; counts only if one is missing
    unknown: tuple[str, ...] = ()               # protected folders that never existed: most likely a typing error

    def level(self, rel: str) -> Level:
        key, rules = norm_key(rel), self.policy["access.folders"]
        if any(part.startswith(".") for part in key.split("/")):
            return Level("none", "hidden files and folders")
        if not key.endswith(".md"):
            return Level("none", "not a note")
        level, depth = Level(self.policy["access.default"], "access.default"), 0
        for n, path in enumerate([*_parents(key), key], 1):
            if path in rules:
                name, shown = rules[path]
                if same_place(self.policy["vault.folder"], shown, "/".join(rel.split("/")[:n])):
                    level, depth = Level(name, f"access.folders, {shown}"), n
                else:                           # another folder with nearly the same name
                    level = level.at_most(name, f"access.folders, {shown}")
        bare = key.removesuffix(".md")          # "Diary" in the settings also covers a note Diary.md, but never opens it
        if bare in rules:
            level = level.at_most(rules[bare][0], f"access.folders, {rules[bare][1]}")
        if self.missing and any(n > depth and path not in self.seen for n, path in enumerate(_parents(key), 1)):
            # The agent sees this text, so it does not name the protected folder. `check` does.
            level = level.at_most("none", "a protected folder is gone or empty, and this folder is new. The owner must run check")
        template = norm_key(self.policy["content.template_folder"])
        if template and key.startswith(template + "/"):
            level = level.at_most("read", "content.template_folder")
        if key == norm_key(self.policy["daily.template"]):      # filled in, a harmless text can become a script
            level = level.at_most("read", "daily.template")
        if key.rsplit("/", 1)[-1] in AI_INSTRUCTION_FILES:
            level = level.at_most("read", "other AI tools obey files with this name")
        return level

    def can_write_somewhere(self) -> bool:
        return self.policy["access.default"] == "write" or any(
            level == "write" for level, _ in self.policy["access.folders"].values())


def closed_template(view: View, text: str) -> bool:
    """daily.template is private, and the agent could read its text in the new note. If access.default alone closes it, the
    owner still chose it for this."""
    level = view.level(view.policy["daily.template"])
    return level.name == "none" and level.why != "access.default" or note_level(view.policy, text).name == "none"


def _protected(policy: Policy) -> dict[str, str]:
    """Folders with a level that is stricter than some other place in the vault."""
    rules = policy["access.folders"]
    most = max(LEVELS.index(x) for x in [policy["access.default"], *(level for level, _ in rules.values())])
    return {key: shown for key, (level, shown) in rules.items()
            if LEVELS.index(level) < most and not key.endswith(".md")}


class Present(NamedTuple):
    """Compare keys of what is in the vault now."""

    folders: set[str]           # all of them
    holding: set[str]           # folders in the settings with a note of their own: one that is not more open than the folder
    other: set[str]             # names in the settings that hold only notes that are more open, or that a note has (without .md)


def _present(policy: Policy) -> Present:
    """A note in an open folder below a private one does not count for the private one. The agent could make it again after
    the private folder was renamed, and the new name would then count as nothing special."""
    rules, out = policy["access.folders"], Present(set(), set(), set())
    for rel, names in walk(policy["vault.folder"]):
        key = norm_key(rel)
        if key:
            out.folders.add(key)
        above = [k for k in (*_parents(key), key) if k in rules]
        for name in names:
            note = norm_key(f"{rel}/{name}" if rel else name)
            level = rules[note if note in rules else above[-1]][0] if above else ""
            for k in above:
                (out.holding if LEVELS.index(level) <= LEVELS.index(rules[k][0]) else out.other).add(k)
            if note.removesuffix(".md") in rules:
                out.other.add(note.removesuffix(".md"))
    return out


class Seen(NamedTuple):
    folders: frozenset[str]     # that the owner has confirmed, with the protected names in the settings
    held: frozenset[str]        # protected names that were a folder with notes of its own


def _load_seen(policy: Policy) -> Optional[Seen]:
    try:
        data = json.loads((policy["vault.state_folder"] / SEEN_FILE).read_text(encoding="utf-8"))
        folders = frozenset(str(x) for x in data["seen"])
        return Seen(folders, frozenset(str(x) for x in data["held"]) if "held" in data else folders)       # version 0.1.0 did not note it
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return Seen(frozenset(), frozenset(_protected(policy)))         # a broken list: no folder counts as seen


def _save(policy: Policy, seen: Seen) -> None:
    write_private(private_folder(policy["vault.state_folder"]) / SEEN_FILE,
                  json.dumps({"seen": sorted(seen.folders), "held": sorted(seen.held)}, ensure_ascii=False))


def save_seen(policy: Policy) -> None:
    """The folders that exist, and the protected names in the settings: the owner says that they are right."""
    now, protected = _present(policy), set(_protected(policy))
    _save(policy, Seen(frozenset(now.folders | protected), frozenset(now.holding & protected)))


def view(policy: Policy) -> View:
    """The rules for this call. A private folder that was renamed has a new name that no rule knows, so while a
    protected folder is missing, each folder that the owner has not seen yet stays closed."""
    protected = _protected(policy)
    if not protected:
        return View(policy)
    now = _present(policy)
    if now.holding >= set(protected):
        return View(policy)
    seen = _load_seen(policy) or Seen(frozenset(), frozenset(protected))    # without a list, every folder counts as new and stays closed
    # A folder can hold only notes that are more open, and "Diary" can mean the note Diary.md. But that does not stand for
    # private notes that were there before.
    gone = [key for key in protected if key not in now.holding and (key not in now.other or key in seen.held)]
    if not gone:
        return View(policy)
    return View(policy, tuple(protected[key] for key in gone), seen.folders,
                tuple(protected[key] for key in gone if seen.folders and key not in seen.folders))


def unknown_folder(names: tuple[str, ...]) -> str:
    return (f"access.folders: {names[0]} does not exist in the vault, or holds no notes. Correct the name. "
            "If it is right, run: guarded-vault-mcp check --confirm-folders")


def new_folders(policy: Policy) -> list[str]:
    """Folders that came after the owner last confirmed the list."""
    seen = _load_seen(policy)
    return [] if seen is None else sorted(_present(policy).folders - seen.folders)


def first_start(policy: Policy) -> None:
    """Note which folders exist. A protected folder that was never there is most likely a typing error."""
    seen = _load_seen(policy)
    if seen is None:
        now, protected = _present(policy), _protected(policy)
        missing = tuple(shown for key, shown in protected.items() if key not in now.holding | now.other)
    else:
        missing = view(policy).unknown
    if missing:
        raise PolicyError(unknown_folder(missing))
    if seen is None:
        save_seen(policy)
    elif added := (_present(policy).holding & set(_protected(policy))) - seen.held:         # notes came, or a line in the settings
        _save(policy, seen._replace(held=seen.held | added))
