"""The commands: `setup` asks a few questions and makes the settings, `serve` runs the server for one app on this computer,
`check` shows what the settings mean."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Optional

from . import __version__, access, core, daily_template, setup, window
from .frontmatter import TooMuchText, norm_key
from .policy import ENV, Policy, PolicyError, PolicyFile
from .privacy import find_secret
from .question import plain

_WORDS = {"none": "no access", "read": "read only", "write": "read and write"}

# What an owner should know about a value that protects less than the default.
_RISKS = (
    ("access.default", lambda v: v == "write", "the agent may change every folder that is not in the list, also new ones"),
    ("secrets.groups", lambda v: "tokens" not in v, "notes with keys and tokens are given to the agent"),
    ("secrets.groups", lambda v: "cards" not in v, "notes with card numbers are given to the agent"),
    ("secrets.password_word", lambda v: v == "off", "notes with a password in them are given to the agent"),
    ("web_caution.enabled", lambda v: not v, "a web page saved as a note could talk the agent into changing other notes"),
    ("web_caution.mark", lambda v: not v, "text from the web that the agent saves counts as your own text later"),
    ("undo.method", lambda v: v == "off", "a wrong edit cannot be taken back"),
    ("limits.writes_per_hour", lambda v: v is None, "an agent in a loop can change notes without a limit"),
)


def _find_policy(given: Optional[str]) -> PolicyFile:
    path = given or os.environ.get(ENV)
    if not path:
        raise PolicyError(f"say where the settings file is, with --policy or the variable {ENV}")
    return PolicyFile(Path(path).expanduser())


def _report(p: Policy) -> list[str]:
    view = access.view(p)
    out = [f"Vault: {p['vault.folder']}", f"State: {p['vault.state_folder']}", "", "What the agent may do"]
    rows = [(f"{f}/", view.level(f + "/x.md").name) for f, _ in access.walk(p["vault.folder"]) if f and "/" not in f]
    top = {norm_key(r[0].rstrip("/")) for r in rows}
    rows += [(shown, level if shown.lower().endswith(".md") else view.level(shown + "/x.md").name)
             for key, (level, shown) in p["access.folders"].items() if key not in top]
    rows.append(("anything else", p["access.default"]))
    if not p["write.enabled"]:
        rows = [(name, "read" if level == "write" else level) for name, level in rows]
    wide = max(len(name) for name, _ in rows)
    out += [f"  {name:<{wide}}  {_WORDS[level]}" for name, level in rows]
    off = core.tools(view)
    asks = [name for name, why in off.items() if not why and p[f"actions.{name}"] == "ask"]
    out += ["", "Tools"] + [f"  {name:<15} " + (f"not offered: {why}" if why else "offered, asks you first" if name in asks else "offered")
                            for name, why in off.items()]
    if asks:
        free = [f"{f}/" for f in p["approval.no_question_in"] if view.level(f + "/x.md").name == "write"]
        if free and p["write.enabled"]:
            out += [f"  In {', '.join(free)} the agent creates and changes notes without a question. See approval.no_question_in."]
        out += ["  Your app shows you the question. If it cannot, a window on your screen asks you."
                if p["approval.window"] and window.possible() else
                "  To ask you, the server needs an app that can show its question. In another app these tools do nothing."]

    if p["web_caution.enabled"]:
        out += ["", "Text from the web"] + ([
            "  The server is always careful, because most agents can search the web, and it cannot see that.",
            "  Your agent cannot search the web? Then you can set web_caution.always to off, and you are asked less often."] if p["web_caution.always"] else [
            f"  The server is careful for {p['web_caution.minutes']} minutes after the agent reads a note from the web.",
            "  It cannot see what the agent reads on the web itself. If your agent can search the web, set web_caution.always to on."])

    notes = [f"{name}: {text}" for name, risky, text in _RISKS if risky(p[name])]
    notes += [f"access.folders: there is no note {shown}, so this line protects nothing. A property in the note is safer, "
              "because it stays with the note" for key, (level, shown) in p["access.folders"].items()
              if key.endswith(".md") and level != "write" and not (p["vault.folder"] / shown).is_file()]
    if "content.template_folder" in p.given and p["content.template_folder"] and not (p["vault.folder"] / p["content.template_folder"]).is_dir():
        notes.append(f"content.template_folder: there is no folder {p['content.template_folder']}, so no script can be copied from a template")
    if p["daily.template"] and p["daily.create_missing"]:
        try:
            now, rel = p.time(time.time()), p["daily.template"]
            text = (p["vault.folder"] / rel).read_text(encoding="utf-8")
            if access.closed_template(view, text):
                raise ValueError("it is private, and the agent could read its text in the new note")
            daily_template.fill(text, now.date(), "x", now)
        except (OSError, ValueError) as e:
            why = "it cannot be read" if isinstance(e, (OSError, UnicodeDecodeError)) else e
            notes.append(f"daily.template: {rel} cannot be used, so daily_log cannot make today's note: {why}")
    if p["daily.append_sections"] and not p["daily.path"]:
        notes.append("daily.append_sections: has no effect without daily.path")
    if p["web_caution.always"] and "web_caution.always" in p.given and not p["web_caution.enabled"]:
        notes.append("web_caution.always: has no effect while web_caution.enabled is off")
    if notes:
        out += ["", "Good to know"] + [f"  {n}" for n in notes]
    new = access.new_folders(p)
    if view.missing:
        out += ["", "PROBLEM: a protected folder is gone or holds no notes: " + ", ".join(view.missing),
                "  Was it renamed? Then put the new name in access.folders. Until then, folders that are new stay closed to the agent.",
                "  New folders: " + (", ".join(new) or "none")]
    elif new:
        out += ["", "Folders since the last confirmed list: " + ", ".join(new)]
    return [plain(line) for line in out]


def _check(p: Policy, note: Optional[str], confirm: bool) -> int:
    if note:
        vault = core.Vault(lambda: p, emit=lambda line: None)
        try:
            path = vault._path(note)
        except core.Refused as e:
            raise PolicyError(e.message) from None
        level = vault.view.level(note)
        if path.is_file():
            try:
                inside = access.note_level(p, path.read_text(encoding="utf-8"))
            except TooMuchText:
                inside = access.Level("none", "its properties cannot be checked: too long with their & and * references filled in")
            level = level.at_most(inside.name, inside.why)
            if found := find_secret(p, path.read_text(encoding="utf-8")):
                level = level.at_most("none", f"it seems to hold a secret: {found}")
        why = level.why
        if level.name == "write" and not p["write.enabled"]:
            level, why = access.Level("read", ""), "write.enabled is off"
        print(f"{note}: {_WORDS[level.name]} ({why})" + ("" if path.is_file() else ". There is no such note yet"))
        return 0
    print("\n".join(_report(p)))
    if confirm:
        access.save_seen(p)
        print("\nThe folders of today are confirmed.")
    return 1 if access.view(p).missing else 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="guarded-vault-mcp", description=__doc__)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)
    setup.add_options(sub.add_parser("setup", help="answer a few questions, get a settings file, and add the server to your app"))
    serve = sub.add_parser("serve", help="run the server for one app on this computer (stdio)")
    check = sub.add_parser("check", help="show what the agent may read and change, and problems in the settings")
    for command in (serve, check):
        command.add_argument("--policy", help=f"the settings file; or set {ENV}")
    check.add_argument("--note", help="show the level of one note, and where it comes from")
    check.add_argument("--confirm-folders", action="store_true", help="confirm that you know all folders that exist now")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        if args.command == "setup":
            return setup.run(args, _report)
        source = _find_policy(args.policy)
        policy = source()
        if args.command == "check":
            return _check(policy, args.note, args.confirm_folders)
        access.first_start(policy)
    except PolicyError as e:
        print(f"guarded-vault-mcp: {e}", file=sys.stderr)
        return 2
    from .server import build

    build(core.Vault(source)).run("stdio")
    return 0
