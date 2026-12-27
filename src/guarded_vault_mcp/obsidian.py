"""What Obsidian's own settings say: where the vaults are, and how the owner keeps daily notes, templates and tasks.

Everything here is a suggestion for the settings file. A file that is missing or strange gives no suggestion."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .policy import vault_path

# The parts of a date format of Obsidian that the settings know.
_FORMAT = re.compile(r"\[([^\[\]]*)\]|(YYYY-MM-DD|YYYY|MM|DD)(?![A-Za-z])|([A-Za-z]+)|(.)")


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None


def _table(path: Path) -> dict:
    data = _json(path)
    return data if isinstance(data, dict) else {}


def _text(data: Any, *names: str) -> str:
    for name in names:
        data = data.get(name) if isinstance(data, dict) else None
    return data.strip() if isinstance(data, str) else ""


def _inside(value: str) -> str:
    """A path in the vault, or "" if it is none."""
    try:
        return vault_path(value)
    except ValueError:
        return ""


def _app_folders() -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        return [Path(os.environ.get("APPDATA") or home / "AppData/Roaming") / "obsidian"]
    if sys.platform == "darwin":
        return [home / "Library/Application Support/obsidian"]
    return [Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "obsidian",
            home / ".var/app/md.obsidian.Obsidian/config/obsidian", home / "snap/obsidian/current/.config/obsidian"]


def vaults() -> list[Path]:
    """The vaults that Obsidian knows on this computer, the last used one first."""
    found = []
    for folder in _app_folders():
        listed = _table(folder / "obsidian.json").get("vaults")
        for one in listed.values() if isinstance(listed, dict) else ():
            if path := _text(one, "path"):
                used = one.get("ts")
                found.append((used if isinstance(used, (int, float)) else 0, Path(path)))
    out: list[Path] = []
    for _, path in sorted(found, key=lambda x: -x[0]):
        if path.is_dir() and path not in out:
            out.append(path)
    return out


def date_path(folder: str, pattern: str) -> str:
    """Obsidian's folder and date format as daily.path. ValueError if the settings cannot hold that format."""
    out = ""
    for m in _FORMAT.finditer(pattern or "YYYY-MM-DD"):
        words, date, other, sign = m.groups()
        if other or "{" in m[0] or "}" in m[0]:
            raise ValueError(pattern)
        out += f"{{{date}}}" if date else sign if sign else words or ""
    return f"{folder.strip('/')}/{out}.md".lstrip("/")


@dataclass(frozen=True)
class Habits:
    daily_path: str = ""            # as in the settings file
    daily_format: str = ""          # a format that the settings cannot hold
    daily_template: str = ""
    templates: tuple[str, ...] = ()
    tasks: str = ""
    task_status: str = ""
    open_statuses: tuple[str, ...] = ()


def habits(vault: Path) -> Habits:
    at = vault / ".obsidian"
    core, used = _json(at / "core-plugins.json"), _json(at / "community-plugins.json")

    def plugin(name: str) -> dict:
        return _table(at / "plugins" / name / "data.json") if isinstance(used, list) and name in used else {}

    daily = plugin("periodic-notes").get("daily")
    if not (isinstance(daily, dict) and daily.get("enabled") is True):
        on = core.get("daily-notes") if isinstance(core, dict) else "daily-notes" in core if isinstance(core, list) else None
        daily = _table(at / "daily-notes.json") if on or (on is None and (at / "daily-notes.json").is_file()) else None
    path = template = strange = ""
    if daily is not None:
        try:
            path = _inside(date_path(_text(daily, "folder"), _text(daily, "format")))
        except ValueError:
            strange = _text(daily, "format")
        template = _inside(_text(daily, "template"))
        template = template if not template or template.lower().endswith(".md") else template + ".md"
        template = template if (vault / template).is_file() else ""

    # Templater comes first: what is in its folder can run.
    folders = [_inside(_text(plugin("templater-obsidian"), "templates_folder")), _inside(_text(_table(at / "templates.json"), "folder")),
               "Templates", "Template"]
    named = [f for f in folders[:2] if f and (vault / f).is_dir()]
    templates = tuple(dict.fromkeys(named or [f for f in folders[2:] if (vault / f).is_dir()][:1]))

    notes = plugin("tasknotes")
    tasks = _inside(_text(notes, "tasksFolder"))
    statuses = notes.get("customStatuses")
    still_open = tuple(_text(s, "value") for s in statuses if isinstance(s, dict) and _text(s, "value") and s.get("isCompleted") is False) \
        if isinstance(statuses, list) else ()
    return Habits(path, strange, template, templates, tasks if tasks and (vault / tasks).is_dir() else "",
                  _text(notes, "fieldMapping", "status"), still_open)


def app_vault(start: Path) -> Optional[Path]:
    """The vault that this folder is in."""
    return next((p for p in (start, *start.parents) if (p / ".obsidian").is_dir()), None)
