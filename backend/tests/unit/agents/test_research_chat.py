"""Research chat's pure rules (UX3, #84, ADR-0019): how an answer is cut into
bounded deltas, how a first question becomes a title, the list cursor and
search pattern, and the Company scope."""

from datetime import UTC, datetime

import pytest

from fdi.modules.agents.domain.conversations import (
    AUTO_TITLE_MAX,
    DEFAULT_TITLE,
    MAX_DELTAS,
    MAX_SCOPE_COMPANIES,
    MIN_CHUNK,
    ChatInputError,
    PageCursor,
    answer_chunks,
    auto_title,
    decode_page_cursor,
    encode_page_cursor,
    like_contains,
    normalise_company_ids,
    scope_company_ids,
)
from fdi.modules.agents.domain.runtime import EventType, event

ANSWER = ("ACME's FY2025-26 consolidated revenue from operations was ₹2,67,021 crore [1], "
          "up from ₹2,40,000 crore [2]. Profit after tax was ₹49,454 crore [3]. ") * 12


def test_the_pieces_join_back_to_exactly_the_answer() -> None:
    pieces = answer_chunks(ANSWER)
    assert "".join(pieces) == ANSWER
    assert len(pieces) > 1


def test_no_figure_or_citation_mark_is_split_across_two_pieces() -> None:
    for piece in answer_chunks(ANSWER)[:-1]:
        assert piece[-1].isspace(), repr(piece[-8:])


def test_every_piece_but_the_last_is_at_least_the_minimum() -> None:
    pieces = answer_chunks(ANSWER)
    assert all(len(p) >= MIN_CHUNK for p in pieces[:-1])


def test_a_long_answer_is_still_at_most_max_deltas_events() -> None:
    long = "word " * 20_000
    pieces = answer_chunks(long)
    assert len(pieces) <= MAX_DELTAS and "".join(pieces) == long


def test_a_short_answer_is_one_piece_and_an_empty_one_none() -> None:
    assert answer_chunks("Revenue was ₹10 crore [1].") == ["Revenue was ₹10 crore [1]."]
    assert answer_chunks("") == []


def test_a_word_longer_than_the_target_is_kept_whole() -> None:
    text = "x" * 500 + " tail"
    assert answer_chunks(text, min_chunk=100) == ["x" * 500 + " ", "tail"]


def test_a_delta_is_a_valid_flat_run_event() -> None:
    ev = event(EventType.ANSWER_DELTA, answer_id="a", index=0, count=1, kind="answer",
               text=answer_chunks(ANSWER)[0])
    assert ev.type.value == "answer.delta"
    assert set(ev.payload) == {"answer_id", "index", "count", "kind", "text"}


def test_an_auto_title_is_the_question_collapsed_and_cut_at_a_word() -> None:
    assert auto_title("  What was   ACME's\nrevenue? ") == "What was ACME's revenue?"
    long = "How did operating margin change across the last three fiscal years for " \
           "both companies and why"
    title = auto_title(long)
    assert len(title) <= AUTO_TITLE_MAX and title.endswith("…")
    assert long.startswith(title[:-1])
    assert auto_title("   ") == DEFAULT_TITLE


def test_the_page_cursor_round_trips_and_refuses_a_forged_one() -> None:
    cursor = PageCursor(datetime(2026, 11, 29, 10, 0, tzinfo=UTC), "c-1")
    assert decode_page_cursor(encode_page_cursor(cursor)) == cursor
    for bad in ("not-base64!", encode_page_cursor(cursor)[:-6], "MjAyNnx4"):
        with pytest.raises(ChatInputError):
            decode_page_cursor(bad)


def test_a_search_escapes_its_own_wildcards() -> None:
    assert like_contains("50%_off\\") == "%50\\%\\_off\\\\%"


def test_the_scope_keeps_order_drops_duplicates_and_is_bounded() -> None:
    assert normalise_company_ids(["b", "a", "b", None, ""]) == ["b", "a"]
    assert scope_company_ids(None, "a") == ["a"]
    assert scope_company_ids(["c", "d"], "a") == ["c", "d"]
    assert scope_company_ids([], None) == []
    with pytest.raises(ChatInputError):
        normalise_company_ids([f"c{i}" for i in range(MAX_SCOPE_COMPANIES + 1)])
