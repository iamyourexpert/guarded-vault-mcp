"""What the agent may do with a folder or note: none, read or write. Every tool asks here.

The closest folder in the settings decides; without one, access.default does. After that, everything can only make it
stricter: a mark in the note, the template folder, a hidden folder, or a private folder that lost its name.
"""

from __future__ import annotations

import json
import os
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
                level, depth = Level(rules[path][0], f"access.folders, {rules[path][1]}"), n
        bare = key.removesuffix(".md")          # "Diary" in the settings also covers a note Diary.md, but never opens it
        if bare in rules:
            level = level.at_most(rules[bare][0], f"access.folders, {rules[bare][1]}")
        if self.missing and any(n > depth and path not in self.seen for n, path in enumerate(_parents(key), 1)):
            level = level.at_most("none", f"{self.missing[0]} is protected but gone or empty, and this folder is new. "
                                          "The owner must run check")
        template = norm_key(self.policy["content.template_folder"])
        if template and key.startswith(template + "/"):
            level = level.at_most("read", "content.template_folder")
        if key.rsplit("/", 1)[-1] in AI_INSTRUCTION_FILES:
            level = level.at_most("read", "other AI tools obey files with this name")
        return level

    def can_write_somewhere(self) -> bool:
        return self.policy["access.default"] == "write" or any(
            level == "write" for level, _ in self.policy["access.folders"].values())


def _protected(policy: Policy) -> dict[str, str]:
    """Folders with a level that is stricter than some other place in the vault."""
    rules = policy["access.folders"]
    most = max(LEVELS.index(x) for x in [policy["access.default"], *(level for level, _ in rules.values())])
    return {key: shown for key, (level, shown) in rules.items()
            if LEVELS.index(level) < most and not key.endswith(".md")}


def _present(root: Path) -> tuple[set[str], set[str]]:
    """Compare keys of all folders, and of the ones that hold a note somewhere below, with the notes themselves."""
    folders, holding = set(), set()
    for rel, notes in walk(root):
        key = norm_key(rel)
        if key:
            folders.add(key)
        if notes:
            holding.update([*_parents(key), key])
            holding.update(norm_key(f"{rel}/{n}" if rel else n).removesuffix(".md") for n in notes)
    return folders, holding


def _load_seen(policy: Policy) -> Optional[frozenset[str]]:
    try:
        data = json.loads((policy["vault.state_folder"] / SEEN_FILE).read_text(encoding="utf-8"))
        return frozenset(str(x) for x in data["seen"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()                      # a broken list: no folder counts as seen


def save_seen(policy: Policy) -> None:
    """The folders that exist, and the protected names in the settings: the owner says that they are right."""
    known = _present(policy["vault.folder"])[0] | set(_protected(policy))
    write_private(private_folder(policy["vault.state_folder"]) / SEEN_FILE, json.dumps({"seen": sorted(known)}, ensure_ascii=False))


def view(policy: Policy) -> View:
    """The rules for this call. A private folder that was renamed has a new name that no rule knows, so while a
    protected folder is missing, each folder that the owner has not seen yet stays closed."""
    protected = _protected(policy)
    if not protected:
        return View(policy)
    holding = _present(policy["vault.folder"])[1]
    missing = tuple(shown for key, shown in protected.items() if key not in holding)
    if not missing:
        return View(policy)
    seen = _load_seen(policy) or frozenset()    # without a list, every folder counts as new and stays closed
    return View(policy, missing, seen, tuple(protected[key] for key in protected if seen and key not in holding and key not in seen))


def unknown_folder(names: tuple[str, ...]) -> str:
    return (f"access.folders: {names[0]} does not exist in the vault, or holds no notes. Correct the name. "
            "If it is right, run: guarded-vault-mcp check --confirm-folders")


def new_folders(policy: Policy) -> list[str]:
    """Folders that came after the owner last confirmed the list."""
    seen = _load_seen(policy)
    return [] if seen is None else sorted(_present(policy["vault.folder"])[0] - seen)


def first_start(policy: Policy) -> None:
    """Note which folders exist. A protected folder that was never there is most likely a typing error."""
    now, first = view(policy), _load_seen(policy) is None
    missing = now.missing if first else now.unknown
    if missing:
        raise PolicyError(unknown_folder(missing))
    if first:
        save_seen(policy)
