"""Audit events' pure rules (UX7, #88, ADR-0018).

An **Audit event** is one append-only record of who did what, when: an
Invitee creating a Company, confirming a Report's Company, posting a
question, publishing a Schema version, reviewing an Extracted value. It is
written in the same transaction as the change it records (the port is
`fdi.modules.audit.repositories.events.record_audit`), so it is never missing and
never orphaned.

This module holds what every writer and reader must agree on and that needs
no I/O: the action and path vocabularies, the bound on `details`, the
summary's length, the opaque pagination cursor and the CSV rendering.

Agent internals (every `tool.*` Run event) are never copied into audit
events: an event about an Agent run names the run (`agent_run_id` in its
details, or the run as its subject) and its detail is read from `agent_event`
on demand.
"""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final


class ActorKind(StrEnum):
    """Who acted. An agent or system action still names the Invitee who
    started it in `user_id` when there is one."""

    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


class AuditPath(StrEnum):
    """Which part of the product the action belongs to -- the Audit log's
    top-level filter."""

    RESEARCH = "research"      # Conversations, Research sessions and reports, Agent runs,
    #                            Workspaces (a focus list for research)
    EXTRACTION = "extraction"  # Extraction runs, Extracted value reviews
    FILINGS = "filings"        # Companies and their Reports
    SCHEMA = "schema"          # Extraction schemas, drafts and versions
    REGISTRY = "registry"      # The prompt and model registry: drafts, evals, approvals,
    #                            rollbacks, discards and code drafts (admin only)


MAX_DETAILS_BYTES: Final = 8_192
MAX_SUMMARY: Final = 500
MAX_STRING_IN_DETAILS: Final = 1_000
MAX_ACTION: Final = 64
MAX_SUBJECT_TYPE: Final = 40

# `company.created`, `report.link_confirmed`, `schema.draft_edited`.
_ACTION = re.compile(r"^[a-z][a-z_]*(\.[a-z][a-z_]*)+$")
_SUBJECT_TYPE = re.compile(r"^[a-z][a-z_]*$")


class AuditInputError(ValueError):
    """An audit event a writer built wrongly -- a programming error, never
    an Invitee's."""


def validate_action(action: str) -> str:
    if len(action) > MAX_ACTION or not _ACTION.match(action):
        raise AuditInputError(f"{action!r} is not a dotted lower-case action like "
                              f"'company.created'")
    return action


def validate_subject_type(subject_type: str) -> str:
    if len(subject_type) > MAX_SUBJECT_TYPE or not _SUBJECT_TYPE.match(subject_type):
        raise AuditInputError(f"{subject_type!r} is not a lower-case subject type")
    return subject_type


def clip(text: str, limit: int) -> str:
    """`text` cut to `limit` characters, an ellipsis marking the cut."""
    return text if len(text) <= limit else text[: max(limit - 1, 0)] + "…"


def clip_summary(summary: str) -> str:
    return clip(" ".join(summary.split()), MAX_SUMMARY)


def _clip_values(value: object) -> object:
    if isinstance(value, str):
        return clip(value, MAX_STRING_IN_DETAILS)
    if isinstance(value, Mapping):
        return {str(k): _clip_values(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip_values(v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return clip(str(value), MAX_STRING_IN_DETAILS)


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                          default=str).encode("utf-8"))


def bound_details(details: Mapping[str, object] | None) -> dict[str, object]:
    """`details` made JSON-safe and at most `MAX_DETAILS_BYTES` serialised.

    Long strings are clipped first; if that is not enough the largest
    top-level members are dropped (largest first) and listed under
    `_truncated`, so what survives is still the writer's own keys."""
    if not details:
        return {}
    clipped = _clip_values(details)
    assert isinstance(clipped, dict)
    out: dict[str, object] = clipped
    if _size(out) <= MAX_DETAILS_BYTES:
        return out
    dropped: list[str] = []
    for key in sorted(out, key=lambda k: _size(out[k]), reverse=True):
        dropped.append(key)
        out = {k: v for k, v in out.items() if k not in dropped}
        if _size(out | {"_truncated": dropped}) <= MAX_DETAILS_BYTES:
            break
    return out | {"_truncated": dropped}


# -- cursor pagination ---------------------------------------------------------


@dataclass(frozen=True)
class Cursor:
    """The last event of a page: the next page starts strictly after it in
    newest-first order (occurred_at desc, id desc)."""

    occurred_at: datetime
    event_id: str


def encode_cursor(cursor: Cursor) -> str:
    raw = f"{cursor.occurred_at.isoformat()}|{cursor.event_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(token: str) -> Cursor:
    """Raises `AuditInputError` for a cursor this module did not make."""
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        at, _, event_id = raw.partition("|")
        occurred_at = datetime.fromisoformat(at)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise AuditInputError("the cursor is not one this API issued") from exc
    if not event_id or occurred_at.tzinfo is None:
        raise AuditInputError("the cursor is not one this API issued")
    return Cursor(occurred_at=occurred_at, event_id=event_id)


def _like_escape(text: str) -> str:
    """`text` with LIKE's wildcards (and the escape char itself) escaped."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def like_prefix(prefix: str) -> str:
    """`prefix` as a SQL LIKE pattern matching every action that starts with
    it, wildcards in the prefix itself escaped (escape char backslash)."""
    return _like_escape(prefix) + "%"


def like_contains(text: str) -> str:
    """`text` as a SQL LIKE pattern matching anything that contains it,
    wildcards in the text itself escaped (escape char backslash). The Audit
    log's free-text search uses it with ILIKE."""
    return "%" + _like_escape(text) + "%"


# -- CSV -------------------------------------------------------------------------

CSV_COLUMNS: Final[Sequence[str]] = (
    "id", "occurred_at", "user_id", "user_email", "actor_kind", "action", "path",
    "subject_type", "subject_id", "company_id", "workspace_id", "summary", "request_id",
    "details",
)


def spreadsheet_safe(text: str) -> str:
    """Spreadsheet formula injection: a cell an Invitee (or a Report) typed
    must not run. Text that starts like a formula is prefixed with `'`.
    Every CSV/XLSX export uses it (the Audit log, Extraction run results)."""
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _csv_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return spreadsheet_safe(str(value))


def to_csv(rows: Iterable[Mapping[str, object]]) -> str:
    """One line per event, `CSV_COLUMNS` in order, details as JSON."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow([_csv_cell(row.get(c)) for c in CSV_COLUMNS])
    return buf.getvalue()
