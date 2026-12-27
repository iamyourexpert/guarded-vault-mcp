"""Find secrets and personal numbers in a note, by pattern. Patterns miss things: this is a safety net, not a guarantee."""

from __future__ import annotations

import hashlib
import re
from typing import Optional

from .frontmatter import lf
from .policy import Policy

_TOKENS = [
    ("aws_access_key",    re.compile(r"A[KS]IA[0-9A-Z]{16}")),
    ("aws_secret_key",    re.compile(r"(?<![A-Za-z0-9/+=])(?=[A-Za-z0-9/+=]{0,39}[A-Z])(?=[A-Za-z0-9/+=]{0,39}[a-z])[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])")),
    ("github_token",      re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}")),
    ("github_fine_token", re.compile(r"github_pat_[A-Za-z0-9_]{40,}")),
    ("anthropic_key",     re.compile(r"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai_key",        re.compile(r"(?<![A-Za-z0-9])sk-(?:(?:proj|svcacct|admin)-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,})")),
    ("age_secret_key",    re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{50,}", re.IGNORECASE)),
    ("telegram_token",    re.compile(r"(?<![\d:])\d{8,10}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
    ("google_api_key",    re.compile(r"AIza[0-9A-Za-z\-_]{30,}")),
    ("cloudflare_token",  re.compile(r"cf[a-z]{2,5}_[A-Za-z0-9]{30,}")),
    ("gitlab_token",      re.compile(r"glpat-[A-Za-z0-9_-]{20,}")),
    ("huggingface_token", re.compile(r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}")),
    ("google_secret",     re.compile(r"GOCSPX-[A-Za-z0-9_-]{20,}")),
    ("slack_webhook",     re.compile(r"hooks\.slack\.com/services/\w+/\w+/\w+")),
    ("address_password",  re.compile(r"://[^\s/:@<>]{1,60}:[^\s/:@<>{}$]{1,80}@")),
    ("slack_token",       re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("stripe_live_key",   re.compile(r"[sr]k_live_[A-Za-z0-9]{20,}")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----")),
    ("jwt",               re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    # A bare one is most likely a checksum or a Git commit, so a word before it must say what it is.
    ("long_hex_secret",   re.compile(r"(?:(?:(?<![a-z])|api|access|private|secret)key|token|secret|seed|salt|psk|credentials?|bearer|auth|hmac)s?(?![a-z])[^\n]{0,60}(?:\n[^\n0-9a-f]{0,20}){0,3}"
                                     r"(?<![a-f0-9])[a-f0-9]{32,}(?![a-f0-9])", re.I)),
]
_INDIA = [
    ("aadhaar_like",      re.compile(r"(?<!\d)(?<!\d\s)\d{4}\s?\d{4}\s?\d{4}(?!\s?\d)")),
    ("pan_like",          re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
]

# A card number: a start and a length that card companies use, and the right check digit. Without the start, one in ten
# of all long numbers would count, also book numbers and time stamps.
_DIGITS = re.compile(r"\d+(?:[ \u00a0-]{1,3}\d+)*")
_CARD = re.compile(r"""4\d{12}(?:\d{3}){0,2} | (?:5[1-5]\d\d|222[1-9]|22[3-9]\d|2[3-6]\d\d|27[01]\d|2720)\d{12} | 3[47]\d{13}
    | 3(?:0[0-5]|[68]\d)\d{11} | (?:352[89]|35[3-8]\d)\d{12} | (?:50|5[6-8]|6\d|8[12])\d{14}(?:\d{3})?""", re.X)
_TIMES = re.compile(r"(?:(?:[01]\d|2[0-3])[0-5]\d){4}")

# A password with its value. The word alone passes, so a note about password managers can be read. What follows
# the word may hold Markdown marks, a table bar or a line break. After "is" or "was", an ordinary word is not a value.
_GAP = r"[ \t*_`'\"~\])>]{0,20}"
_PASSWORD = re.compile(
    r"pass(?:word|wd|phrase|code)s?" + _GAP + r"(?:\([^()\n]{0,60}\)" + _GAP + r")?"
    r"(?:(?:[:=|]|-{1,2}>|\u2192|[ \t][-\u2013\u2014][ \t])[ \t]*(?:\n[ \t]*)?" + _GAP +
    r"(?:[-+][ \t])?" + _GAP + r"(?P<value>[^\s*_`'\"|<>\[\](){}#]\S*)"
    r"|[ \t](?:is|was)(?:[ \t]+(?:now|still|set[ \t]+to))?[ \t]*:?" + _GAP + r"(?P<word>[^\s*_`'\"]+))",
    re.IGNORECASE)
_NOT_A_PASSWORD = frozenset("""a an the in on at by for from to of and or not never no only always also just now
    required needed optional missing empty blank wrong incorrect correct right invalid valid weak strong short long safe
    unsafe secure insecure known unknown unique different same shared common old new changed reset updated rotated
    expired stored saved kept held written hidden masked hashed encrypted set used reused asked sent typed entered
    accepted refused rejected working broken lost forgotten leaked compromised see it this that your my their
    what which when where why how if because""".split())
# "Password: see Bitwarden" says where it is. Only plain words may follow; a passphrase is made of words, so it always counts.
_WHERE = re.compile(r"(?:see|ask|stored|saved|kept|held|managed|rotate|change|update|reset|use|check|none|unknown|required|needed|optional"
                    r"|expired|expires|never|always|don't|do|must|should|same|hidden|redacted|lost|forgotten|tbd|todo|n/a)"
                    r"(?=[ \t,.;)|]|$)(?:[ \t]+(?:[A-Za-z][a-z'\u2019-]*|\d{1,3})[,.;:)]?)*[ \t|]*\Z", re.I)
_PHRASES = {"india": ("aadhaar", "aadhar", "pan card", "ifsc"), "words": ("pin is", "otp is", "bank account", "cvv")}


_LONG_HEX = re.compile(r"[a-f0-9]{32}", re.I)
_MOST_KNOWN = 50_000
_KNOWN: dict[tuple, Optional[str]] = {}


def _luhn(digits: str) -> bool:
    """Return True if the all-digit string passes the Luhn algorithm."""
    if not digits or not digits.isdigit():
        return False
    total = 0
    reverse = digits[::-1]
    for i, ch in enumerate(reverse):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _rest_of_line(text: str, start: int) -> str:
    line = text[start:start + 200].split("\n", 1)[0]
    return line if len(line) < 200 else line + "?"       # too long to be a remark


def _has_card(run: re.Match[str]) -> bool:
    """One of the numbers in the run, or some that stand together, as in 4 groups of 4."""
    groups = re.findall(r"\d+", run[0])
    for i in range(len(groups)):
        digits = ""
        for n, group in enumerate(groups[i:i + 19]):
            if len(digits) + len(group) > 19 or n and min(len(group), len(groups[i])) < 3:
                break
            digits += group
            if _CARD.fullmatch(digits) and _luhn(digits) and not (n and _TIMES.fullmatch(digits)):
                return True
    return False


def find_secret(policy: Policy, text: str) -> Optional[str]:
    """The name of the first pattern that the text matches, or None. The option secrets.groups says which ones count.
    The answers for the last texts are kept, without the texts: a search asks for the same notes again and again."""
    groups, password = policy["secrets.groups"], policy["secrets.password_word"]
    key = groups, password, hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=32).digest()
    if key not in _KNOWN:
        if len(_KNOWN) >= _MOST_KNOWN:
            _KNOWN.clear()
        _KNOWN[key] = _find(groups, password, lf(text))      # the patterns know one kind of line end
    return _KNOWN[key]


def _find(groups: tuple[str, ...], password: str, text: str) -> Optional[str]:
    if "cards" in groups:
        if any(map(_has_card, _DIGITS.finditer(text))):
            return "card_number"
    for name, pattern in (*(_TOKENS if "tokens" in groups else ()), *(_INDIA if "india" in groups else ())):
        if (name != "long_hex_secret" or _LONG_HEX.search(text)) and pattern.search(text):      # slow, so look for the end of it first
            return name
    low = text.lower()
    if password == "any" and re.search(r"pass(?:word|wd|phrase|code)", low):
        return "password"
    if password == "with_value":
        for m in _PASSWORD.finditer(text):
            if m["value"]:
                if "phrase" in m[0][:10].lower() or not _WHERE.match(_rest_of_line(text, m.start("value"))):
                    return "password"
            elif m["word"].strip(".,;:!?)").lower() not in _NOT_A_PASSWORD:
                return "password"
    for group, phrases in _PHRASES.items():
        if group in groups and any(p in low for p in phrases):
            return f"phrase_{group}"
    return None
