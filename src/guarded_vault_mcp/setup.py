"""`setup`: a few questions, then the settings file, then the link to the app. Each answer can also be an option of the command.

It changes nothing in the vault, and nothing at all before the owner says yes."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from importlib import resources
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional, TypeVar

from . import access, obsidian
from .files import private_folder, write_private
from .frontmatter import norm_key
from .policy import APP, Policy, PolicyError, parse, vault_path
from .question import plain as _plain

T = TypeVar("T")
_PRIVATE = re.compile(r"\b(?:private|human[ -]?only|no[ -]?ai|secrets?|confidential|passwords?|medical|health|financ\w+|therapy|diary)\b")
_OTHERS = {                     # the answer: access.default, may the agent write, what the question says
    "read": ("read", True, "Read them. It adds and changes notes only in {places}"),
    "ask": ("write", True, "Read and change them. You approve each change outside {agent}/"),
    "closed": ("none", True, "Nothing. It sees only {places}"),
    "look": ("read", False, "Read them, and change nothing in the whole vault"),
}
_APPS = {"claude-code": "Claude Code", "claude-desktop": "Claude Desktop", "none": "Another app, or later"}


class Stop(Exception):
    """The owner said no, or there is nobody to answer."""


# -- the settings file ----------------------------------------------------------------------------------------------

def _yaml(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    return json.dumps(value, ensure_ascii=False)         # a JSON text or list is YAML too


def fill_in(values: dict[str, Any]) -> str:
    """The settings file with all its explanations, and these values, by full name such as "access.folders.none"."""
    out, at, left = [], [], dict(values)
    for line in resources.files(__package__).joinpath("settings.yaml").read_text(encoding="utf-8").splitlines():
        if m := re.match(r"( *)(?:# )?([a-z_]+):(?: |$)", line):
            at = [*at[:len(m[1]) // 2], m[2]]
            if (name := ".".join(at)) in left:
                about = re.search(r"\s# (?:example\. ?)?(.*)$", line[m.end():])
                line = f"{m[1]}{m[2]}: {_yaml(left.pop(name))}"
                line = f"{line:<33} # {about[1]}" if about and about[1] and about[1] != "example" else line
        out.append(line)
    if left:
        raise KeyError(", ".join(left))
    return "\n".join(out) + "\n"


def _settings(values: dict[str, Any], vault: Path) -> tuple[str, Policy]:
    text = fill_in(values)
    policy = parse(text.encode("utf-8"))
    if not policy["vault.folder"].is_dir() or not policy["vault.folder"].samefile(vault):       # a $ or % in its name
        raise PolicyError(f"the settings cannot hold the name of this folder: {vault}")
    return text, policy


def _config_folder() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
    elif sys.platform == "darwin":
        base = home / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return base / APP


def _slug(vault: Path) -> str:
    return re.sub(r"[^a-z0-9]+", "-", norm_key(vault.name))[:30].strip("-") or "vault"


def _settings_path(vault: Path) -> Path:
    """One file for each vault. Two vaults can have the same name."""
    for n in range(1, 100):
        path = _config_folder() / (_slug(vault) + (f"-{n}" if n > 1 else "") + ".yaml")
        try:
            if not path.exists() or parse(path.read_bytes())["vault.folder"].resolve() == vault.resolve():
                return path
        except (OSError, PolicyError):
            return path                                 # it needs a yes before it is replaced
    raise PolicyError("say where the settings file goes, with --policy")


def _keep_old(path: Path) -> Optional[Path]:
    if not path.exists():
        return None
    old = path.with_name(f"{path.name}.{time.strftime('%Y%m%d-%H%M%S')}.old")
    write_private(old, path.read_bytes().decode("utf-8", "surrogateescape")) if _is_text(path) else shutil.copyfile(path, old)
    return old


def _is_text(path: Path) -> bool:
    try:
        path.read_bytes().decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


# -- the app --------------------------------------------------------------------------------------------------------

class Link(NamedTuple):
    done: bool
    text: str


def _start(policy_file: Path) -> list[str]:
    """How an app starts the server. -P: a file in the folder of the app must not count as a part of this program."""
    return [sys.executable, "-P", "-m", __package__, "serve", "--policy", str(policy_file)]


def _will_vanish() -> bool:
    """uvx and pipx run keep a program only for a while."""
    where = Path(sys.prefix).as_posix()
    return bool(re.search(r"/(?:archive|environments|builds)-v\d+/|/pipx/(?:\.cache|cache)/", where + "/"))


def _by_hand(name: str, start: list[str]) -> str:
    return json.dumps({"mcpServers": {name: {"command": start[0], "args": start[1:]}}}, indent=2, ensure_ascii=False)


def _shown(command: list[str]) -> str:
    if os.name != "nt":
        return shlex.join(command)
    return subprocess.list2cmdline(command).replace(" -- ", ' "--" ', 1)     # PowerShell keeps a bare -- for itself


def _claude_code(name: str, start: list[str]) -> Link:
    command = ["claude", "mcp", "add", "--scope", "user", "--transport", "stdio", name, "--", *start]
    found = shutil.which("claude")
    if not found or found.lower().endswith((".cmd", ".bat", ".ps1")):       # Windows reads the text of a .cmd call in its own way
        return Link(False, "Run this command to add the server to Claude Code:\n  " + _shown(command))
    try:
        run = subprocess.run([found, *command[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return Link(False, f"Claude Code did not answer ({type(e).__name__}). Run this command:\n  {_shown(command)}")
    if run.returncode:
        said = (run.stderr or run.stdout).strip()[:500]
        return Link(False, f"Claude Code did not add the server. It said:\n  {said}\n"
                           f"Is the name {name} in use for something else? Then run setup again with --name.\nThe command was:\n  {_shown(command)}")
    return Link(True, f"Claude Code has the new server {name}. Start a new session to use it.\n"
                      "Claude Code can also open files by itself, and these limits do not count then. Do not start it in your vault, and\n"
                      "say no if it wants to open a file there.")


def _desktop_file() -> Optional[Path]:
    """The settings of Claude Desktop, if it is certain which file the app reads."""
    if sys.platform == "darwin":
        folder = Path.home() / "Library/Application Support/Claude"
    elif sys.platform == "win32":
        folder = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "Claude"
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        if any((local / "Packages").glob("Claude_*")):      # this kind of installation can read another file
            return None
    else:
        return None
    return folder / "claude_desktop_config.json" if folder.is_dir() else None


def _claude_desktop(name: str, start: list[str]) -> Link:
    by_hand = ("In Claude Desktop, open Settings, Developer, Edit Config. Add this to the file, and start the app again:\n" + _by_hand(name, start))
    file = _desktop_file()
    if not file:
        return Link(False, by_hand)
    file = file.resolve()                                   # a link stays a link
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig") or "{}") if file.exists() else {}
        servers = data.setdefault("mcpServers", {})
        entry = {"command": start[0], "args": start[1:]}
        if not isinstance(servers, dict):
            raise ValueError
        if servers.get(name, entry) != entry:
            return Link(False, f"Claude Desktop has another server with the name {name}, so nothing was changed there. "
                               "Run setup again with --name.")
        if name not in servers:
            servers[name] = entry
            text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
            _keep_old(file)
            write_private(file, text)
    except (OSError, ValueError, AttributeError, RecursionError):
        return Link(False, f"The settings of Claude Desktop could not be changed ({file}).\n{by_hand}")
    return Link(True, f"Claude Desktop has the new server {name}. Quit the app completely, and open it again.")


def _link(app: str, name: str, policy_file: Path) -> Link:
    start = _start(policy_file)
    if app != "none" and _will_vanish():
        return Link(False, "This copy of the program is a temporary one, so no app was changed. Install it, for example with uv tool install, "
                           "and run setup again.")
    if app == "claude-code":
        return _claude_code(name, start)
    if app == "claude-desktop":
        return _claude_desktop(name, start)
    return Link(True, "To use the vault in an app, add this server to it. Many apps take this text:\n" + _by_hand(name, start))


# -- the questions --------------------------------------------------------------------------------------------------

def _count(notes: int) -> str:
    return f"{notes} note" + "s" * (notes != 1)


class Notes:
    """The folders of the vault, and how many notes each one holds, with all below it."""

    def __init__(self, vault: Path):
        self.count: dict[str, int] = {}
        self.names: dict[str, str] = {}
        for rel, notes in access.walk(vault):
            parts = rel.split("/") if rel else []
            for n in range(1, len(parts) + 1):
                self.count["/".join(parts[:n])] = self.count.get("/".join(parts[:n]), 0) + len(notes)
            for one in [rel, *(f"{rel}/{note}" if rel else note for note in notes)]:
                self.names[norm_key(one)] = one
        self.top = [f for f in self.count if "/" not in f]

    def find(self, name: str) -> str:
        """The folder or note as it is written in the vault."""
        try:
            wanted = vault_path(name)
        except ValueError:
            raise ValueError(f"The settings cannot hold the name {_plain(name)!r}. Rename that folder first") from None
        if found := self.names.get(norm_key(wanted)):
            if self.count.get(found, 1):
                return found
            raise ValueError(f"{_plain(found)} holds no notes yet, so the server could not tell when it is renamed. "
                             "Put a note in it first, or choose without it")
        near = [f for f in self.names.values() if norm_key(f.rsplit("/", 1)[-1]) == norm_key(wanted)]
        raise ValueError(f"There is no folder or note {_plain(wanted)}" + (f". Do you mean {_plain(near[0])}?" if near else ""))


class Talk:
    def __init__(self, yes: bool, out: Any):
        self.yes, self.out = yes, out

    def say(self, text: str = "") -> None:
        print(text, file=self.out, flush=True)

    def ask(self, text: str, hint: str, default: str, read: Callable[[str], T]) -> T:
        """Ask until the answer can be used. With --yes, the default is the answer."""
        self.say(f"\n{text}")
        while True:
            if self.yes:
                self.say(f"[{hint}] ")
                return read(default)
            print(f"[{hint}] ", end="", file=self.out, flush=True)
            try:
                answer = input().strip()
            except EOFError:
                raise Stop("There was no answer. To take the suggested answers, use --yes") from None
            try:
                return read(answer or default)
            except ValueError as e:
                self.say(f"{e}.")

    def yes_no(self, text: str, default: bool = True) -> bool:
        def read(answer: str) -> bool:
            if answer.lower() not in ("y", "yes", "n", "no"):
                raise ValueError("Answer y or n")
            return answer.lower().startswith("y")
        return self.ask(text, "Y/n" if default else "y/N", "y" if default else "n", read)

    def choose(self, text: str, options: dict[str, str]) -> str:
        names = list(options)

        def read(answer: str) -> str:
            if not answer.isascii() or not answer.isdigit() or not 1 <= int(answer) <= len(names):
                raise ValueError(f"Answer with a number from 1 to {len(names)}")
            return names[int(answer) - 1]
        return self.ask("\n".join([text, *(f"  {n}. {options[name]}" for n, name in enumerate(names, 1))]), "1", "1", read)


def _folder(answer: str) -> Path:
    """A folder as people type, paste or drag it into a terminal."""
    if len(answer) > 1 and answer[0] == answer[-1] and answer[0] in "\"'":
        answer = answer[1:-1]
    try:
        path = Path(answer).expanduser()
        if not path.is_dir() and os.name != "nt" and "\\" in answer:
            path = Path(re.sub(r"\\(.)", r"\1", answer)).expanduser()
        if answer and path.is_dir():
            return path.resolve()
    except (OSError, ValueError, RuntimeError):         # RuntimeError: ~ with the name of nobody
        pass
    raise ValueError(f"There is no folder {_plain(answer)}")


def _ask_vault(talk: Talk) -> Path:
    here = obsidian.app_vault(Path.cwd())
    known = list(dict.fromkeys([*([here] if here else []), *obsidian.vaults()]))[:9]
    if talk.yes and len(known) != 1:
        raise PolicyError("say where the notes are, with --vault")

    def read(answer: str) -> Path:
        if answer.isascii() and answer.isdigit() and 1 <= int(answer) <= len(known):
            return known[int(answer) - 1]
        return _folder(answer)
    lines = ["Where are your notes?", *(f"  {n}. {_plain(v)}" for n, v in enumerate(known, 1)),
             "Type a number, or the path of another folder." if known else "Type or paste the path of the folder."]
    vault = talk.ask("\n".join(lines), "1" if known else "path", "1" if known else "", read)
    if not (vault / ".obsidian").is_dir() and not talk.yes_no("Obsidian has not opened this folder yet. Is it the right one?", False):
        return _ask_vault(talk)
    return vault


def _ask_private(talk: Talk, notes: Notes) -> list[str]:
    looks = [f for f in notes.top if notes.count[f] and _PRIVATE.search(re.sub(r"[\W_]+", " ", norm_key(f)))]
    hint = ", ".join(str(notes.top.index(f) + 1) for f in looks) or "none"

    def read(answer: str) -> list[str]:
        if answer.lower() in ("none", "no", "0"):
            return []
        try:
            return [notes.find(answer)]                 # a name can hold a comma
        except ValueError:
            parts = [p.strip() for p in answer.split(",") if p.strip()]
            if len(parts) < 2 and not (answer.isascii() and answer.isdigit()):
                raise
        found = []
        for part in parts:
            if part.isascii() and part.isdigit() and norm_key(part) not in notes.names:
                if not 1 <= int(part) <= len(notes.top):
                    raise ValueError(f"There is no number {part} in the list")
                part = notes.top[int(part) - 1]
            found.append(notes.find(part))
        return list(dict.fromkeys(found))
    wide = max([len(_plain(f)) for f in notes.top] or [0])
    lines = ["Which folders must the agent never see?",
             *(f"  {n:>2}. {_plain(f):<{wide}}  {_count(notes.count[f])}" + ("   looks private" if f in looks else "") for n, f in enumerate(notes.top, 1)),
             "Type numbers or names with a comma between them, or none. A folder in a folder works too: Work/Clients"]
    while True:
        private = talk.ask("\n".join(lines), hint, hint, read)
        # Someone who types one more number can think that the suggested ones stay.
        left = [f for f in looks if not _within(f, private)]
        if not left or talk.yes_no(f"The agent can then see {', '.join(map(_plain, left))}. Is that right?", False):
            return private


def _within(rel: str, folders: list[str]) -> bool:
    return any(norm_key(f"{rel}/").startswith(norm_key(f"{f}/")) for f in folders)


def _agent_folder(name: str, notes: Notes, closed: list[str], *, used: bool = False) -> str:
    try:
        name = vault_path(name)
    except ValueError:
        raise ValueError(f"The settings cannot hold the name {_plain(name)!r}") from None
    name = notes.names.get(norm_key(name), name)
    if name.lower().endswith(".md"):
        raise ValueError("This must be a folder")
    if any(part.startswith(".") for part in name.split("/")):
        raise ValueError("Obsidian does not show a folder that starts with a dot")
    if _within(name, closed):
        raise ValueError(f"{_plain(name)} is private, or for templates")
    if notes.count.get(name) and not used:
        raise ValueError(f"{_plain(name)} holds {_count(notes.count[name])} already. The agent could change them without a question")
    return name


def _own_folder(talk: Talk, notes: Notes, closed: list[str]) -> str:
    try:
        return _agent_folder("Agent", notes, closed)
    except ValueError as e:
        free = next(name for name in ("AI agent", *(f"AI agent {n}" for n in range(2, 999)))
                    if not notes.count.get(notes.names.get(norm_key(name), name)) and not _within(name, closed))

        def read(answer: str) -> str:
            if answer.lower() == "same":
                return _agent_folder("Agent", notes, closed, used=True)
            return _agent_folder(answer, notes, closed)
        return talk.ask(f"The agent needs a folder of its own, where it can write without a question.\n{e}.\n"
                        "Type a name for a new folder, or same if these are the agent's notes.", free, free, read)


def _values(vault: Path, notes: Notes, has: obsidian.Habits, private: list[str], others: str, agent: str, web: bool) -> tuple[dict[str, Any], list[str]]:
    """The settings from the answers and from Obsidian, and what the owner should know about them."""
    default, write, _ = _OTHERS[others]
    good, know = lambda rel: rel and not _within(rel, private), []       # noqa: E731
    daily = has.daily_path if good(has.daily_path) else ""
    at = daily.split("{")[0].rpartition("/")[0]
    inbox = _inbox(notes, private)
    places = [p for p in dict.fromkeys([agent, inbox, at]) if p] if write else []
    if has.daily_format:
        know.append(f"Your daily notes have a date format that this program does not know yet ({_plain(has.daily_format)}), so the agent does not get "
                    "the tools for them.")
    elif daily and not at and write and default != "write":
        know.append("Your daily notes are not in a folder of their own, so the agent cannot add to them. "
                    "In Obsidian, you can choose a folder under Settings, Daily notes.")
    values: dict[str, Any] = {
        "vault.folder": vault.as_posix(), "access.default": default, "access.folders.none": [_shown_as(p) for p in private],
        "access.folders.write": [_shown_as(p) for p in places],
        "write.enabled": write, "content.template_folder": _shown_as(has.templates[0]) if has.templates else "",
        "daily.path": daily, "capture.note": f"{inbox or agent}/" + ("Capture.md" if inbox else "Inbox.md")}
    # The settings know one template folder. Another one is read only.
    if more := [t for t in has.templates[1:] if notes.count.get(t) and good(t) and not _within(t, places)]:
        values["access.folders.read"] = [_shown_as(t) for t in more] if default != "none" else []
    if daily and good(has.daily_template):
        values["daily.template"] = has.daily_template
    if good(has.tasks):
        values["tasks.folder"] = _shown_as(has.tasks)
        if has.task_status:
            values["tasks.status_property"] = has.task_status
        if has.open_statuses:
            values["tasks.open_statuses"] = list(has.open_statuses)
    if agent != "Agent":
        values["approval.no_question_in"] = values["web_caution.still_allowed"] = [_shown_as(agent)]
    if not web:
        values["web_caution.always"] = False
    return values, know


def _shown_as(rel: str) -> str:
    return rel if rel.lower().endswith(".md") else f"{rel}/"


def _inbox(notes: Notes, private: list[str]) -> str:
    return next((f for f in notes.top if re.sub(r"[\W\d_]+", "", norm_key(f)) == "inbox" and not _within(f, private)
                 and re.fullmatch(r"[^*:]*\S", f) and f == f.strip()), "")


def run(args: Any, report: Callable[[Policy], list[str]]) -> int:
    talk = Talk(args.yes, sys.stderr if args.dry_run else sys.stdout)
    try:
        return _run(args, talk, report)
    except (Stop, KeyboardInterrupt) as e:
        talk.say(f"\n{e or 'Stopped'}. Nothing was changed.")
        return 1
    except ValueError as e:                             # from an option of the command
        raise PolicyError(str(e)) from None


def _run(args: Any, talk: Talk, report: Callable[[Policy], list[str]]) -> int:
    talk.say("This makes the settings for one vault. Press Enter to take the answer between [ ].\nNothing is changed before you say yes at the end.")
    vault = _folder(args.vault) if args.vault else _ask_vault(talk)
    file = (Path(args.policy).expanduser().absolute() if args.policy else _settings_path(vault))
    if file.resolve().is_relative_to(vault):
        raise PolicyError(f"the settings file must not be in the vault, where the agent could change it: {file}")
    notes, has = Notes(vault), obsidian.habits(vault)
    private = list(dict.fromkeys(notes.find(p) for p in args.private)) if args.private is not None else _ask_private(talk, notes)
    closed = [*private, *has.templates]
    probe = "Agent" if not (args.agent_folder or notes.count.get("Agent")) else args.agent_folder or "its own folder"
    places = ", ".join(_shown_as(p) if p != "its own folder" else p for p in dict.fromkeys(
        filter(None, (probe, _inbox(notes, private), "" if _within(has.daily_path, private) else has.daily_path.split("{")[0].rpartition("/")[0]))))
    others = args.others or talk.choose("What may the agent do with your other notes?", {
        name: text.format(places=places, agent=probe) for name, (_, _, text) in _OTHERS.items()})
    writes = _OTHERS[others][1]
    agent = (_agent_folder(args.agent_folder, notes, closed, used=True) if args.agent_folder else _own_folder(talk, notes, closed) if writes else "Agent")
    web = args.web == "yes" if args.web else not writes or talk.yes_no(
        "Can your agent search the web, or open web pages?\nA web page can hold hidden instructions. With yes, you are asked before the agent changes "
        f"your notes outside {_shown_as(_plain(agent))}\nIf you are not sure, answer yes.")
    app = args.app or ("none" if args.yes else talk.choose("Which app do you use?", _APPS))

    values, know = _values(vault, notes, has, private, others, agent, web)
    text, policy = _settings(values, vault)
    if args.dry_run:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")        # it goes to a file, and Windows would change the letters
        print(text, end="")
        return 0
    talk.say("\n" + "\n".join(report(policy)))
    if know:
        talk.say("\nAbout your vault\n" + "\n".join(f"  {k}" for k in know))
    if file.exists() and not args.replace:
        if args.yes:
            raise PolicyError(f"there are settings already: {file}. Use --replace to make new ones. The old file is kept")
        talk.say(f"\nThere are settings already: {file}\nIf you say yes, new ones take their place, without the changes that you made by hand. The old file is kept next to it.")
    if not talk.yes_no(f"Save these settings to {file}?" + ("" if app == "none" else f" And add the server to {_APPS[app]}?"), not file.exists() or args.replace):
        raise Stop("You said no")
    try:
        private_folder(file.parent)
        old = _keep_old(file)
        write_private(file, text)
        access.save_seen(policy)
    except OSError as e:
        raise PolicyError(f"cannot save the settings to {file} ({type(e).__name__})") from None
    talk.say(f"\nSaved: {file}" + (f"\nThe old settings: {old}" if old else ""))
    link = _link(app, args.name or (_slug(vault) if "vault" in _slug(vault) else f"vault-{_slug(vault)}"), file)
    talk.say(f"\n{link.text}")
    talk.say("\nTo change something later, open the settings file. Each option has an explanation there. To see what it means:\n  "
             + _shown([sys.executable, "-P", "-m", __package__, "check", "--policy", str(file)])
             + "\nTo close one note to the agent, give it the property no_ai: true.")
    return 0 if link.done else 1


def add_options(ap: Any) -> None:
    ap.add_argument("--vault", help="the folder with your notes")
    ap.add_argument("--private", action="append", metavar="FOLDER", help="a folder or note that the agent never sees; may be used more than once")
    ap.add_argument("--others", choices=list(_OTHERS), help="your other notes: read; ask (read, and change after your yes); closed; look (change nothing at all)")
    ap.add_argument("--agent-folder", metavar="FOLDER", help="where the agent writes without a question (Agent)")
    ap.add_argument("--web", choices=["yes", "no"], help="can the agent search the web?")
    ap.add_argument("--app", choices=list(_APPS), help="add the server to this app")
    ap.add_argument("--name", type=_name, help="the name of the server in the app")
    ap.add_argument("--policy", help="where the settings file goes")
    ap.add_argument("--replace", action="store_true", help="replace settings that exist; the old file is kept")
    ap.add_argument("--yes", action="store_true", help="ask nothing: take the suggested answer for each option that is not given")
    ap.add_argument("--dry-run", action="store_true", help="only print the settings file")


def _name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", value):
        raise ValueError
    return value
