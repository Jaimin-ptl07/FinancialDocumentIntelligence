"""`fdi.modules.audit.domain.events`: the bounds, vocabularies, cursor and CSV every Audit
event writer and reader shares (UX7, #88)."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime

import pytest

from fdi.modules.audit.domain.events import (
    CSV_COLUMNS,
    MAX_DETAILS_BYTES,
    MAX_SUMMARY,
    AuditInputError,
    Cursor,
    bound_details,
    clip_summary,
    decode_cursor,
    encode_cursor,
    like_contains,
    like_prefix,
    to_csv,
    validate_action,
    validate_subject_type,
)


@pytest.mark.parametrize("action", ["company.created", "report.link_confirmed",
                                    "schema.draft_edited", "a.b.c"])
def test_dotted_actions_are_accepted(action: str) -> None:
    assert validate_action(action) == action


@pytest.mark.parametrize("action", ["created", "Company.created", "company.", ".created",
                                    "company created", "company.created!", "x." + "y" * 70])
def test_other_actions_are_refused(action: str) -> None:
    with pytest.raises(AuditInputError):
        validate_action(action)


def test_subject_types_are_lower_snake_case() -> None:
    assert validate_subject_type("research_session") == "research_session"
    with pytest.raises(AuditInputError):
        validate_subject_type("Research Session")


def test_small_details_pass_through_unchanged() -> None:
    details = {"name": "Reliance", "cin": "L17110MH1973PLC019786", "n": 3, "ok": True}
    assert bound_details(details) == details
    assert bound_details(None) == {}


def test_long_strings_in_details_are_clipped() -> None:
    out = bound_details({"question": "x" * 5_000})
    assert isinstance(out["question"], str)
    assert len(out["question"]) == 1_000
    assert out["question"].endswith("…")


def test_oversized_details_drop_their_largest_members_and_say_so() -> None:
    details: dict[str, object] = {"keep": "small", "ids": [f"id-{i:05d}" for i in range(3_000)]}
    out = bound_details(details)
    assert out["keep"] == "small"
    assert "ids" not in out
    assert out["_truncated"] == ["ids"]
    assert len(json.dumps(out).encode()) <= MAX_DETAILS_BYTES


def test_non_json_values_become_strings() -> None:
    at = datetime(2026, 11, 29, tzinfo=UTC)
    assert bound_details({"at": at}) == {"at": str(at)}


def test_summaries_are_one_line_and_clipped() -> None:
    assert clip_summary("created\n  Company   X") == "created Company X"
    assert len(clip_summary("y" * 2_000)) == MAX_SUMMARY


def test_a_cursor_round_trips() -> None:
    cursor = Cursor(datetime(2026, 11, 29, 10, 5, 3, 123456, tzinfo=UTC), "abc-123")
    assert decode_cursor(encode_cursor(cursor)) == cursor


@pytest.mark.parametrize("token", ["", "not base64 !", "Zm9v", encode_cursor(
    Cursor(datetime(2026, 1, 1, tzinfo=UTC), "x")).replace("A", "")])
def test_a_foreign_cursor_is_refused(token: str) -> None:
    with pytest.raises(AuditInputError):
        decode_cursor(token)


def test_like_prefix_escapes_wildcards() -> None:
    assert like_prefix("company") == "company%"
    assert like_prefix("report.link_") == "report.link\\_%"
    assert like_prefix("50%") == "50\\%%"


def test_like_contains_escapes_wildcards() -> None:
    assert like_contains("Reliance") == "%Reliance%"
    assert like_contains("100%") == "%100\\%%"
    assert like_contains("a_b") == "%a\\_b%"
    assert like_contains("c:\\x") == "%c:\\\\x%"


def test_csv_has_a_header_and_one_line_per_event() -> None:
    at = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)
    text = to_csv([
        {"id": "e1", "occurred_at": at, "action": "company.created",
         "summary": "=HYPERLINK(\"x\")", "details": {"b": 1, "a": [1, 2]}},
    ])
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == list(CSV_COLUMNS)
    row = dict(zip(CSV_COLUMNS, rows[1], strict=True))
    assert row["occurred_at"] == at.isoformat()
    assert row["summary"].startswith("'=")  # no formula injection
    assert json.loads(row["details"]) == {"a": [1, 2], "b": 1}
    assert row["user_id"] == ""
