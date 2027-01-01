"""How much of a technical error an admin is shown. It may quote a Report, or an address
with a key in it. It is never logged or sent on from here."""

import re
from typing import Final

LONGEST_ERROR: Final = 2000
_HIDDEN: Final = "…"

_IN_ADDRESS: Final = (
    (re.compile(r"(\w+://)[^\s/@'\"]+@"), rf"\1{_HIDDEN}@"),  # user:password
    (re.compile(r"(\w+://[^\s?'\"]+\?)[^\s'\"]+"), rf"\1{_HIDDEN}"))
_NAMED: Final = re.compile(
    r"\b([\w-]*(?:authorization|api[-_]?key|access[-_]?key|subscription-key|credential"
    r"|signature|secret[-_]?key|secret|token|password|\bsig))"
    r"(['\"]?\s*[:=]\s*['\"]?)(?:(?:bearer|basic)\s+)?[^\s'\",;&)]+", re.IGNORECASE)


def shown_error(text: str | None) -> tuple[str | None, bool]:
    """The text without keys and passwords, and whether its end was cut off."""
    if not text:
        return None, False
    for pattern, instead in _IN_ADDRESS:
        text = pattern.sub(instead, text)
    text = _NAMED.sub(rf"\1\2{_HIDDEN}", text)
    return text[:LONGEST_ERROR], len(text) > LONGEST_ERROR
