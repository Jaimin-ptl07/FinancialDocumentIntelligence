"""Where a result with gaps is stored, and its fuller successor."""

from collections.abc import Mapping
from datetime import UTC, datetime

import pytest

from fdi.modules.documents.domain.keys import artifact_key, derived_input_hash
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.pipeline.filling import can_be_filled, result_key

NOW = datetime(2027, 1, 1, tzinfo=UTC)
GAPS = {"line_groups": [{"basis": "consolidated", "title": "Tax"}]}
STANDARD = artifact_key("doc", "fog_mapping", 12, "inputs")


def made(gaps: Mapping[str, object] | None = None, *, key: str = STANDARD,
         inputs: str = "inputs", version: int = 12, run: str | None = "first") -> CompletedRun:
    return CompletedRun("out", key, NOW, NOW, gaps, inputs, version, run)


def key(*runs: CompletedRun, retry_run: str | None = None) -> str:
    return result_key("doc", "fog_mapping", 12, "inputs", runs, retry_run=retry_run)


def fill(count: int) -> str:
    return artifact_key("doc", "fog_mapping", 12, derived_input_hash(["inputs", f"fill:{count}"]))


@pytest.mark.parametrize("retry_run", [None, "retry"])
def test_a_first_result_and_one_without_gaps_have_the_key_they_always_had(
    retry_run: str | None,
) -> None:
    assert key(retry_run=retry_run) == STANDARD
    assert key(made(), retry_run=retry_run) == STANDARD


def test_only_a_retry_fills_gaps_and_under_a_key_that_counts_what_was_made() -> None:
    assert key(made(GAPS)) == STANDARD
    assert key(made(GAPS), retry_run="retry") == fill(1)
    again = made(GAPS, key=fill(1), run="retry")
    assert key(made(GAPS), again, retry_run="next retry") == fill(2)


def test_a_retry_fills_once() -> None:
    assert key(made(GAPS), made(GAPS, key=fill(1), run="retry"), retry_run="retry") == fill(1)


def test_the_fuller_result_is_the_one_used_from_then_on() -> None:
    assert key(made(GAPS), made(key=fill(1), run="retry")) == fill(1)


@pytest.mark.parametrize("other", [{"inputs": "other"}, {"version": 11}])
def test_gaps_of_a_result_from_other_inputs_do_not_count(other: dict[str, object]) -> None:
    assert key(made(GAPS, **other), retry_run="retry") == STANDARD  # type: ignore[arg-type]


def test_a_result_that_cannot_name_its_gaps_is_not_filled() -> None:
    """It is from before answers were saved: every one would be paid for again."""
    old = {"sections": [], "unnamed": 2}
    assert not can_be_filled(old) and not can_be_filled(None) and can_be_filled(GAPS)
    assert key(made(old), retry_run="retry") == STANDARD


@pytest.mark.parametrize(("sections", "invalid", "fillable"), [
    (["A", "B"], 2, False), (["A", "B"], 1, True), (["A"], 0, True)])
def test_a_gap_with_a_saved_answer_of_no_use_cannot_be_filled(
    sections: list[str], invalid: int, fillable: bool
) -> None:
    gaps = {"sections": sections, "invalid_answers": invalid}
    assert can_be_filled(gaps) is fillable
    assert (key(made(gaps), retry_run="retry") == fill(1)) is fillable
