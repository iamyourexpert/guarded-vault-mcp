"""The settings file: which options exist, what they accept, and how the file is read.

A wrong file never means "allow". An unknown option, a wrong value or a missing file raises PolicyError: the server
does not start, or, when the file breaks while it runs, refuses every call until the file is right again.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import sys
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from zoneinfo import ZoneInfo

import yaml

from .frontmatter import StrictLoader, norm_key

LEVELS = ("none", "read", "write")          # in order: a later one allows more
ENV = "GUARDED_VAULT_MCP_POLICY"
APP = "guarded-vault-mcp"
SECRET_GROUPS = ("tokens", "cards", "india", "words")
_DATE_TOKENS = {"{YYYY-MM-DD}": "%Y-%m-%d", "{YYYY}": "%Y", "{MM}": "%m", "{DD}": "%d"}


class PolicyError(Exception):
    """The settings file cannot be used. The text is for the owner."""


# -- what a value may be. Each check returns the value to use, or raises ValueError ---------------------------------

Check = Callable[[Any], Any]


def _one_of(*values: Any) -> Check:
    def check(v: Any) -> Any:
        if v is False and "off" in values:      # YAML reads a plain off as false
            return "off"
        if type(v) not in (str, int) or v not in values:
            raise ValueError("must be " + " or ".join(str(x) for x in values))
        return v
    return check


def _switch(v: Any) -> bool:
    if type(v) is not bool:
        raise ValueError("must be on or off")
    return v


def _whole(least: int, *, none: bool = False) -> Check:
    def check(v: Any) -> Any:
        if none and v == "none":
            return None
        if type(v) is not int or v < least:
            raise ValueError(f"must be a whole number, {least} or more" + (", or none" if none else ""))
        return v
    return check


def _line(v: Any) -> str:
    if not isinstance(v, str) or not v.strip() or re.search(r"[\x00-\x1f\x7f]", v):
        raise ValueError("must be one line of text")
    return v.strip()


def _optional(check: Check) -> Check:
    return lambda v: "" if v == "" else check(v)


def _lines(check: Check = _line) -> Check:
    def every(v: Any) -> tuple:
        if not isinstance(v, list):
            raise ValueError("must be a list, for example [one, two]")
        return tuple(check(x) for x in v)
    return every


def _disk_path(v: Any) -> Path:
    path = Path(os.path.expandvars(_line(v))).expanduser()
    if not path.is_absolute():
        raise ValueError("must be a full path, or start with ~")
    return path


def vault_path(v: Any) -> str:
    """A folder or note inside the vault, without the slash at the end. The ways that people write one are understood;
    a line that would quietly protect nothing is an error."""
    p = re.sub(r"^(?:\./|/)+", "", _line(v).replace("\\", "/"))
    p = re.sub(r"(?:/\*{1,2})+$", "", p).rstrip("/")
    if not p or "*" in p or ":" in p or any(s in ("", ".", "..") or s != s.strip() for s in p.split("/")):
        raise ValueError(f"has {v!r}, which is not a folder or note in the vault")
    return p


def _note(v: Any) -> str:
    p = vault_path(v)
    if not p.lower().endswith(".md"):
        raise ValueError("must be a note that ends in .md")
    return p


def _folders(v: Any) -> dict[str, tuple[str, str]]:
    """{level: [paths]} as {compare key: (level, path as written)}."""
    if not isinstance(v, dict) or set(v) - set(LEVELS):
        raise ValueError("must hold lists named none, read and write")
    out: dict[str, tuple[str, str]] = {}
    for level, paths in v.items():
        for p in _lines(vault_path)(paths):
            if out.get(norm_key(p), (level,))[0] != level:
                raise ValueError(f"gives {p} two levels")
            out[norm_key(p)] = level, p
    return out


def _sections(v: Any) -> dict[str, tuple[str, ...]]:
    if not isinstance(v, dict):
        raise ValueError("must be folders with a list of headings, for example {Daily/: [Health]}")
    return {norm_key(vault_path(k)): _lines()(x) for k, x in v.items()}


def _daily_path(v: Any) -> str:
    rest = v = _note(v)
    for token in _DATE_TOKENS:
        rest = rest.replace(token, "")
    if "{" in rest or "}" in rest:
        raise ValueError("may use only " + ", ".join(_DATE_TOKENS))
    if "{YYYY-MM-DD}" not in v and not all(t in v for t in ("{YYYY}", "{MM}", "{DD}")):
        raise ValueError("must hold the full date, for example Daily/{YYYY-MM-DD}.md")
    return v


def _capture_format(v: Any) -> str:
    v = _line(v)
    if v.count("{text}") != 1 or re.search(r"[{}]", re.sub(r"\{(?:text|date|time)\}", "", v)):
        raise ValueError("must hold {text} once, and may hold {date} and {time}")
    return v


def _mark(v: Any) -> str:
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]+", v) or v.lower() in ("true", "false", "yes", "no", "on", "off", "null"):
        raise ValueError("must be one word of letters, digits, - and _, because it is used as a property and as a tag")
    return v


def _zone(v: Any) -> Optional[tzinfo]:
    if v == "system":
        return None
    try:
        return ZoneInfo(_line(v))
    except (OSError, ValueError, LookupError):
        raise ValueError("must be system, or a name such as Europe/Paris") from None


REQUIRED = object()
# What each tool may do: allow, ask (the owner approves each call) or block. New users approve each edit of a note.
ACTIONS = {"read_note": "allow", "daily_note": "allow", "search": "allow", "recent": "allow", "tasks": "allow", "capture": "allow",
           "daily_log": "allow", "create_note": "ask", "patch_note": "ask", "set_properties": "ask"}

# Every option: its default and its check. The defaults go through the check too.
OPTIONS: dict[str, tuple[Any, Check]] = {
    "policy_version": (REQUIRED, _one_of(1)),
    "vault.folder": (REQUIRED, _disk_path),
    "vault.state_folder": ("", _optional(_disk_path)),
    "vault.timezone": ("system", _zone),
    "vault.owner_name": ("the user", _line),
    "access.default": (REQUIRED, _one_of(*LEVELS)),
    "access.folders": ({}, _folders),
    "access.property": ("ai_access", _line),
    **{f"actions.{tool}": (default, _one_of("allow", "ask", "block")) for tool, default in ACTIONS.items()},
    "approval.show_characters": (3000, _whole(200)),
    "approval.window": (True, _switch),
    "approval.no_question_in": (["Agent/"], _lines(vault_path)),
    "write.enabled": (False, _switch),
    "write.if_note_changed": ("merge", _one_of("merge", "refuse")),
    "write.read_valid_minutes": (60, _whole(1)),
    "write.locked_sections": ({}, _sections),
    "content.template_folder": ("Templates/", _optional(vault_path)),
    "secrets.groups": (["tokens", "cards"], _lines(_one_of(*SECRET_GROUPS))),
    "secrets.password_word": ("with_value", _one_of("off", "with_value", "any")),
    "web_caution.enabled": (True, _switch),
    "web_caution.always": (True, _switch),
    "web_caution.minutes": (15, _whole(1)),
    "web_caution.folders": (["Clippings/"], _lines(vault_path)),
    "web_caution.properties": (["source", "source_url", "clipped_from", "clip_source"], _lines()),
    "web_caution.tags": (["clipping", "clippings", "web-clip", "webclip"], _lines()),
    "web_caution.still_allowed": (["Agent/"], _lines(vault_path)),
    "web_caution.still_allowed_tools": (["capture", "daily_log"], _lines(_one_of("capture", "daily_log"))),
    "web_caution.other_writes": ("ask", _one_of("ask", "refuse")),
    "web_caution.safe_values": (True, _switch),
    "web_caution.mark": ("from-web", _optional(_mark)),
    "limits.writes_per_hour": (30, _whole(1, none=True)),
    "limits.writes_per_day": (200, _whole(1, none=True)),
    "limits.property_writes_per_hour": (60, _whole(1, none=True)),
    "limits.property_writes_per_day": (200, _whole(1, none=True)),
    "limits.write_bytes": (65536, _whole(1)),
    "sync.ready_file": ("", _optional(_disk_path)),
    "sync.ready_file_max_age_seconds": (120, _whole(1)),
    "undo.method": ("copies", _one_of("copies", "git", "off")),
    "undo.keep_copies": (500, _whole(1)),
    "undo.author": ("vault-agent", _line),
    "daily.path": ("", _optional(_daily_path)),
    "daily.append_sections": ([], _lines()),
    "daily.create_missing": (True, _switch),
    "daily.template": ("", _optional(_note)),
    "capture.note": ("", _optional(_note)),
    "capture.section": ("", _optional(_line)),
    "capture.format": ("- {date} {time} {text}", _capture_format),
    "search.show_text": (True, _switch),
    "search.skip_folders": ([], _lines(vault_path)),
    "tasks.folder": ("", _optional(vault_path)),
    "tasks.status_property": ("status", _line),
    "tasks.open_statuses": (["open", "in-progress"], _lines()),
    "tasks.show": (["priority", "due"], _lines()),
    "properties.locked": (["date", "created", "modified", "updated", "publish", "dg-publish", "share"], _lines()),
    "properties.modified": ("", _optional(_line)),
}
_GROUPS = {name.split(".")[0] for name in OPTIONS if "." in name}
_AT_START = ("vault.folder", "vault.state_folder")      # a change needs a restart


class Policy(Mapping):
    """The options by their full name, for example policy["access.default"]."""

    def __init__(self, given: Any):
        if not isinstance(given, dict):
            raise PolicyError("the settings file is empty or is not a list of options")
        flat: dict[str, Any] = {}
        for name, value in given.items():
            if name in _GROUPS:
                value = {} if value is None else value      # a name with all its options commented out
                if not isinstance(value, dict):
                    raise PolicyError(f"{name}: put its options below it, with two spaces in front")
                flat.update({f"{name}.{k}": v for k, v in value.items()})
            else:
                flat[str(name)] = value
        unknown = sorted(set(flat) - set(OPTIONS))
        if unknown:
            close = difflib.get_close_matches(unknown[0], OPTIONS, 1)
            raise PolicyError(f"{unknown[0]}: there is no such option" + (f". Did you mean {close[0]}?" if close else ""))
        self.given = frozenset(flat)
        self._values: dict[str, Any] = {}
        for name, (default, check) in OPTIONS.items():
            value = flat.get(name, default)
            if value is REQUIRED:
                raise PolicyError(f"{name}: this option is needed and has no default")
            try:
                self._values[name] = check(value)
            except ValueError as e:
                raise PolicyError(f"{name}: {e}") from None
        if not self["vault.state_folder"]:
            self._values["vault.state_folder"] = _state_folder(self["vault.folder"])

    def __getitem__(self, name: str) -> Any:
        return self._values[name]

    def __iter__(self):
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def time(self, seconds: float) -> datetime:
        return datetime.fromtimestamp(seconds, self["vault.timezone"])

    def daily_note(self, day: Any) -> str:
        rel = self["daily.path"]
        for token, fmt in _DATE_TOKENS.items():
            rel = rel.replace(token, day.strftime(fmt).zfill(4) if token == "{YYYY}" else day.strftime(fmt))
        return rel


def _state_folder(vault: Path) -> Path:
    """One folder for each vault, where the system keeps such data."""
    home = Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
    elif sys.platform == "darwin":
        base = home / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
    return base / APP / hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:12]


def _inside(path: Path, folder: Path) -> bool:
    return path.resolve().is_relative_to(folder.resolve())


def parse(raw: bytes) -> Policy:
    try:
        return Policy(yaml.load(raw.decode("utf-8-sig"), Loader=StrictLoader))
    except yaml.MarkedYAMLError as e:
        at = f" on line {e.problem_mark.line + 1}" if e.problem_mark else ""
        raise PolicyError(f"the settings file is not valid YAML{at}: {e.problem}") from None
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError, TypeError) as e:
        raise PolicyError(f"the settings file cannot be read: {e}") from None


class PolicyFile:
    """The settings file on disk. A saved change counts from the next call."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._raw: Optional[bytes] = None
        self._policy: Optional[Policy] = None

    def __call__(self) -> Policy:
        try:
            raw = self.path.read_bytes()
        except OSError as e:
            raise PolicyError(f"cannot read the settings file {self.path} ({type(e).__name__})") from None
        if self._policy is None or raw != self._raw:
            new = parse(raw)
            if self._policy and any(new[k] != self._policy[k] for k in _AT_START):
                raise PolicyError("the vault folder or the state folder changed: restart the server")
            self._raw, self._policy = raw, new
        vault, state = self._policy["vault.folder"], self._policy["vault.state_folder"]
        if not vault.is_dir():
            raise PolicyError(f"vault.folder: there is no folder {vault}")
        for what, path in (("the settings file", self.path), ("vault.state_folder", state)):
            if _inside(path, vault):
                raise PolicyError(f"{what} is inside the vault, where notes sync and the agent can write. Put it elsewhere")
        return self._policy
