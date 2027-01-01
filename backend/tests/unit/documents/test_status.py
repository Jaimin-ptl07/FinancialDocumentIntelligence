"""What a person is told about a Report (E2 spec §9): one case for each row of its table,
with its exact words, and the rules below the table."""

import pytest

from fdi.modules.documents import REGISTRY
from fdi.modules.documents.domain.health import Service
from fdi.modules.documents.domain.step_titles import STEP_TITLES
from fdi.modules.documents.schemas import ProcessingOut, ProgressOut
from fdi.modules.documents.services.report_facts import steps_to_retry
from fdi.modules.documents.services.status import report_status
from tests.unit.documents.report_rows import NOW, PLAN, Report, minutes

GROUPS = {"line_groups": [{"basis": "consolidated", "title": title}
                          for title in ("Tax", "Other expenses", "Employee benefits")]}
AWAITING = {"awaiting_confirmation": True}


def shown(report: Report, **more: object) -> ProcessingOut:
    return report_status(report.facts(**more), NOW)


def finished() -> Report:
    return Report().run(-61).all_done()


# --- the table ----------------------------------------------------------------


def test_waiting() -> None:
    report = Report(None).run(-1, ended=False).step("ocr", "queued", -1)
    report.ahead = 3
    out = shown(report)
    assert (out.state, out.message) == ("waiting", "Waiting to start. 3 Reports ahead")
    assert (out.search, out.figures, out.ahead) == ("not_ready", "not_ready", 3)
    assert not out.updating and not out.can_retry and out.next_attempt_at is None


@pytest.mark.parametrize(("ahead", "message"), [
    (0, "Waiting to start"), (1, "Waiting to start. 1 Report ahead")])
def test_waiting_behind_one_or_none(ahead: int, message: str) -> None:
    report = Report(None).run(-1, ended=False).step("ocr", "queued", -1)
    report.ahead = ahead
    assert shown(report).message == message


@pytest.mark.parametrize(("batch", "message"), [
    ("draft", 'Waiting for the Batch "Ten banks" to start'),
    ("paused", 'Waiting: the Batch "Ten banks" is paused')])
def test_waiting_in_a_batch_that_holds_it_back(batch: str, message: str) -> None:
    """Nothing else is said to be the reason, as it would not go on without that either."""
    report = (Report(None).run(-40, ended=False, batch=batch)
              .step("ocr", "failed", -25, kind="unavailable")
              .step("ocr", "queued", -20, due=5).away(Service.AZURE_OCR, -20))
    report.ahead = 3
    out = shown(report)
    assert (out.state, out.message, out.step) == ("waiting", message, "ocr")
    assert out.ahead is None and out.next_attempt_at is None and not out.can_retry


def test_waiting_in_a_batch_at_its_spending_limit() -> None:
    report = (Report(None).run(-40, ended=False, batch="paused", pause_reason="spending_limit")
              .step("ocr", at=-30).step("semantic", "queued", -20))
    report.ahead = 3
    out = shown(report)
    assert (out.state, out.message, out.step, out.ahead) == (
        "waiting", 'Waiting: the Batch "Ten banks" has reached its spending limit', "semantic",
        None)


def test_what_is_free_goes_on_at_the_spending_limit() -> None:
    """The step that has to pay is not spoken of, nor the service it would need."""
    report = (Report(None)
              .run(-40, ended=False, batch="paused", pause_reason="spending_limit", held=False)
              .step("ocr", at=-30).step("semantic", "queued", -20).step("chunks", "queued", -1)
              .away(Service.AZURE_OPENAI, -20))
    out = shown(report)
    assert (out.state, out.step) == ("processing", "chunks")


def test_waiting_in_a_batch_that_runs() -> None:
    report = Report(None).run(-1, ended=False, batch="running").step("ocr", "queued", -1)
    report.ahead = 3
    assert shown(report).message == "Waiting to start. 3 Reports ahead"


@pytest.mark.parametrize("why", ["person", "spending_limit"])
def test_what_azure_has_read_is_collected_during_a_pause(why: str) -> None:
    """A step that waits for the Batch is not spoken of."""
    report = (Report(None).run(-9, ended=False, batch="paused", pause_reason=why, held=False)
              .step("semantic", "queued", -9)
              .step("ocr", "failed", -9, kind="unavailable")
              .step("ocr", "queued", -8, attempt=2, due=5))
    assert "Trying again at 14:05" in shown(report).message


def test_a_step_that_ends_during_a_pause_is_at_work() -> None:
    report = Report(None).run(-9, ended=False, batch="paused").step("ocr", "running", -9)
    assert shown(report).state == "processing"


def test_a_retry_of_a_batch_is_offered_only_there() -> None:
    """A press on the Report's page would be refused while it is open."""
    report = (Report().run(-61).all_done(but={"fog_mapping": GROUPS})
              .run(-5, ended=False, retry_of="run-1", batch="running")
              .step("quality", "failed", -4, kind="refused"))
    assert not shown(report).can_retry
    assert shown(report, for_batch="batch").can_retry
    assert not shown(report, for_batch="another").can_retry


def reading() -> Report:
    return (Report(None).run(-20, ended=False).step("ocr", at=-20).step("ast", at=-10)
            .step("semantic", "running", -5))


def test_processing() -> None:
    out = shown(reading(), progress=ProgressOut(done=412, total=1040))
    assert (out.state, out.message) == ("processing", "Reading sections: 412 of 1,040")
    assert out.step == "semantic" and out.progress == ProgressOut(done=412, total=1040)
    assert (out.steps_done, out.steps_total) == (2, len(PLAN))


def test_processing_where_nobody_counts() -> None:
    assert shown(reading()).message == "Reading sections"


def retrying(kind: str = "rate_limited", **more: int) -> Report:
    return (Report(None).run(-20, ended=False).step("ocr", "failed", -5, kind=kind, **more)
            .step("ocr", "queued", -4, attempt=more.get("attempt", 1) + 1, due=5))


def test_retrying() -> None:
    out = shown(retrying())
    assert (out.state, out.message) == (
        "retrying", "Azure is busy. Trying again at 14:05 (attempt 2 of 5)")
    assert (out.attempt, out.max_attempts, out.next_attempt_at) == (2, 5, minutes(5))


def test_the_number_of_attempts_is_what_is_left_of_this_kind() -> None:
    """Each kind of failure has attempts of its own (§5.1): after two others, a lost
    worker may still be followed by two more attempts."""
    out = shown(retrying("worker_lost", attempt=3))
    assert (out.attempt, out.max_attempts) == (4, 5)


def test_a_time_on_another_day_names_the_day() -> None:
    report = (Report(None).run(-20, ended=False).step("ocr", "failed", -5, kind="unavailable")
              .step("ocr", "queued", -4, attempt=2, due=11 * 60))
    assert "Trying again at 2 Jan 01:00" in shown(report).message


def test_waiting_for_a_service() -> None:
    report = (Report(None).run(-40, ended=False).step("ocr", "failed", -25, kind="unavailable")
              .step("ocr", "queued", -20, due=-20).away(Service.AZURE_OCR, -20))
    out = shown(report)
    assert (out.state, out.message) == (
        "waiting_for_service", "Azure has been unavailable since 13:40. Continues by itself")
    assert out.next_attempt_at is None, "nobody knows when it is back"


def test_a_service_another_step_needs_holds_up_nothing() -> None:
    assert shown(reading().away(Service.VECTOR_STORE, -20)).state == "processing"


def test_the_step_that_tries_the_service_does_not_wait_for_it() -> None:
    report = Report(None).run(-40, ended=False).step("ocr", "queued", -20)
    report.away(Service.AZURE_OCR, -20, test_step_id="step-1")
    assert shown(report).state == "waiting"


def test_finished() -> None:
    out = shown(finished())
    assert (out.state, out.message) == ("finished", "Search ready. Figures ready")
    assert (out.search, out.figures, out.gaps, out.can_retry) == ("ready", "ready", [], False)
    assert out.steps_done == out.steps_total == len(PLAN)
    assert out.step is None and out.attempt is None


def test_finished_with_gaps() -> None:
    out = shown(Report().run(-61).all_done(but={"fog_mapping": GROUPS}))
    assert (out.state, out.message) == (
        "with_gaps",
        "Search ready. Figures incomplete: 3 groups of lines could not be read")
    assert (out.search, out.figures, out.can_retry) == ("ready", "incomplete", True)
    assert out.gaps == ["3 groups of lines could not be read: Tax (consolidated), "
                        "Other expenses (consolidated), Employee benefits (consolidated)"]


def test_stopped_by_the_pdf() -> None:
    report = Report(None).run(-20).step("ocr", "failed", -19, kind="refused")
    out = shown(report)
    assert (out.state, out.message) == (
        "stopped", "This PDF could not be read. Upload another copy")
    assert (out.search, out.figures) == ("not_ready", "not_ready")


@pytest.mark.parametrize("stage", ["ocr", "semantic"])
def test_a_wrong_key_is_not_the_pdfs_fault(stage: str) -> None:
    report = Report(None).run(-20).step(stage, "failed", -19, kind="refused",
                                        gaps={"no_access": True})
    out = shown(report)
    sentence = "Azure refused access. An admin needs to check the connection"
    assert (out.state, out.message, out.can_retry) == ("stopped", sentence, True)
    assert next(s.problem for s in out.steps if s.name == stage) == f"{sentence}."


def test_stopped_after_attempts() -> None:
    report = Report(None).run(-20).step("ocr", "failed", -19, attempt=5, kind="rate_limited")
    out = shown(report)
    assert (out.state, out.message, out.can_retry) == ("stopped", "Stopped after 5 attempts", True)
    [ocr, *others] = out.steps
    assert (ocr.name, ocr.status) == ("ocr", "failed")
    assert ocr.problem == "Stopped while reading the PDF, after 5 attempts. Azure was too busy."
    assert {step.status for step in others} == {"not_done"}


# --- an earlier result stays in use -------------------------------------------


def test_reprocessing_keeps_the_report_in_use() -> None:
    out = shown(finished().run(-2, ended=False).step("ocr", "running", -1))
    assert (out.state, out.search, out.figures, out.updating) == (
        "processing", "ready", "ready", True)
    assert out.steps_done == 0, "every step is to be made again"


def test_a_first_processing_is_no_update() -> None:
    """Its `index` is done and `facts` is still to come."""
    out = shown(Report().run(-60, ended=False).all_done(without=("facts",))
                .step("facts", "running", -1))
    assert (out.search, out.updating) == ("ready", False)


def test_an_update_is_one_until_both_results_are_new() -> None:
    report = finished().run(-2, ended=False).step("index", at=-1)
    assert shown(report).updating, "the figures in use are the earlier ones"
    assert not shown(report.step("facts", at=-0.5)).updating


def test_figures_from_before_processing_runs_are_being_updated() -> None:
    report = Report().all_done(without=EFFECTS)
    report.figures_stored = True
    assert shown(report.run(-2, ended=False).step("index", at=-1)).updating


def test_a_step_from_before_runs_that_never_ended_is_not_at_work() -> None:
    report = Report().step("semantic", "running", -900)
    out = shown(report.run(-2, ended=False).step("ocr", "running", -1))
    status = {step.name: step.status for step in out.steps}
    assert (status["ocr"], status["semantic"]) == ("running", "queued")


def test_a_step_that_waits_in_an_open_retry_has_not_failed() -> None:
    report = Report().run(-61).all_done(without=("normalize", "ast"))
    report.step("normalize", "failed", -10, kind="code_error")
    report.step("ast", "failed", -9, kind="code_error")
    report.run(-2, ended=False, retry_of="run-1", requested=("ast",))
    out = shown(report.step("normalize", "running", -1))
    ast = next(step for step in out.steps if step.name == "ast")
    assert (ast.status, ast.problem) == ("queued", None)


def test_an_update_that_has_not_started() -> None:
    out = shown(finished().run(-2, ended=False).step("index", "queued", -1))
    assert (out.state, out.search, out.updating) == ("waiting", "ready", True)


@pytest.mark.parametrize("stage", ["ocr", "fog_mapping", "index"])
def test_a_stopped_update_says_what_is_in_use(stage: str) -> None:
    out = shown(finished().run(-2).step(stage, "failed", -1, kind="code_error"))
    assert out.message == "Update failed. Earlier results are still in use"
    assert (out.state, out.search, out.figures, out.can_retry) == (
        "with_gaps", "ready", "ready", True)
    assert out.gaps == [f"{STEP_TITLES[stage]} stopped"]


# --- search and figures, each for itself --------------------------------------


@pytest.mark.parametrize("link_status", ["awaiting_confirmation", "unidentified"])
def test_figures_wait_for_the_company(link_status: str) -> None:
    gap = AWAITING if link_status == "awaiting_confirmation" else {"no_figures": True}
    out = shown(Report(link_status).run(-61).all_done(but={"facts": gap}))
    assert (out.state, out.search, out.figures) == ("with_gaps", "ready", "needs_confirmation")
    assert out.gaps == ["Figures waiting for you to confirm the Company"]
    assert out.message == "Search ready. Figures waiting for you to confirm the Company"
    assert not out.can_retry, "a Retry confirms nothing"


def test_figures_fail_though_search_is_ready() -> None:
    """`facts` comes after `index`, and its failure shows."""
    report = Report().run(-61).all_done(without=("facts",))
    out = shown(report.step("facts", "failed", -1, attempt=2, kind="code_error"))
    assert (out.state, out.search, out.figures) == ("with_gaps", "ready", "not_ready")
    assert out.message == "Search ready. Figures not ready. Storing the figures stopped"
    assert out.steps[-1].name == "facts" and out.steps[-1].status == "failed"


def test_a_stopped_step_that_neither_needs_is_a_gap() -> None:
    report = Report().run(-61).all_done(without=("quality", "knowledge"))
    out = shown(report.step("quality", "failed", -1, attempt=2, kind="code_error"))
    assert (out.state, out.search, out.figures) == ("with_gaps", "ready", "ready")
    assert out.gaps == ["Checking the quality stopped"]


@pytest.mark.parametrize("link_status", ["awaiting_confirmation", "unidentified"])
def test_the_company_may_still_give_figures_when_nothing_can_be_searched(
    link_status: str
) -> None:
    """Another copy would not help: the next thing to do is to confirm the Company."""
    gap = AWAITING if link_status == "awaiting_confirmation" else {"no_figures": True}
    out = shown(Report(link_status).run(-61).all_done(
        but={"index": {"nothing_to_search": True}, "facts": gap}))
    assert (out.state, out.search, out.figures) == (
        "with_gaps", "not_ready", "needs_confirmation")
    assert out.message == ("Search not ready. Figures waiting for you to confirm the Company. "
                           "No text to search was found")


def test_a_company_that_is_confirmed_is_not_waited_for() -> None:
    """Its figures were to be stored then, and that stopped."""
    out = shown(Report().run(-61).all_done(
        but={"index": {"nothing_to_search": True}, "facts": AWAITING})
        .run(-2).step("facts", "failed", -1, kind="code_error"))
    assert (out.state, out.figures) == ("stopped", "not_ready")
    assert out.message == "Stopped after 1 attempt"


def test_a_report_that_could_not_be_read_is_stopped_whatever_its_company() -> None:
    out = shown(Report("unidentified").run(-61).step("ocr", "failed", -60, kind="refused"))
    assert (out.state, out.message) == (
        "stopped", "This PDF could not be read. Upload another copy")


def test_nothing_usable_is_stopped_though_no_step_failed() -> None:
    out = shown(Report().run(-61).all_done(
        but={"index": {"nothing_to_search": True}, "facts": {"no_figures": True}}))
    assert (out.state, out.search, out.figures) == ("stopped", "not_ready", "not_ready")
    assert out.message == "Nothing in this PDF could be used. Upload another copy"
    assert out.gaps == ["No text to search was found", "No figures were found"]
    assert not out.can_retry


def test_a_requested_step_that_never_ran_shows() -> None:
    report = Report().run(-61, requested=("facts",)).all_done(without=("facts",))
    out = shown(report)
    assert out.gaps == ["Storing the figures not done"]
    assert out.steps[-1].status == "not_done" and out.can_retry


def test_a_requested_step_that_never_ran_again_shows() -> None:
    out = shown(finished().run(-2, plan=("facts",), requested=("facts",)))
    assert out.steps[-1].status == "not_done" and out.can_retry


# --- Reports from before Processing runs --------------------------------------

EFFECTS = ("company_link", "facts")


def test_an_old_report_is_read_from_its_steps_and_figures() -> None:
    report = Report().all_done(without=EFFECTS)
    report.figures_stored = True
    out = shown(report)
    assert (out.state, out.search, out.figures, out.can_retry) == (
        "finished", "ready", "ready", False)
    assert out.steps_total == len(PLAN) - len(EFFECTS)


def test_an_old_report_without_figures() -> None:
    out = shown(Report().all_done(without=EFFECTS))
    assert (out.state, out.search, out.figures) == ("with_gaps", "ready", "not_ready")
    assert out.message == "Search ready. Figures not ready. Storing the figures not done"
    assert out.gaps == ["Storing the figures not done"] and out.can_retry


def test_figures_that_cannot_be_stored_are_not_offered() -> None:
    report = Report("awaiting_confirmation").all_done(without=EFFECTS)
    assert not shown(report).can_retry


def test_an_old_report_that_failed_can_be_retried() -> None:
    """Its rows name no kind of failure."""
    out = shown(Report(None).step("ocr").step("normalize", "failed", -50))
    assert (out.state, out.message, out.can_retry) == ("stopped", "Stopped after 1 attempt", True)


def test_an_old_result_that_cannot_name_its_gaps_offers_no_retry() -> None:
    out = shown(Report().run(-61).all_done(but={"semantic": {"sections": [], "unnamed": 2}}))
    assert out.gaps == ["2 sections could not be read"]
    assert out.state == "with_gaps" and not out.can_retry


def test_a_report_nobody_processed() -> None:
    out = shown(Report(None))
    assert (out.state, out.message, out.can_retry) == (
        "waiting", "Processing has not been started", False)


# --- words --------------------------------------------------------------------


def test_every_step_has_a_title() -> None:
    assert set(STEP_TITLES) == set(REGISTRY.all()) - {"ping"}


def test_gaps_have_no_slugs_and_no_long_text() -> None:
    long = "The Company has zero tolerance for harassment " * 9
    out = shown(Report().run(-61).all_done(but={
        "semantic": {"sections": [long, "Risks", "", "Safety", "Other"]},
        "fog_mapping": {"line_groups": [
            {"basis": "", "title": "nt:consolidated:13"},
            {"basis": "standalone", "title": "profit_and_loss"}]}}))
    sections, groups = out.gaps
    assert sections.startswith("5 sections could not be read: The Company has zero")
    assert sections.endswith("…, Risks, Safety and 2 more") and len(sections) < 150
    assert groups == ("2 groups of lines could not be read: Profit and loss (standalone) "
                      "and 1 more")


def test_an_uncertain_charge_says_that_a_retry_may_be_charged_twice() -> None:
    report = Report(None).run(-20).step("ocr", "failed", -9, attempt=2, kind="uncertain_charge")
    assert shown(report).message == (
        "Stopped after 2 attempts. Azure may have charged for this PDF without giving a "
        "result. Retry sends it again, twice if need be, and each time may be charged")


# --- what a Retry asks for ----------------------------------------------------


def retried(report: Report) -> tuple[str, ...]:
    return steps_to_retry(report.facts())


def test_a_retry_asks_for_failed_and_gap_steps_only() -> None:
    report = Report().run(-61).all_done(
        but={"fog_mapping": GROUPS, "semantic": {"sections": ["Risks"]}},
        without=("quality", "knowledge"))
    report.step("quality", "failed", -1, kind="code_error")
    assert retried(report) == ("semantic", "quality", "fog_mapping")


def test_a_gap_that_is_only_an_invalid_label_is_not_retried() -> None:
    """The saved reply is read again, and is no label either."""
    gaps = {"sections": ["Risks", "Safety"], "invalid_answers": 2}
    assert retried(Report().run(-61).all_done(but={"semantic": gaps})) == ()
    gaps["invalid_answers"] = 1
    assert retried(Report().run(-61).all_done(but={"semantic": gaps})) == ("semantic",)


def test_ocr_is_retried_only_if_it_stopped_or_its_result_is_what_is_lost() -> None:
    lost = finished().run(-2).step("normalize", "failed", -1, kind="missing_input")
    assert retried(lost) == ("normalize",)
    lost = finished().run(-2).step("normalize", "failed", -1, kind="missing_input",
                                   gaps={"to_pay_for": ["ocr"]})
    assert retried(lost) == ("ocr", "normalize")


@pytest.mark.parametrize("status", ["queued", "running", "done"])
def test_an_open_retry_is_not_asked_again_for_ocr(status: str) -> None:
    """That would let the PDF be sent more often than the person was told."""
    report = finished().run(-20).step("normalize", "failed", -19, kind="missing_input",
                                      gaps={"to_pay_for": ["ocr"]})
    report.run(-2, ended=False, retry_of="run-2", requested=("normalize",))
    assert retried(report.step("ocr", status, -1)) == ()


def test_an_open_retry_is_asked_only_for_what_it_does_not_cover() -> None:
    gap = {"sections": ["Risks"]}
    report = Report().run(-61).all_done(but={"semantic": gap, "fog_mapping": GROUPS})
    report.run(-2, ended=False, retry_of="run-1", requested=("fog_mapping",))
    report.step("semantic", at=-1, gaps=gap)
    assert retried(report) == ()
    assert retried(report.step("ocr", "failed", -0.5, kind="uncertain_charge")) == ("ocr",)


# --- while a Retry is open ----------------------------------------------------


def test_a_step_that_failed_again_in_an_open_retry_can_be_retried() -> None:
    report = finished().run(-5, ended=False, retry_of="run-1", requested=("quality",))
    report.step("quality", "queued", -4)
    assert not shown(report).can_retry, "it has asked for all there is"
    report.step("index", "failed", -3, kind="code_error")
    assert shown(report).can_retry


def test_while_a_run_that_is_no_retry_is_open_nothing_can_be_retried() -> None:
    report = finished().run(-5, ended=False).step("index", "failed", -3, kind="code_error")
    report.step("quality", "queued", -2)
    assert not shown(report).can_retry
