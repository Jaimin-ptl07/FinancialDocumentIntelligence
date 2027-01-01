"""Whether a Report is ready to research, from its latest run per stage."""

from fdi.modules.companies.services.reports import processing_status


def test_a_searchable_report_is_ready_even_if_a_later_derivation_failed() -> None:
    assert processing_status({"ocr": "done", "index": "done", "fog_reason": "failed"}) == "ready"


def test_a_report_stays_ready_while_it_is_made_searchable_again() -> None:
    assert processing_status({"index": "running"}, succeeded=["index"]) == "ready"
    assert processing_status({"index": "failed"}, succeeded=["index"]) == "ready"


def test_a_failed_stage_before_it_is_searchable_is_failed() -> None:
    assert processing_status({"ocr": "done", "chunks": "failed"}) == "failed"


def test_otherwise_it_is_still_processing() -> None:
    assert processing_status({}) == "processing"
    assert processing_status({"ocr": "done", "index": "running"}) == "processing"


ACROSS = {"issuer", "statement_index", "fog_reason", "index"}


def test_progress_is_counted_over_what_was_asked_for() -> None:
    """Of a Report read before filing and facts were steps, those are not missing."""
    import fdi.workers.composition  # noqa: F401 -- registers every stage
    from fdi.modules.companies.services.registry import _stages_of

    old = _stages_of([])
    assert old >= ACROSS
    assert not {"company_link", "facts"} & old
    assert "ping" not in old, "no Report is ever read by the test stage"
    assert _stages_of([["facts"]]) == old | {"facts"}, "corrected since"
    assert _stages_of([["ocr", "issuer", "company_link"], ["facts"]]) == {
        "ocr", "issuer", "company_link", "facts"}
