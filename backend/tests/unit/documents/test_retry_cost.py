"""What a Retry is said to cost: never much less than it does (E2 spec §5.2, §7)."""

import pytest

from fdi.modules.documents.services.report_facts import StatusFacts, steps_to_retry
from fdi.modules.documents.services.retry_cost import Money, RetryCost, StepCost, retry_cost
from tests.unit.documents.report_rows import Report

SPENT = {"semantic": StepCost(full_inr=100.0, calls=1000, all_inr=200.0),
         "fog_mapping": StepCost(full_inr=40.0, calls=80, all_inr=40.0)}
GAPS = {"line_groups": [{"title": "Tax"}, {"title": "Leases"}]}


def cost(facts: StatusFacts, **money: object) -> RetryCost:
    return retry_cost(facts, steps_to_retry(facts), Money(**money))  # type: ignore[arg-type]


def stopped_ocr() -> StatusFacts:
    return Report(None).run(-9).step("ocr", "failed", -8, kind="uncertain_charge").facts()


def test_ocr_is_counted_twice_as_azure_may_charge_twice() -> None:
    out = cost(stopped_ocr(), pages=300, page_price_inr=1.5, submissions=2)
    assert out.inr == 900.0
    assert out.basis is not None and "300 pages, sent up to 2 times" in out.basis
    assert "not known yet" in out.basis, "the model steps after it were never done"


def test_the_steps_after_it_cost_what_they_cost_other_reports() -> None:
    out = cost(stopped_ocr(), pages=300, typical={"semantic": 90.0, "fog_mapping": 30.0})
    assert out.inr == 720.0


def test_pages_that_cannot_be_counted_are_taken_as_500() -> None:
    assert cost(stopped_ocr(), pages=None).inr == 1000.0


def test_filling_gaps_costs_their_share() -> None:
    facts = Report().run(-61).all_done(but={"fog_mapping": GAPS}).facts()
    out = cost(facts, steps=SPENT)
    assert out.inr == 1.0
    assert out.basis is not None and "2 missing answers" in out.basis


def test_after_a_change_of_prompt_model_or_taxonomy_all_of_it_is_paid_again() -> None:
    facts = Report().run(-61).all_done(but={"fog_mapping": GAPS}).facts()
    out = cost(facts, steps=SPENT, changed=frozenset({"fog_mapping"}))
    assert out.inr == 40.0
    assert out.basis is not None and "has changed" in out.basis


def test_a_step_made_again_may_change_what_the_paid_ones_after_it_read() -> None:
    facts = (Report().run(-61).all_done().run(-2).step("ast", "failed", -1, kind="code_error")
             .facts())
    assert cost(facts, steps=SPENT).inr == 140.0


def test_what_calls_no_model_is_free() -> None:
    facts = Report().run(-61).all_done().run(-2).step("index", "failed", -1).facts()
    assert cost(facts) == RetryCost(0.0, None)


def test_a_model_step_that_was_never_done_anywhere_cannot_be_estimated() -> None:
    facts = (Report().run(-61).step("ocr").step("ast").step("semantic", "failed", -1).facts())
    out = cost(facts)
    assert out.inr is None and out.basis is not None


@pytest.mark.parametrize("calls", [0])
def test_gaps_of_a_result_whose_calls_are_not_on_record(calls: int) -> None:
    facts = Report().run(-61).all_done(but={"fog_mapping": GAPS}).facts()
    assert cost(facts, steps={"fog_mapping": StepCost(0.0, calls, 0.0)}).inr is None
