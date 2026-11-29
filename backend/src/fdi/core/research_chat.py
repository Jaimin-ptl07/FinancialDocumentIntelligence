"""Research chat's pure rules (UX3, #84, ADR-0019).

* **Answer streaming.** A Conversation's answer reaches the Invitee as
  `answer.delta` Run events and then one `answer.completed`. The deltas are
  cut from the answer text AFTER the answer policy (ADR-0012) has passed it --
  only verified Claims' figures are in it -- so nothing provisional is ever
  stored or shown. `answer_chunks` decides the cut: whole words, at least
  `MIN_CHUNK` characters, and never more than `MAX_DELTAS` events per answer,
  so an answer costs `agent_event` one more copy of its text plus a bounded
  number of rows.
* **Auto-title.** A Conversation started without a title takes its first
  question, whitespace-collapsed and cut at a word boundary (`auto_title`).
* **The Conversation list.** Newest-active first, with an opaque keyset
  cursor (`encode_page_cursor` / `decode_page_cursor`), and a contains-search
  whose LIKE wildcards are escaped (`like_contains`).
* **Scope.** A Conversation is about zero or more Companies
  (`normalise_company_ids`): order kept, duplicates dropped, at most
  `MAX_SCOPE_COMPANIES`.
"""

from __future__ import annotations

import base64
import binascii
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

DEFAULT_TITLE: Final = "New conversation"
AUTO_TITLE_MAX: Final = 80
MAX_SCOPE_COMPANIES: Final = 10

# An answer arrives in at most this many `answer.delta` events, each at least
# MIN_CHUNK characters (the last may be shorter).
MAX_DELTAS: Final = 24
MIN_CHUNK: Final = 160


class ChatInputError(ValueError):
    """A list cursor or scope the API did not issue or cannot accept."""


# -- answer streaming --------------------------------------------------------


def answer_chunks(text: str, *, min_chunk: int = MIN_CHUNK,
                  max_chunks: int = MAX_DELTAS) -> list[str]:
    """`text` cut into consecutive pieces that join back to exactly `text`.

    Each piece ends at a whitespace boundary when one exists past the target
    size, so a figure ("2,67,021") is never split across two events. The
    target is `min_chunk`, raised so that there are at most `max_chunks`
    pieces. An empty text has no pieces."""
    if not text:
        return []
    if min_chunk < 1 or max_chunks < 1:
        raise ValueError("min_chunk and max_chunks must be positive")
    target = max(min_chunk, math.ceil(len(text) / max_chunks))
    out: list[str] = []
    start = 0
    while start < len(text):
        if len(out) == max_chunks - 1 or len(text) - start <= target:
            out.append(text[start:])
            break
        end = start + target
        # Extend to the end of the current word (whitespace stays with the
        # piece it follows).
        while end < len(text) and not text[end].isspace():
            end += 1
        while end < len(text) and text[end].isspace():
            end += 1
        out.append(text[start:end])
        start = end
    return out


# -- titles ------------------------------------------------------------------


def auto_title(question: str, *, limit: int = AUTO_TITLE_MAX) -> str:
    """A Conversation's title from its first question: whitespace collapsed,
    cut at the last word boundary within `limit`, with an ellipsis when cut.
    Falls back to the default title for an empty question."""
    cleaned = " ".join(question.split())
    if not cleaned:
        return DEFAULT_TITLE
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


# -- scope -------------------------------------------------------------------


def normalise_company_ids(ids: Iterable[str | None]) -> list[str]:
    """Company ids in the order given, blanks and duplicates dropped."""
    out: list[str] = []
    for value in ids:
        if value and value not in out:
            out.append(value)
    if len(out) > MAX_SCOPE_COMPANIES:
        raise ChatInputError(f"a Conversation is about at most {MAX_SCOPE_COMPANIES} Companies")
    return out


def scope_company_ids(company_ids: Sequence[str] | None, company_id: str | None) -> list[str]:
    """The scope a request asks for: `company_ids` when given, else the
    single legacy `company_id`."""
    if company_ids:
        return normalise_company_ids(company_ids)
    return normalise_company_ids([company_id])


# -- the Conversation list ---------------------------------------------------


@dataclass(frozen=True)
class PageCursor:
    """The last Conversation of a page: the next page starts strictly after
    it in (updated_at desc, id asc) order."""

    updated_at: datetime
    conversation_id: str


def encode_page_cursor(cursor: PageCursor) -> str:
    raw = f"{cursor.updated_at.isoformat()}|{cursor.conversation_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_page_cursor(token: str) -> PageCursor:
    """Raises `ChatInputError` for a cursor this module did not make."""
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        at, _, conversation_id = raw.partition("|")
        updated_at = datetime.fromisoformat(at)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise ChatInputError("the cursor is not one this API issued") from exc
    if not conversation_id or updated_at.tzinfo is None:
        raise ChatInputError("the cursor is not one this API issued")
    return PageCursor(updated_at=updated_at, conversation_id=conversation_id)


def like_contains(query: str) -> str:
    """`query` as a case-insensitive LIKE pattern matching any text that
    contains it, its own wildcards escaped (escape char backslash)."""
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
