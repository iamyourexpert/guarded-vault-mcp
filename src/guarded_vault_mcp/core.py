"""The tools, without MCP: every read goes through `_text`, every write through `_change`.

The agent has no other way to the notes, and it cannot reach the settings. Every call is written to the audit log with
its result and never with text from a note.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter
from datetime import date, datetime
from fnmatch import fnmatchcase
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from . import access, active_content, daily_template, files, note_patch, question
from . import search as word_search
from . import frontmatter as fm
from .frontmatter import norm_key, squash
from .policy import Policy, PolicyError
from .privacy import find_secret

READ_TOOLS = ("read_note", "daily_note", "search", "recent", "tasks")
WRITE_TOOLS = ("capture", "daily_log", "create_note", "patch_note", "set_properties")
_PUBLISH = frozenset(map(squash, ("publish", "dg-publish", "share")))     # plugins put a note with one of these on the web
_PATCH_PARTS = ("frontmatter", "sections", "append", "replace")
_PATCH_FLAGS = ("create_missing", "remove_subsections")
_PATCH_USAGE = ('patch must be an object with one or more of: "frontmatter": {name: value}, "sections": {heading: new text}, '
                '"append": {heading: text to add}, "replace": [{"old_text": ..., "new_text": ...}]; and optionally '
                '"create_missing": true, "remove_subsections": true')
_ALL = 10**9                # characters: as many as the settings say
_AUDIT_MOST = 5_000_000     # bytes, then the log moves to .1


class Refused(Exception):
    """A call that the rules do not allow. `reason` is a short key for the log; `message` is what the agent is told."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason, self.message = reason, message


class _Planned(Exception):
    """Ends a dry run of a call: every check has passed, and this is what the owner has to approve."""


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _write(path: Path, text: str) -> None:
    tmp, old = path.with_name(f".{os.getpid()}.guarded.tmp"), path.exists()
    try:
        tmp.unlink(missing_ok=True)             # one that a crash left would keep its own rights
        # Until it has the rights of the note, only the owner can read it. A new note gets the usual rights.
        with open(tmp, "w", encoding="utf-8", newline="", opener=files.private_open if old else None) as f:
            f.write(text)
        if old:
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def tools(view: access.View) -> dict[str, str]:
    """Each tool with the reason why it is not offered, or "" if it is."""
    p = view.policy
    off = dict.fromkeys(READ_TOOLS + WRITE_TOOLS, "")
    if not p["daily.path"]:
        off["daily_note"] = off["daily_log"] = "daily.path is not set"
    if not p["tasks.folder"]:
        off["tasks"] = "tasks.folder is not set"
    if not p["capture.note"]:
        off["capture"] = "capture.note is not set"
    for tool, rel in (("capture", p["capture.note"]), ("daily_log", p["daily.path"] and p.daily_note(date.today()))):
        if rel and (level := view.level(rel)).name != "write":
            off[tool] = f"the agent may not write {rel} ({level.why})"
    if not view.can_write_somewhere():
        off.update(dict.fromkeys(WRITE_TOOLS, "no folder has the level write"))
    if not p["write.enabled"]:
        off.update(dict.fromkeys(WRITE_TOOLS, "write.enabled is off"))
    off.update({tool: f"actions.{tool} is block" for tool in off if p[f"actions.{tool}"] == "block"})
    return off


class Vault:
    """One agent, one process. Calls run one after the other, so a check and its write cannot be split."""

    def __init__(self, source: Callable[[], Policy], clock: Callable[[], float] = time.time,
                 emit: Optional[Callable[[str], None]] = None):
        self._source, self.clock = source, clock
        self._emit = emit or self._log_to_file
        self._lock = threading.RLock()
        self._reads: dict[str, tuple[str, float]] = {}      # note: hash and time of the last read
        self._planning, self._approved = False, ""          # for the call that runs now
        self._room = _ALL
        self.p = source()
        self.view = access.view(self.p)
        self._careful_until = self._careful_saved = self._load_caution()

    # -- each call -------------------------------------------------------------------------------------------------

    def _log_to_file(self, line: str) -> None:
        folder = files.private_folder(self.p["vault.state_folder"])
        path = folder / "audit.jsonl"
        if path.exists() and path.stat().st_size > _AUDIT_MOST:
            path.replace(folder / "audit.jsonl.1")
        with open(path, "a", encoding="utf-8", opener=files.private_open) as f:
            f.write(line + "\n")

    def _audit(self, tool: str, decision: str, reason: str = "", path: Any = "", **extra: Any) -> None:
        line = {"time": self.p.time(self.clock()).astimezone().isoformat(timespec="seconds"), "tool": tool,
                "decision": decision, **extra}
        if isinstance(path, str) and path:              # the agent chose this text
            line["path"] = "[hidden]" if find_secret(self.p, path[:1000]) else path[:200]
        if reason:
            line["reason"] = reason
        self._emit(json.dumps(line, sort_keys=True))    # ASCII only, so no odd character can break the log

    def _call(self, tool: str, run: Callable[[], tuple[Any, dict]], path: Any = "") -> Any:
        with self._lock:
            try:
                with files.one_server(self.p["vault.state_folder"]):
                    return self._locked_call(tool, run, path)
            except TimeoutError:
                raise Refused("busy", "another server for this vault is at work; try again") from None

    def _locked_call(self, tool: str, run: Callable[[], tuple[Any, dict]], path: Any) -> Any:
        try:
            try:
                self.p = self._source()
            except PolicyError as e:
                print(f"guarded-vault-mcp: {e}", file=sys.stderr, flush=True)
                raise Refused("bad_settings", "the settings file cannot be used right now, so nothing is served. "
                                              "The owner can run: guarded-vault-mcp check") from None
            self.view = access.view(self.p)
            if self.view.unknown:
                print(f"guarded-vault-mcp: {access.unknown_folder(self.view.unknown)}", file=sys.stderr, flush=True)
                raise Refused("bad_settings", "a protected folder in the settings does not exist, so nothing is served. "
                                              "The owner can run: guarded-vault-mcp check")
            self._careful_until = max(self._careful_until, self._load_caution())       # another server may have set it
            off = tools(self.view)[tool]
            if off:
                raise Refused("tool_off", f"{tool} is not available: {off}")
            result, extra = self._run(tool, run)
        except _Planned:
            raise
        except Refused as r:
            self._save_caution()
            self._audit(tool, "refused", r.reason, path)
            raise
        except fm.TooMuchText:
            self._save_caution()
            self._audit(tool, "refused", "unclear_yaml", path)
            raise Refused("unclear_yaml", "the properties of this note cannot be checked: with their & and * references filled in, "
                                          "they are too long. The owner can write them in full") from None
        except Exception as e:                      # the text of an error may hold note text
            self._audit(tool, "error", type(e).__name__, path)
            raise Refused("error", f"{tool} failed ({type(e).__name__})") from None
        if not self._planning:
            self._save_caution()                    # before the agent gets the text
            self._audit(tool, "allowed", "", path, **extra, **({"approved": True} if self._approved else {}))
        return result

    # -- approval --------------------------------------------------------------------------------------------------

    def _run(self, tool: str, run: Callable[[], tuple[Any, dict]]) -> tuple[Any, dict]:
        asks = self.p[f"actions.{tool}"] == "ask"
        if self._planning and tool in READ_TOOLS and not asks:
            raise _Planned(None)
        before = dict(self._reads), self._careful_until
        try:
            result, extra = run()
            asked = extra.pop("asked", None)            # not for the log
            if tool in READ_TOOLS and asks:
                self._count(tool, only_check=True)
                self._approve(asked or question.to_read("read", result["path"]))
            return result, extra
        except (_Planned, Refused) as e:
            # The agent got nothing, so nothing counts as read. Only the refusal of an edit can name parts of the note.
            if isinstance(e, _Planned) or tool in READ_TOOLS:
                self._reads, self._careful_until = before
            raise

    def _approve(self, asked: question.Question, *also: str) -> None:
        """Stop here unless the owner approved exactly this. `also` holds codes that count as the same question."""
        if self._planning:
            raise _Planned(asked)
        if not self._approved:
            raise Refused("needs_approval", "the owner must approve this first")
        if self._approved not in (asked.code, *also):
            raise Refused("stale", "the note or the settings changed while the owner was asked; nothing was done, so try again")

    def plan(self, tool: str, args: dict[str, Any], *, again: bool = False, room: int = _ALL) -> Optional[question.Question]:
        """All checks of a call without doing it. Gives the question for the owner, or None if there is nothing to ask. `room`: the
        characters of a change that fit in the place where the owner is asked."""
        with self._lock:
            self._planning, self._room = True, room
            try:
                getattr(self, tool)(**args)
                return None
            except _Planned as e:
                asked = e.args[0]
                if asked and not again:
                    self._audit(tool, "asked", "", args.get("path") or "")
                return asked
            finally:
                self._planning, self._room = False, _ALL

    def do(self, tool: str, args: dict[str, Any], approved: str = "", *, room: int = _ALL) -> Any:
        """Make the call. `approved` is the code of the question that the owner said yes to, and `room` as in plan()."""
        with self._lock:
            self._approved, self._room = approved, room
            try:
                return getattr(self, tool)(**args)
            finally:
                self._approved, self._room = "", _ALL

    def not_approved(self, tool: str, args: dict[str, Any], reason: str) -> None:
        """The answer was not a yes. It counts as a write, so that an agent cannot ask until somebody gives in."""
        with self._lock:
            self._audit(tool, "refused", reason, args.get("path") or "")
            if reason != "cannot_ask":
                try:
                    self._count(tool)
                except Refused:
                    pass

    # -- paths -----------------------------------------------------------------------------------------------------

    def _path(self, rel: Any) -> Path:
        """The file for a path from the agent. One spelling only: no links, no way out, no second name for a file."""
        if not isinstance(rel, str) or not rel.strip():
            raise Refused("bad_path", "a path inside the vault is needed, for example Projects/Alpha.md")
        if re.search(r"[\x00-\x1f\x7f\\:]", rel) or rel.startswith("/"):
            raise Refused("bad_path", "use a path inside the vault with / between folders, and without : or control characters")
        if unicodedata.normalize("NFC", rel) != rel:
            raise Refused("bad_path", "the path is not in the usual Unicode form (NFC)")
        parts = rel.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise Refused("bad_path", "empty, '.' or '..' parts are not allowed")
        root = at = self.p["vault.folder"]
        for part in parts:
            at = at / part
            if at.is_symlink():
                raise Refused("bad_path", "links are not allowed")
        try:        # Windows knows other names for the same file (HUMAN-~1, a dot at the end); resolve gives the real one
            real = at.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            raise Refused("bad_path", "the path leaves the vault") from None
        if norm_key(real) != norm_key(rel):
            raise Refused("bad_path", "use the exact name of the folder and note")
        return at

    def _allow(self, rel: str, wanted: str, level: access.Level) -> None:
        if level.name == "none":
            raise Refused("no_access", f"the owner keeps {rel} from AI ({level.why})")
        if wanted == "write" and level.name == "read":
            raise Refused("read_only", f"{rel} is read only for AI ({level.why})")

    # -- reading ---------------------------------------------------------------------------------------------------

    def _is_web(self, rel: str, text: str) -> bool:
        """Text from the web, by its place, its properties, or the mark that this server gave it."""
        mark = self.p["web_caution.mark"]
        return self._is_web_note(rel, text) or bool(mark) and re.search(rf"(?<![\w&#/])#{re.escape(mark)}(?![\w-])", text, re.I) is not None

    def _is_web_note(self, rel: str, text: str, *, marked: bool = True) -> bool:
        """The same without the tag, which stands for one piece of text and goes with it. With marked=False, also without
        the property that this server sets."""
        key = norm_key(rel)
        if any(key == f or key.startswith(f + "/") for f in map(norm_key, self.p["web_caution.folders"])):
            return True
        names, mark = set(map(squash, self.p["web_caution.properties"])), squash(self.p["web_caution.mark"]) if marked else None
        tags = tuple(norm_key(t.lstrip("#")) + "/" for t in self.p["web_caution.tags"])      # clippings/recipes is one of clippings
        return any(name in names and re.search(r"https?://", value, re.I)
                   or name == mark and not {"false", "no", "off"} >= set(fm.words(value) or ["empty"])
                   or name in ("tags", "tag") and any(f"{t}/".startswith(tags) for t in re.findall(r"[^\s,\[\]\"'#]+", norm_key(value)))
                   for name, value in fm.entries(text))

    def _clearly_web(self, rel: str, text: str) -> bool:
        """The owner can see it: a folder for web notes, or the mark as a property of its own. One inside another text does not count."""
        mark = squash(self.p["web_caution.mark"])
        return self._is_web_note(rel, "") or any(squash(k) == mark and v is True for k, v in (fm.properties(text) or {}).items())

    def _starts_caution(self, rel: str, text: str) -> bool:
        """With web_caution.always, the agent's own notes hold the mark too, so only a note from the web itself counts."""
        return self.p["web_caution.enabled"] and (
            self._is_web_note(rel, text, marked=False) if self.p["web_caution.always"] else self._is_web(rel, text))

    def _note_web(self, rel: str, text: str) -> None:
        if self._starts_caution(rel, text):
            self._careful_until = self.clock() + 60 * self.p["web_caution.minutes"]

    def _load_caution(self) -> float:
        """The caution goes on after a restart. A broken file counts as a caution that starts now."""
        most = self.clock() + 60 * self.p["web_caution.minutes"]
        try:
            until = float(json.loads((self.p["vault.state_folder"] / "caution.json").read_text(encoding="utf-8"))["until"])
            return min(until, most) if math.isfinite(until) else most
        except FileNotFoundError:
            return 0.0
        except (OSError, ValueError, KeyError, TypeError):
            return most

    def _save_caution(self) -> None:
        if self._careful_until == self._careful_saved:
            return
        files.write_private(files.private_folder(self.p["vault.state_folder"]) / "caution.json", json.dumps({"until": self._careful_until}))
        self._careful_saved = self._careful_until

    def careful(self) -> bool:
        return bool(self._caution())

    def _caution(self) -> str:
        """Why the server is careful now, as in question.WEB, or "" if it is not."""
        if not self.p["web_caution.enabled"]:
            return ""
        return "read" if self.clock() < self._careful_until else "may" if self.p["web_caution.always"] else ""

    def _text(self, rel: str) -> str:
        path = self._path(rel)
        self._allow(rel, "read", self.view.level(rel))
        if not path.is_file():
            raise Refused("not_found", f"{rel} does not exist")
        text = _read(path)
        self._allow(rel, "read", access.note_level(self.p, text))
        if find_secret(self.p, text):
            raise Refused("secret", f"{rel} is not served: it seems to hold a secret")
        self._note_web(rel, text)
        self._reads[rel] = sha256(text), self.clock()
        return text

    def _knows(self, rel: str, text: str) -> bool:
        """The agent may read notes without a question, or it did read this one, as it is now. Only then can an answer about
        an edit hold something from the note."""
        return self.p["actions.read_note"] == "allow" or self._reads.get(rel, ("",))[0] == sha256(text)

    def _listed(self, rel: str, path: Path) -> Optional[str]:
        """The text of a note that may be in a list, or None. The same rules as `_text`."""
        try:
            self._path(rel)
            if self.view.level(rel).name == "none" or find_secret(self.p, rel):
                return None
            text = _read(path)
            return None if self._hidden(text) else text
        except Exception:                               # one odd note must not stop the list
            return None

    def _hidden(self, text: str) -> bool:
        return access.note_level(self.p, text).name == "none" or bool(find_secret(self.p, text))

    def _notes(self, below: str = "") -> Iterator[tuple[str, Path]]:
        root = self.p["vault.folder"]
        for folder, names in access.walk(root, below):
            for name in names:
                rel = f"{folder}/{name}" if folder else name
                if not re.search("[\ud800-\udfff]", rel) and self._is_file(root / rel):     # a name that is not text cannot be sent
                    yield rel, root / rel

    @staticmethod
    def _is_file(path: Path) -> bool:
        """Not a link, or something that never ends when it is read."""
        try:
            return stat.S_ISREG(path.lstat().st_mode)
        except OSError:
            return False

    def _day(self, day: Optional[str]) -> date:
        if day is None:
            return self.p.time(self.clock()).date()
        if not isinstance(day, str) or not fm.is_plain_date(day):
            raise Refused("bad_args", "day must be a date as YYYY-MM-DD")
        return date.fromisoformat(day)

    def read_note(self, path: str) -> dict[str, Any]:
        def run():
            text = self._text(path)
            return {"path": path, "sha256": sha256(text), "content": text}, {"bytes": len(text.encode())}
        return self._call("read_note", run, path)

    def daily_note(self, day: Optional[str] = None) -> dict[str, Any]:
        def run():
            rel = self.p.daily_note(self._day(day))
            text = self._text(rel)
            return {"path": rel, "sha256": sha256(text), "content": text}, {"bytes": len(text.encode())}
        return self._call("daily_note", run)

    def _leave_out(self, rel: str, text: str, from_web: bool) -> bool:
        """The name of a note from the web is text from the web too. A list leaves such a note out, or starts the caution."""
        if not self._starts_caution(rel, text):
            return False
        if from_web:
            self._note_web(rel, text)
        return not from_web

    def _adds_web(self, from_web: bool) -> bool:
        """The agent asks for notes from the web too. Without the caution, a list always holds them."""
        return bool(from_web) and self.p["web_caution.enabled"]

    def search(self, query: str, folder: Optional[str] = None, limit: int = 10, from_web: bool = False) -> dict[str, Any]:
        def run():
            if not isinstance(query, str) or len(query) > word_search.MOST_QUERY:
                raise Refused("bad_args", f"query must be a few words, at most {word_search.MOST_QUERY} characters")
            wanted = word_search.words(query)
            if not 0 < len(wanted) <= word_search.MOST_WORDS:
                raise Refused("bad_args", f"query must hold 1 to {word_search.MOST_WORDS} words")
            below = self._folder(folder) if folder else ""
            most = max(1, min(int(limit), 30))
            # A search in the text answers questions about it. If reading a note needs a yes, so does that.
            names_only = self.p["actions.read_note"] != "allow" and self.p["actions.search"] != "ask"
            seen, places, dropped = [], [], 0
            for rel, path in self._notes(below):
                if self.view.level(rel).name == "none" or self._skipped(rel, below):
                    continue
                places.append((rel, path))
                try:
                    hit = word_search.look(wanted, rel, "" if names_only else _read(path))
                except (OSError, ValueError):
                    continue
                if hit:
                    seen.append((hit, rel, path))
            # Common words are judged by some notes that the agent may see: a word in hidden notes must not show in the answer.
            # Which ones, and how many notes there are, must not depend on the hidden ones either.
            mixed = sorted(places, key=lambda p: sha256(p[0]))
            some = {rel for rel, _ in islice((p for p in mixed if self._listed(*p) is not None), 150)}
            plain = word_search.common([hit for hit, rel, _ in seen if rel in some], len(some), len(wanted))
            hits = []
            for hit, rel, path in seen:
                if not any(hit.has(n) for n in range(len(wanted)) if n not in plain):
                    continue
                text = self._listed(rel, path)
                if text is None:
                    dropped += 1
                    continue
                hits.append((hit, rel, path, path.stat().st_mtime, self._starts_caution(rel, text)))
            weight = [0.0 if n in plain else w for n, w in enumerate(word_search.weights((h[0] for h in hits), max(len(some), len(hits)), len(wanted)))]
            ranked = sorted(((s, changed, rel, path, hit, web) for hit, rel, path, changed, web in hits
                             if (s := word_search.score(hit, weight))), key=lambda r: (-r[0], -r[1], r[2]))
            shown = [r for r in ranked if from_web or not r[-1]]
            out = []
            for _, _, rel, path, hit, web in shown[:most]:
                text = self._listed(rel, path)          # again: it may have changed
                if text is None or self._leave_out(rel, text, from_web):
                    continue
                note: dict[str, Any] = {"path": rel}
                if self.p["search.show_text"] and not names_only:
                    note["matches"] = word_search.passages(wanted, weight, fm.lf(text))
                if missing := [w.shown for n, w in enumerate(wanted) if weight[n] and not hit.has(n)]:
                    note["missing"] = missing
                out.append(note)
            result = {"notes": out, "more": max(0, len(shown) - most), "left_out_from_web": len(ranked) - len(shown),
                      **({"in_no_note": none} if (none := [w.shown for n, w in enumerate(wanted) if not weight[n] and n not in plain]) else {}),
                      **({"only_names": True} if names_only else {})}
            return result, {"results": len(out), "dropped": dropped, "web": len(ranked) - len(shown),
                            "asked": question.to_search(query, below, web=self._adds_web(from_web))}
        return self._call("search", run, folder or "")

    def _folder(self, folder: Any) -> str:
        """A folder from the agent, as it is written in the vault."""
        rel = folder.strip().rstrip("/") if isinstance(folder, str) else ""
        path = self._path(rel)
        self._allow(rel, "read", self.view.level(f"{rel}/x.md"))        # the same answer if it does not exist
        if not path.is_dir():
            raise Refused("not_found", f"there is no folder {rel}")
        return rel

    def _skipped(self, rel: str, below: str) -> bool:
        """In a folder that a search leaves out, unless the agent asks for that folder."""
        return any(norm_key(rel).startswith(norm_key(f) + "/") and not norm_key(f"{below}/").startswith(norm_key(f) + "/")
                   for f in self.p["search.skip_folders"])

    def recent(self, days: int = 7, limit: int = 20, from_web: bool = False) -> dict[str, Any]:
        def run():
            since, most = self.clock() - max(1, min(int(days), 90)) * 86400, max(1, min(int(limit), 100))
            found = []
            for rel, path in self._notes():
                try:
                    changed = path.stat().st_mtime
                except OSError:
                    continue
                if changed >= since:
                    found.append((changed, rel, path))
            out, dropped, web = [], 0, 0
            for changed, rel, path in sorted(found, reverse=True):
                text = self._listed(rel, path)
                if text is None:
                    dropped += 1
                    continue
                if self._leave_out(rel, text, from_web):
                    web += 1
                    continue
                out.append({"path": rel, "modified": self.p.time(changed).isoformat(timespec="minutes")})
                if len(out) >= most:
                    break
            asked = question.to_read("see which notes changed lately", web=self._adds_web(from_web))
            return {"notes": out, "left_out_from_web": web}, {"results": len(out), "dropped": dropped, "web": web, "asked": asked}
        return self._call("recent", run)

    def tasks(self, status: Optional[str] = None, limit: int = 50, from_web: bool = False) -> dict[str, Any]:
        def run():
            wanted = {norm_key(s.strip()) for s in (status.split(",") if status else self.p["tasks.open_statuses"])} - {""}
            most, named = max(1, min(int(limit), 200)), self.p["tasks.status_property"]
            out, dropped, web = [], 0, 0
            for rel, path in self._notes(self.p["tasks.folder"]):
                text = self._listed(rel, path)
                values = fm.properties(text) if text is not None else {}
                if text is None or values is None:
                    dropped += 1
                    continue
                state = str(fm.shown(values.get(named)) or "")
                if norm_key(state) not in wanted:
                    continue
                if self._leave_out(rel, text, from_web):
                    web += 1
                    continue
                out.append({"path": rel, "title": path.stem, named: state,
                            **{k: fm.shown(values.get(k)) for k in self.p["tasks.show"]}})
                if len(out) >= most:
                    break
            asked = question.to_read("see a list of your tasks", web=self._adds_web(from_web))
            return {"tasks": out, "left_out_from_web": web}, {"results": len(out), "dropped": dropped, "web": web, "asked": asked}
        return self._call("tasks", run)

    # -- writing ---------------------------------------------------------------------------------------------------

    def _change(self, tool: str, rel: str, new_text: str, edit: Callable[[str], str], *, create: bool = False, base: str = "",
                show: Optional[question.Parts] = None, marked: Optional[Callable[[str], str]] = None, harmless: Callable[[], bool] = lambda: False) -> dict[str, Any]:
        """Every write. `show` is what the owner is asked about, if that is not the changed lines. `marked` is `edit` with
        the web mark in the new text; without it, the whole note gets the mark. `harmless`, asked after `edit`: too little
        text to mislead, and no long text lost. `base`: what a new note holds before the edit, from the owner. `new_text` is what the agent sent; `edit` turns the note, with "\\n" line
        ends, into the new one."""
        if not self._in_sync():
            raise Refused("not_in_sync", "the vault is not in sync right now; try again later")
        path = self._path(rel)
        self._allow(rel, "write", self.view.level(rel))
        if len(new_text.encode("utf-8", "surrogatepass")) > self.p["limits.write_bytes"]:   # before the patterns, which take time
            raise Refused("too_large", f"one write may hold {self.p['limits.write_bytes']} bytes (limits.write_bytes)")
        if re.search("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", new_text):
            raise Refused("bad_args", "the text holds a control character")
        if find_secret(self.p, new_text):
            raise Refused("secret", "the text seems to hold a secret, so it was not saved")
        if create:
            if path.exists():
                raise Refused("exists", f"{rel} exists already; use patch_note")
            self._check_new_name(rel)
        elif not path.is_file():
            raise Refused("not_found", f"{rel} does not exist")
        raw = None if create else _read(path)
        before = fm.lf(raw or base)
        known = create and not base or self._knows(rel, raw or "")
        self._allow(rel, "write", access.note_level(self.p, before))
        if tool not in ("capture", "daily_log"):        # those two show the agent nothing of the note, unless they fail
            self._note_web(rel, before)
        free = tool in self.p["web_caution.still_allowed_tools"] or self._in(rel, "web_caution.still_allowed")
        try:
            after = edit(before)
        except Refused as r:                            # the reason can name headings or properties of the note
            self._note_web(rel, before)
            if self._hidden(before) or not known and r.reason != "stale":
                raise Refused(r.reason, "the edit does not fit this note. The agent has not read the note as it is now, or may not read it. "
                                        "If you cannot read it, ask the user what is in it") from None
            raise
        after = fm.lf(after)
        careful = "" if self.p["web_caution.safe_values"] and harmless() else self._caution()
        if careful and not free and self.p["web_caution.other_writes"] == "refuse":
            raise Refused("web_caution", self._why_careful(careful))
        if after == before and not create:
            return {"path": rel, "changed": False}
        self._check_result(rel, before, after, create and not base)
        seen = False                                    # by the owner, who then vouches for the text
        if self.p[f"actions.{tool}"] == "ask" and not self._in(rel, "approval.no_question_in") or careful and not free:
            self._count(tool, only_check=True)
            lines = show or question.change(before, after, headings=not self._hidden(before))
            levels = list(question.WEB)
            asked, *stronger = (question.to_write(tool, rel, lines, min(self.p["approval.show_characters"], self._room), web=w, new=create and tool != "create_note")
                                for w in levels[levels.index(careful):])
            self._approve(asked, *(q.code for q in stronger))       # the caution may have ended while the owner was reading
            seen = asked.whole
        if self._planning:
            raise _Planned(None)
        mark = self.p["web_caution.mark"] if careful and not seen else ""
        if mark and marked:
            after = fm.lf(marked(before))
            self._check_result(rel, before, after, create and not base)
        elif mark and not self._clearly_web(rel, after):
            after = fm.add_mark(after, mark)
        after = self._stamp(after) if tool in ("patch_note", "set_properties") else after
        if raw and "\r\n" in raw and raw == before.replace("\n", "\r\n"):
            after = after.replace("\n", "\r\n")
        self._count(tool)
        saved = self._save_copy(tool, rel, raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        if (_read(path) if path.exists() else None) != raw:
            raise Refused("stale", "the note changed a moment ago; nothing was written, so try again")
        _write(path, after)
        if _read(path) != after:
            raise Refused("verify_failed", "the note does not hold what was written")
        if self.p["undo.method"] == "git":
            try:
                saved = self._commit(rel, f"{tool}: {rel}") or saved
            except (subprocess.SubprocessError, OSError):
                saved = ""                              # the write stands, and the log shows that the copy is missing
        out = {"path": rel, "changed": True, "undo": saved, **({"marked": mark} if mark else {})}
        self._reads.pop(rel, None)
        if known and not self._hidden(after):           # adding a line to a note is not a way to read it
            self._reads[rel] = sha256(after), self.clock()
            out["sha256"] = sha256(after)
        return out

    def _in(self, rel: str, option: str) -> bool:
        """In a folder where the owner is asked less, so it must be that folder and not one with nearly the same name."""
        return any(norm_key(rel).startswith(norm_key(f) + "/") and access.same_place(
            self.p["vault.folder"], f, "/".join(rel.split("/")[:f.count("/") + 1])) for f in self.p[option])

    def _tagged(self, text: str) -> str:
        """Text for the inbox or the daily note with the web mark at its end, or in front if something in it could hide the end."""
        tag, last = f"#{self.p['web_caution.mark']}", text.split("\n")[-1]
        if not re.search(r"%%|<!--|```|~~~", text) and not re.search(r"[`$<|\\]|^(?: {4}|\t)|^\s*(?:[-*_=]\s*)*$|^\[", last):
            return f"{text} {tag}"
        return f"{tag} {text}" if "\n" not in text and not re.match(r"\s|[-+*#>|~`]|\d+[.)]", text) else f"{tag}\n\n{text}"

    def _why_careful(self, level: str) -> str:
        tools, free = " and ".join(self.p["web_caution.still_allowed_tools"]), ", ".join(f"{f}/" for f in self.p["web_caution.still_allowed"])
        why = "text from the web was read a short time ago, so for now" if level == "read" else "you can read the web, so"
        only = " and ".join(filter(None, (tools, free and f"changes in {free}")))
        return f"{why} " + (f"only {only} are possible without the owner" if only else "nothing can be changed without the owner")

    def _in_sync(self) -> bool:
        flag = self.p["sync.ready_file"]
        if not flag:
            return True
        try:
            return time.time() - flag.stat().st_mtime <= self.p["sync.ready_file_max_age_seconds"]
        except OSError:
            return False

    def _locked(self, name: str) -> bool:
        """A property that the agent may not change: a private or web mark, or one from properties.locked."""
        s = squash(name)
        return s in self._marks() or any(fnmatchcase(s, squash(p)) for p in self.p["properties.locked"])

    def _marks(self) -> set[str]:
        return access.private_names(self.p) | {squash(n) for n in (*self.p["web_caution.properties"], self.p["web_caution.mark"]) if n}

    def _check_result(self, rel: str, before: str, after: str, create: bool) -> None:
        """The whole note after the edit. Two harmless pieces, or a piece next to old text, can make something else."""
        bad = active_content.problem(before, after, self._templates)
        if bad:
            raise Refused(f"active_content:{bad[0]}", bad[1])
        if not fm.readable(after) and fm.readable(before):
            raise Refused("bad_args", "the properties are not plain YAML. Write each name once, with no & or * references, "
                                      "and put a value in quotes if it holds a colon and a space or starts with a sign")
        if find_secret(self.p, after) and not find_secret(self.p, before):
            raise Refused("secret", "with this edit the note would seem to hold a secret")
        if create:
            if any(squash(k) in _PUBLISH and self._locked(k) and not {"false", "no", "off"} >= set(fm.words(v)) for k, v in fm.entries(after)):
                raise Refused("locked_property", "the agent may not publish a note (properties.locked)")
            return
        old, new = (Counter(e for e in fm.entries(t) if self._locked(e[0])) for t in (before, after))
        marks = self._marks()
        if old - new or any(name not in marks for name, _ in new - old) or self._is_web_note(rel, before) and not self._is_web_note(rel, after):
            raise Refused("locked_property", "the edit changes a property that the agent may not change (properties.locked, "
                                             "and the marks for private and web notes)")
        for folder, names in self.p["write.locked_sections"].items():
            if f"{norm_key(rel)}/".startswith(folder + "/"):        # a folder, or this note
                keys = set(map(note_patch.heading_key, names))
                kept = [[t[h.start:note_patch.section_end(t, h)].rstrip() for h in note_patch.headings(t)
                         if note_patch.heading_key(h.line) in keys] for t in (before, after)]
                if kept[0] != kept[1]:
                    raise Refused("locked_section", "the edit changes a section that the agent may not change (write.locked_sections)")

    def _check_new_name(self, rel: str) -> None:
        """A new name may not differ from an existing one only by capitals, unseen characters, or a dot or space at the
        end: phones and Windows would take the two for the same file."""
        def plain(name: str) -> str:
            return norm_key(re.sub(r"[ .]+(?=\.md\Z|\Z)", "", "".join(c for c in name if unicodedata.category(c) != "Cf")))

        if re.search(r'[*?"<>|]', rel):
            raise Refused("bad_path", 'a new name may not hold * ? " < > or |')
        folder = self.p["vault.folder"]
        for part in rel.split("/"):
            if any(unicodedata.category(c) == "Cf" and c != "\u200d" for c in part) or re.search(r"[ .](?:\.md)?\Z", part):
                raise Refused("bad_path", "the name holds an unseen character, or ends with a dot or a space")
            if folder.is_dir():
                names = [e.name for e in os.scandir(folder)]
                if part not in names and any(plain(n) == plain(part) for n in names):
                    raise Refused("exists", "a note or folder with almost the same name exists; use its exact name")
            folder = folder / part

    def _templates(self) -> list[str]:
        """Notes from the owner whose scripts may be copied. The agent cannot write there."""
        out = []
        for _, path in self._notes(self.p["content.template_folder"]) if self.p["content.template_folder"] else ():
            try:
                if not path.is_symlink():
                    out.append(_read(path))
            except (OSError, UnicodeDecodeError):
                continue
        return out

    def _stamp(self, text: str) -> str:
        """Set the owner's "last changed" property, if the note has one, in the kind that it has now."""
        name, now = self.p["properties.modified"], self.p.time(self.clock())
        old = (fm.properties(text) or {}).get(name)
        if not name or old is None:
            return text
        if isinstance(old, datetime):
            new = now.astimezone(old.tzinfo) if old.tzinfo else now.replace(tzinfo=None)
            new = new.replace(microsecond=0)
        else:
            new = now.date().isoformat() if isinstance(old, str) else now.date()
        try:
            return fm.change(text, {name: new}, keep_kind=True)
        except ValueError:
            return text

    def _count(self, tool: str, *, only_check: bool = False) -> None:
        """Count the write before it is made. The counts are in a file, so a restart does not clear them."""
        kind = "property_writes" if tool == "set_properties" else "writes"
        path = files.private_folder(self.p["vault.state_folder"]) / "limits.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            data = {}
        now, data = self.clock(), data if isinstance(data, dict) else {}
        times = data.get(kind) if isinstance(data.get(kind), list) else []
        times = [t for t in times if isinstance(t, (int, float)) and now - t < 86400]
        for span, seconds in (("hour", 3600), ("day", 86400)):
            most = self.p[f"limits.{kind}_per_{span}"]
            if most is not None and sum(now - t < seconds for t in times) >= most:
                raise Refused(f"limit_{span}", f"at most {most} writes in one {span} (limits.{kind}_per_{span})")
        if only_check:
            return
        files.write_private(path, json.dumps({**data, kind: [*times, now]}))

    def _save_copy(self, tool: str, rel: str, raw: Optional[str]) -> str:
        """Keep the note as it was. Without a copy there is no write."""
        if self.p["undo.method"] == "off" or raw is None:
            return ""
        try:
            if self.p["undo.method"] == "git":
                return self._commit(rel, f"before {tool}: {rel}")
            folder = self.p["vault.state_folder"] / "undo"
            name = self.p.time(self.clock()).strftime("%Y%m%d-%H%M%S-") + f"{time.time_ns() % 10**9:09d}"
            files.private_folder(folder).chmod(0o700)
            copy = folder / name / rel
            files.private_folder(copy.parent)
            files.write_private(copy, raw)
            for old in sorted(e for e in folder.iterdir() if e.is_dir())[:-self.p["undo.keep_copies"]]:
                shutil.rmtree(old, ignore_errors=True)
            return name
        except (subprocess.SubprocessError, OSError) as e:
            raise Refused("undo_failed", f"no copy could be kept ({type(e).__name__}), so nothing was written") from None

    def _commit(self, rel: str, message: str) -> str:
        """Commit one note, if it changed. The Git folder is in the state folder, so nothing extra lands in the vault."""
        gitdir, author = self.p["vault.state_folder"] / "git", self.p["undo.author"]
        base = ["git", f"--git-dir={gitdir}", f"--work-tree={self.p['vault.folder']}", "--literal-pathspecs",
                "-c", f"user.name={author}", "-c", "user.email=agent@localhost", "-c", "commit.gpgsign=false",
                "-c", "safe.directory=*", "-c", "core.quotepath=false", "-c", "core.autocrlf=false", "-c", f"core.hooksPath={os.devnull}"]

        def git(*args: str) -> str:
            return subprocess.run([*base, *args], check=True, capture_output=True, text=True, encoding="utf-8", timeout=60).stdout.strip()

        if not (gitdir / "HEAD").exists():
            files.private_folder(gitdir).chmod(0o700)
            subprocess.run(["git", "init", "-q", "--bare", str(gitdir)], check=True, capture_output=True, timeout=60)
            git("config", "core.autocrlf", "false")     # also for the owner's own revert, or Windows changes the line ends
            git("config", "core.bare", "false")
        git("add", "-f", "--", rel)
        if not git("status", "--porcelain", "--", rel):
            return ""
        git("commit", "-q", "-m", message, "--", rel)
        return git("rev-parse", "HEAD")

    @staticmethod
    def _edit(fn: Callable[..., str], *args: Any, **kwargs: Any) -> str:
        try:
            return fn(*args, **kwargs)
        except note_patch.PatchError as e:
            raise Refused(e.reason, e.message) from None
        except ValueError as e:                         # from frontmatter: its messages hold names, never values
            raise Refused("bad_args", str(e)) from None

    @staticmethod
    def _need_text(text: Any) -> str:
        if not isinstance(text, str) or not text.strip():
            raise Refused("bad_args", "there is no text to save")
        return text

    @staticmethod
    def _done(result: dict, text: str) -> tuple[dict, dict]:
        return result, {"changed": result["changed"], "undo": result.get("undo", ""), "bytes": len(text.encode()),
                        **({"from_web": True} if result.get("marked") else {})}

    def _add(self, note: str, heading: str, text: str) -> str:
        return (self._edit(note_patch.append_to_section, note, heading, text) if heading
                else self._edit(note_patch.append_at_end, note, text))

    def capture(self, text: str) -> dict[str, Any]:
        def run():
            one, now = " ".join(self._need_text(text).split()), self.p.time(self.clock())
            line = self.p["capture.format"].replace("{date}", now.strftime("%Y-%m-%d")).replace("{time}", now.strftime("%H:%M"))
            tagged = self._tagged(line.replace("{text}", one)) if not re.search("%%|<!--", one) else line.replace("{text}", f"#{self.p['web_caution.mark']} {one}")
            line = line.replace("{text}", one)

            def add(note: str, line: str = line) -> str:
                return self._add(note, self.p["capture.section"], line)

            rel, section = self.p["capture.note"], self.p["capture.section"]
            new = not os.path.lexists(self.p["vault.folder"] / rel)
            return self._done(self._change("capture", rel, line, add, create=new, base=self._with_heading("", section) if new else "",
                                           marked=lambda note: add(note, tagged),
                                           show=[("ADD", one)]), line)     # without the time, which goes on while the owner reads
        return self._call("capture", run)

    def daily_log(self, text: str, section: Optional[str] = None) -> dict[str, Any]:
        def run():
            body, allowed = fm.lf(self._need_text(text)).strip("\n"), self.p["daily.append_sections"]
            heading = allowed[0] if allowed else ""
            if section:
                wanted = note_patch.heading_key(section) if isinstance(section, str) else ""
                heading = next((h for h in allowed if note_patch.heading_key(h) == wanted), "")
                if not heading:
                    raise Refused("bad_args", "the agent may add only to: " + (", ".join(allowed) or "the end of the note"))
            day = self._day(None)
            rel = self.p.daily_note(day)
            new = self.p["daily.create_missing"] and not os.path.lexists(self.p["vault.folder"] / rel)
            return self._done(self._change("daily_log", rel, body, lambda note: self._add(note, heading, body), create=new,
                                           base=self._new_day(day, rel, heading) if new else "",
                                           marked=lambda note: self._add(note, heading, self._tagged(body))), body)
        return self._call("daily_log", run)

    def _new_day(self, day: date, rel: str, heading: str) -> str:
        """What the owner wants in a new daily note, with the heading that the text goes below."""
        text, template = "", self.p["daily.template"]
        if template:
            try:
                raw = _read(self._path(template))
                if access.closed_template(self.view, raw):
                    raise Refused("no_access", "the template is private")
                text = fm.lf(daily_template.fill(raw, day, Path(rel).stem, self.p.time(self.clock())))
            except (OSError, ValueError, Refused) as e:         # the owner sees the reason with check; it may quote the template
                raise Refused("no_template", "today's note does not exist, and its template cannot be used here. "
                                             "Ask the user to open today's note in Obsidian first") from e
        return self._with_heading(text, heading)

    @staticmethod
    def _with_heading(text: str, heading: str) -> str:
        if heading and note_patch.heading_key(heading) not in {note_patch.heading_key(h.line) for h in note_patch.headings(text)}:
            text = f"{text.rstrip()}\n\n".lstrip("\n") + (heading if re.match(r"#{1,6}\s", heading) else f"## {heading}") + "\n"
        return text

    def create_note(self, path: str, content: str) -> dict[str, Any]:
        def run():
            if not isinstance(content, str):
                raise Refused("bad_args", "content must be text")
            return self._done(self._change("create_note", path, content, lambda _: fm.lf(content), create=True), content)
        return self._call("create_note", run, path)

    def patch_note(self, path: str, base_sha256: str, patch: dict) -> dict[str, Any]:
        """All edits or none. If the note changed after it was read, only `append` and `replace` go ahead, because they
        name what they touch and keep the rest."""
        def run():
            sent = self._patch_text(patch)
            known = self._reads.get(path) if isinstance(path, str) else None
            if known is None or known[0] != base_sha256:
                raise Refused("stale", "read the note with read_note first, and pass the sha256 that it returns")
            small = not (patch.get("frontmatter") or patch.get("sections"))
            fresh = self.clock() - known[1] <= 60 * self.p["write.read_valid_minutes"]
            merge = small and fresh and self.p["write.if_note_changed"] == "merge"
            root, merged = self.p["vault.folder"], False

            def edit(note: str) -> str:
                nonlocal merged
                merged = sha256(_read(root / path)) != base_sha256
                # The note may have become private since the read, and its text must not reach an error message.
                if merged and not merge or self._hidden(note):
                    raise Refused("stale", "the note changed since it was read; read it again")
                return self._edit(self._patched, note, patch)

            result = self._change("patch_note", path, sent, edit)
            if merged:
                result["merged"] = True                 # other changes in the note were kept
            return self._done(result, sent)
        return self._call("patch_note", run, path)

    @staticmethod
    def _patch_text(patch: Any) -> str:
        """Check the shape, and give all text in the patch, which the write checks then see."""
        if (not isinstance(patch, dict) or not any(patch.get(p) for p in _PATCH_PARTS)
                or set(patch) - {*_PATCH_PARTS, *_PATCH_FLAGS}):
            raise Refused("bad_args", _PATCH_USAGE)
        out: list[str] = []
        for part in ("frontmatter", "sections", "append"):
            values = patch.get(part, {})
            if not isinstance(values, dict):
                raise Refused("bad_args", f"patch.{part} must be an object. {_PATCH_USAGE}")
            for k, v in values.items():
                out += [str(k), *map(str, v if isinstance(v, list) else [v])]
            keys = [note_patch.heading_key(str(k)) or str(k) for k in values] if part != "frontmatter" else []
            if len(keys) != len(set(keys)):
                raise Refused("bad_args", f"patch.{part} names the same heading twice")
        edits = patch.get("replace", [])
        if not isinstance(edits, list) or any(not isinstance(e, dict) or set(e) != {"old_text", "new_text"} for e in edits):
            raise Refused("bad_args", f"patch.replace must be a list of {{old_text, new_text}}. {_PATCH_USAGE}")
        if any(not isinstance(patch.get(flag, False), bool) for flag in _PATCH_FLAGS):
            raise Refused("bad_args", " and ".join(_PATCH_FLAGS) + " must be true or false")
        return "\n".join(out + [str(e["new_text"]) for e in edits])

    @staticmethod
    def _patched(note: str, patch: dict) -> str:
        create = patch.get("create_missing", False)
        if patch.get("frontmatter"):
            note = fm.change(note, patch["frontmatter"])
        for e in patch.get("replace") or []:
            note = note_patch.replace_text(note, e["old_text"], e["new_text"])
        for heading, body in (patch.get("sections") or {}).items():
            note = note_patch.replace_section(note, heading, body, create_missing=create,
                                              remove_subsections=patch.get("remove_subsections", False))
        for heading, body in (patch.get("append") or {}).items():
            note = note_patch.append_to_section(note, heading, body, create_missing=create)
        return note

    def set_properties(self, changes: list[dict], path: Optional[str] = None, day: Optional[str] = None) -> dict[str, Any]:
        """Change properties that a note already has, without a read first. All changes or none."""
        def run():
            if (path is None) == (day is None):
                raise Refused("bad_args", "pass path or day, and not both")
            if day is not None and not self.p["daily.path"]:
                raise Refused("bad_args", "day cannot be used: daily.path is not set")
            if not isinstance(changes, list) or not changes or any(
                    not isinstance(c, dict) or set(c) != {"property", "op", "value"} or not isinstance(c["property"], str)
                    or c["op"] not in ("set", "add", "remove") for c in changes):
                raise Refused("bad_args", "changes must be a list of {property, op, value}, where op is set, add or remove")
            values = [v for c in changes for v in (c["value"] if isinstance(c["value"], list) else [c["value"]])]
            sent = "\n".join([*(c["property"] for c in changes), *map(str, values)])
            report: dict[str, dict] = {}
            known = False

            def edit(note: str) -> str:
                nonlocal known
                known = self._knows(rel, _read(self.p["vault.folder"] / rel))
                if find_secret(self.p, note):           # the answer shows old values
                    raise Refused("secret", "the note is not served: it seems to hold a secret")
                now = fm.properties(note)
                if now is None:
                    raise Refused("bad_args", "the note has no properties, or they are not plain YAML")
                can = {k: v for k, v in now.items() if not self._locked(k) and fm.KEY.match(k)
                       and all(type(x) in (str, int, float, bool, date, type(None)) for x in (v if isinstance(v, list) else [v]))}
                new = dict(can)
                for c in changes:
                    if self._locked(c["property"]):
                        raise Refused("locked_property", "the agent may not change that property (properties.locked, and the "
                                                         "marks for private and web notes)")
                    if c["property"] not in can:
                        raise Refused("no_property", "the note has no such property that can be changed. It has: " + ", ".join(sorted(can)))
                    new[c["property"]] = self._new_value(now[c["property"]], new[c["property"]], c["op"], c["value"])
                updates = {k: v for k, v in new.items() if not fm.same(v, now[k])}
                report.update({k: {"old": fm.shown(now[k]), "new": fm.shown(v)} for k, v in updates.items()})
                return self._edit(fm.change, note, updates, keep_kind=True) if updates else note

            rel = path if path is not None else self.p.daily_note(self._day(day))
            result = self._change("set_properties", rel, sent, edit, harmless=lambda: self._harmless(values) and all(
                len(str(r["old"] or "")) <= 20 for r in report.values()))
            answer, log = self._done({k: v for k, v in {**result, "changes": report, "undo": result.get("undo", "")}.items() if k != "sha256"}, sent)
            if not known:       # an old value, the rest of a list, or that nothing changed would all say what the note holds
                answer = {"path": rel, "done": True, "values": "not shown, because the agent has not read this note as it is now"}
            return answer, log
        return self._call("set_properties", run, path)

    @staticmethod
    def _harmless(values: list) -> bool:
        """Numbers, yes or no, dates and a few short words cannot tell an agent what to do. English letters only: in some
        other scripts, twenty characters are a whole sentence."""
        words = [v for v in values if not isinstance(v, (bool, int, float))]
        return len(words) <= 3 and all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{0,20}", v) for v in words)

    @staticmethod
    def _new_value(first: Any, now: Any, op: str, value: Any) -> Any:
        """A property keeps its kind. `first` is the value in the note; an empty one takes any kind."""
        many = isinstance(value, list)
        if op == "set":
            if type(first) is date:
                if not isinstance(value, str) or not fm.is_plain_date(value):
                    raise Refused("bad_args", "this property holds a date: use YYYY-MM-DD")
                return date.fromisoformat(value)
            if first is None:
                return date.fromisoformat(value) if isinstance(value, str) and fm.is_plain_date(value) else value
            if type(first) is not type(value) and not {type(first), type(value)} <= {int, float}:
                raise Refused("bad_args", "set must keep the kind of value that the property has now")
            return now if many and fm.same(fm.shown(now), value) else value
        if many:
            raise Refused("bad_args", "add and remove take one item")
        if isinstance(now, list):
            rest = [x for x in now if not fm.same(fm.shown(x), value)]
            return rest if op == "remove" else now if len(rest) < len(now) else [*now, value]
        if op == "add":
            raise Refused("bad_args", "add works only on a list")
        return None if fm.same(fm.shown(now), value) else now
