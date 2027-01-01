"""How much of a technical error an admin is shown. It may quote a Report, or an address
with a key in it. It is never logged or sent on from here.

Each pattern reads a text once: what may repeat is bounded, or starts only where nothing of
its kind comes before it. So a text of any content takes a few milliseconds."""

import re
from typing import Final

LONGEST_ERROR: Final = 2000
_HIDDEN: Final = "…"

_ADDRESS: Final = re.compile(r"://([^\s'\"]+)")
# Keys that are known by how they look: an access token, a JSON Web Token, OpenAI's.
_KEYS: Final = re.compile(
    r"(?<![\w-])(?:(bearer\s{1,5})[\w.~+/=-]{8,}|ey[\w-]{8,}\.[\w.-]+|sk-[\w-]{6,})",
    re.IGNORECASE)
_NAMED: Final = re.compile(
    r"((?:authorization|(?:api|access|account|subscription|secret|private)[-_ ]?key|credential"
    r"|signature|secret|token|password|pwd|\bsig)(?: provided)?"
    r"\\?['\"]?\s{0,5}[:=]\s{0,5})"
    r"(?:\\?'[^']*(?:'|$)|\\?\"[^\"]*(?:\"|$)|(?:(?:bearer|basic)\s{1,5})?[^\s;&]+)", re.IGNORECASE)

# To the end of the line: it holds several values.
_COOKIE: Final = re.compile(
    r"(cookie\\?['\"]?\s{0,5}[:=]\s{0,5})"
    r"(?:\\?'[^']*(?:'|$)|\\?\"[^\"]*(?:\"|$)|[^\r\n]+)", re.IGNORECASE)


def shown_error(text: str | None) -> tuple[str | None, bool]:
    """The text without keys and passwords, and whether its end was cut off."""
    if not text:
        return None, False
    text = _ADDRESS.sub(_address, text)
    text = _COOKIE.sub(rf"\g<1>{_HIDDEN}", text)
    text = _KEYS.sub(rf"\g<1>{_HIDDEN}", text)
    text = _NAMED.sub(rf"\g<1>{_HIDDEN}", text)
    return text[:LONGEST_ERROR], len(text) > LONGEST_ERROR


def _address(found: re.Match[str]) -> str:
    """Without user and password, which may hold any sign, and without the query."""
    _, at, rest = found[1].rpartition("@")
    place, query, _ = rest.partition("?")
    return "://" + (_HIDDEN + at if at else "") + place + (query + _HIDDEN if query else "")
