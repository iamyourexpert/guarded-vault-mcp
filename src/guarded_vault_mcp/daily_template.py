"""Fill in the owner's template for a new daily note. It runs nothing: it knows the placeholders of Obsidian's own daily
notes and the few Templater commands that give a date or the name of the note. Anything else is a ValueError, because a
half-filled template in the daily note is worse than none."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

_DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
_MONTHS = "January February March April May June July August September October November December".split()
_PART = re.compile(r"\[([^\]]*)\]|YYYY|YY|MMMM|MMM|MM|M|DD|Do|D|dddd|ddd|GGGG|WW|W|HH|H|mm|([A-Za-z]+)|[^A-Za-z\[]+|\[")
_CORE = re.compile(r"\{\{\s*(date|time|title)\s*(?::([^{}\n]*))?\}\}", re.I)
_TEMPLATER = re.compile(r"<%(.*?)%>", re.S)
_DATE = re.compile(r"""tp\.date\.(now|tomorrow|yesterday)\(\s*(?:(["'])(?P<format>[^"'\n]*)\2\s*
    (?:,\s*(?P<days>[+-]?\d{1,4})\s*(?:,\s*tp\.file\.title\s*,\s*(["'])YYYY-MM-DD\5\s*)?)?)?\)""", re.X)


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 < n % 100 < 14 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def show(when: datetime, pattern: str) -> str:
    """A date in the way that Obsidian writes it, with English names."""
    def part(m: re.Match[str]) -> str:
        if m[1] is not None:
            return m[1]
        if m[2]:
            raise ValueError(f"the date format {pattern!r} is not known here")
        iso, name, month = when.isocalendar(), _DAYS[when.weekday()], _MONTHS[when.month - 1]
        return {"YYYY": f"{when.year:04d}", "YY": f"{when.year % 100:02d}", "MMMM": month, "MMM": month[:3], "MM": f"{when.month:02d}",
                "M": str(when.month), "DD": f"{when.day:02d}", "Do": _ordinal(when.day), "D": str(when.day), "dddd": name, "ddd": name[:3],
                "GGGG": f"{iso.year:04d}", "WW": f"{iso.week:02d}", "W": str(iso.week), "HH": f"{when.hour:02d}", "H": str(when.hour),
                "mm": f"{when.minute:02d}"}.get(m[0], m[0])
    return _PART.sub(part, pattern)


def fill(text: str, day: date, name: str, now: datetime) -> str:
    """`name` is the name of the new note, without its folder and .md."""
    when = datetime.combine(day, now.time())

    def core(m: re.Match[str]) -> str:
        what = m[1].lower()
        return name if what == "title" else show(when, m[2] or ("YYYY-MM-DD" if what == "date" else "HH:mm"))

    def templater(m: re.Match[str]) -> str:
        command = m[1].strip()
        if command == "tp.file.title":
            return name
        if re.fullmatch(r"tp\.file\.cursor\(\s*\d*\s*\)", command):
            return ""
        d = _DATE.fullmatch(command)
        if not d or d[1] != "now" and d["days"]:
            raise ValueError(f"the template holds a command that only Templater can run: <%{m[1][:60]}%>")
        days = {"now": int(d["days"] or 0), "tomorrow": 1, "yesterday": -1}[d[1]]
        return show(when + timedelta(days=days), d["format"] or "YYYY-MM-DD")

    out = _CORE.sub(core, _TEMPLATER.sub(templater, text))
    if "<%" in out or "{{" in out:
        raise ValueError("the template holds a placeholder that is not known here")
    return out
