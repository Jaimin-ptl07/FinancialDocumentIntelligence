"""Requests and settling over repositories held in memory: which steps a Processing
run owes as others finish or fail. The same rules on a real Postgres, with its locks
and constraints, are in tests/integration/documents/test_processing_requests.py."""

import itertools
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from fdi.modules.documents import DagResolver, StageContext
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.models import ProcessingRun, StageRun
from fdi.modules.documents.services import processing


class _S:
    version = 1

    def __init__(self, name: str, *deps: str) -> None:
        self.name, self.deps = name, deps

    async def run(self, ctx: StageContext) -> object:
        return {}


# a -> b, c -> d(b, c)
RESOLVER = DagResolver({s.name: s for s in (
    _S("a"), _S("b", "a"), _S("c", "a"), _S("d", "b", "c"))})


class Report:
    """One Report's rows, standing in for the session and both repositories."""

    resolver = RESOLVER

    def __init__(self) -> None:
        self.link_status: str | None = "linked"
        self._ticks = itertools.count()
        self.runs: list[ProcessingRun] = []
        self.steps: list[StageRun] = []
        self.waits: dict[str, float] = {}  # by step id: the seconds it was queued for

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=next(self._ticks))

    # -- what the service calls ------------------------------------------------

    async def flush(self) -> None: ...

    async def lock_document(self, doc_id: str) -> None: ...

    async def get_document(self, doc_id: str, *, fresh: bool = False) -> object:
        assert fresh, "it may have been deleted while the request waited for the lock"
        return SimpleNamespace(filename="report.pdf", link_status=self.link_status)

    async def completed_history(self, doc_id: str) -> dict[str, list[CompletedRun]]:
        history: dict[str, list[CompletedRun]] = {}
        for s in self.steps:
            if s.status == "done":
                history.setdefault(s.stage_name, []).append(CompletedRun(
                    s.output_hash or "", s.id, s.started_at or s.created_at, s.updated_at,
                    s.gaps))
        return history

    async def get_run(self, run_id: str) -> ProcessingRun | None:
        return next((r for r in self.runs if r.id == run_id), None)

    async def open_run(self, doc_id: str) -> ProcessingRun | None:
        return next((r for r in self.runs if r.finished_at is None), None)

    async def create_run(self, **values: Any) -> ProcessingRun:
        run = ProcessingRun(id=str(len(self.runs)), **values)
        run.requested_steps = []
        self.runs.append(run)
        return run

    async def close_run(
        self, run: ProcessingRun, outcome: str, gaps: Mapping[str, object] | None = None
    ) -> None:
        run.finished_at, run.outcome = self.now(), outcome
        run.gaps = dict(gaps) if gaps else None

    async def latest_attempts(self, run_id: str) -> dict[str, StageRun]:
        return {s.stage_name: s for s in self.steps if s.processing_run_id == run_id}

    async def request_rerun(self, step: StageRun) -> None:
        step.rerun_requested = True

    async def queue_step(
        self, *, run_id: str, doc_id: str, stage: str, attempt: int = 1,
        delay_seconds: float = 0, owed_since: datetime | None = None, **_: object,
    ) -> str:
        step = StageRun(id=str(len(self.steps)), processing_run_id=run_id, doc_id=doc_id,
                        stage_name=stage, status="queued", created_at=self.now(),
                        attempt=attempt, rerun_requested=False, owed_since=owed_since)
        self.steps.append(step)
        self.waits[step.id] = delay_seconds
        return step.id

    a_day_has_passed = False  # since every step was due

    async def owed_longer_than(self, step_id: str, seconds: float) -> bool:
        assert seconds == 24 * 3600
        return self.a_day_has_passed

    async def get_step(self, step_id: str) -> StageRun | None:
        return next((s for s in self.steps if s.id == step_id), None)

    async def make_due(self, step: StageRun) -> None:
        if step.status == "queued":
            step.owed_since = self.now()
            if self.waits.get(step.id):
                self.waits[step.id], step.attempt = 0, 1

    async def retry_series(self, run_id: str, stage: str) -> list[StageRun]:
        series: list[StageRun] = []
        for step in reversed(self.steps):
            if (step.processing_run_id, step.stage_name) == (run_id, stage):
                series.append(step)
                if step.attempt == 1:
                    break
        return series

    async def failures(self, run_id: str, kind: str) -> list[StageRun]:
        return [s for s in self.steps if s.processing_run_id == run_id
                and (s.status, s.error_kind) == ("failed", kind)]

    # -- what a test does --------------------------------------------------------

    async def request(
        self, stage: str, *, only: set[str] | None = None, retry_of: str | None = None
    ) -> processing.RequestedRun:
        return await processing.request_processing(
            self, self.resolver, doc_id="doc", from_stage=stage,  # type: ignore[arg-type]
            only=only, retry_of=retry_of)

    async def settle(self) -> None:
        await processing.settle_run(self, self.resolver, self.runs[-1].id)  # type: ignore[arg-type]

    def _latest(self, stage: str) -> StageRun:
        return [s for s in self.steps if s.stage_name == stage][-1]

    def start(self, stage: str) -> None:
        step = self._latest(stage)
        assert step.status == "queued"
        step.status, step.started_at = "running", self.now()

    async def end(self, stage: str, status: str = "done") -> None:
        step = self._latest(stage)
        assert step.status == "running"
        step.status, step.updated_at, step.output_hash = status, self.now(), f"{stage}{step.id}"
        await self.settle()

    async def process(self) -> None:
        await self.request("a")
        for stage in "abcd":
            self.start(stage)
            await self.end(stage)
        assert self.runs[-1].outcome == "complete"

    def queued(self) -> list[str]:
        return [s.stage_name for s in self.steps if s.status == "queued"]


@pytest.fixture
def report(monkeypatch: pytest.MonkeyPatch) -> Report:
    monkeypatch.setattr(processing, "RegistryRepository", lambda s: s)
    monkeypatch.setattr(processing, "StepRepository", lambda s: s)
    return Report()


async def test_a_waiting_request_survives_the_failure_of_what_it_waited_for(
    report: Report,
) -> None:
    """`c` fails but its earlier result is still current, so nothing else would
    ever make `d` due: only the request does."""
    await report.process()
    await report.request("c")
    report.start("c")
    joined = await report.request("d")
    assert (joined.created, joined.step_ids) == (False, ())

    await report.end("c", "failed")
    assert report.queued() == ["d"]
    assert report.runs[-1].outcome is None
    report.start("d")
    await report.end("d")
    assert report.queued() == []
    assert report.runs[-1].outcome == "stopped", "c did fail"


async def test_a_waiting_request_is_served_once_when_its_input_finishes(report: Report) -> None:
    await report.process()
    await report.request("c")
    report.start("c")
    await report.request("d")
    await report.end("c")
    assert report.queued() == ["d"]
    report.start("d")
    await report.end("d")
    assert report.queued() == []
    assert report.runs[-1].outcome == "complete"


async def test_a_waiting_repair_that_failed_before_is_tried_again(report: Report) -> None:
    """`b` failed in this run. A request for `d` needs it, but `a` runs first."""
    await report.process()
    await report.request("a")
    report.start("a")
    await report.end("a")
    report.start("b")
    await report.end("b", "failed")
    await report.request("a")
    report.start("a")
    await report.request("d")
    report.start("c")
    await report.end("c")
    await report.end("a", "failed")
    assert report.queued() == ["b"]
    report.start("b")
    await report.end("b")
    assert report.queued() == ["d"]


async def test_a_request_whose_input_cannot_be_made_is_not_lost_silently(
    report: Report,
) -> None:
    await report.request("a")
    report.start("a")
    await report.request("d")
    await report.end("a", "failed")
    run = report.runs[-1]
    assert report.queued() == []
    assert (run.outcome, run.requested_steps) == ("stopped", ["d"])


async def test_a_step_that_failed_after_being_asked_for_again_runs_again(
    report: Report,
) -> None:
    await report.request("a")
    report.start("a")
    await report.request("a")
    await report.end("a", "failed")
    assert report.queued() == ["a"]
    report.start("a")
    await report.end("a", "failed")
    assert report.queued() == [], "one request, one more attempt"
    assert report.runs[-1].outcome == "stopped"


async def test_a_limited_request_runs_nothing_else(report: Report) -> None:
    """`c` and `d` are out of date as soon as `a` runs again, and `c` is now too."""
    await report.process()
    await report.request("a")
    report.start("a")
    await report.end("a", "done")
    report.steps = [s for s in report.steps if s.status != "queued"]  # b and c never ran
    report.runs[-1].finished_at = report.now()

    await report.request("b", only={"b"})
    assert report.runs[-1].plan == ["b"]
    assert report.queued() == ["b"]
    report.start("b")
    await report.end("b")
    assert report.queued() == []
    assert report.runs[-1].outcome == "complete"


async def test_only_a_run_of_the_same_report_can_be_retried(report: Report) -> None:
    await report.process()
    report.runs.append(ProcessingRun(id="foreign", doc_id="other", finished_at=report.now()))
    for run_id in ("foreign", "unknown"):
        with pytest.raises(processing.NoSuchRun, match=run_id):
            await report.request("b", retry_of=run_id)
    assert report.queued() == [] and len(report.runs) == 2
    requested = await report.request("b", retry_of=report.runs[0].id)
    assert requested.created and report.runs[-1].retry_of == report.runs[0].id


async def test_a_limited_request_does_not_join_an_open_run(report: Report) -> None:
    """That run would go on to steps the request must not start, or end as stopped."""
    await report.request("b", only={"b"})
    with pytest.raises(processing.ReportBusy):
        await report.request("b", only={"b"})
    assert (len(report.runs), report.runs[0].plan, report.queued()) == (1, ["b"], ["b"])


async def test_a_limited_request_must_name_its_own_stage(report: Report) -> None:
    with pytest.raises(ValueError, match="only"):
        await report.request("a", only={"b"})


# --- what an explicit request does to a step that waits -----------------------------


async def test_a_request_makes_a_step_that_waits_for_a_retry_due_at_once(
    report: Report,
) -> None:
    """Somebody removed the cause: its attempts count from one again."""
    await report.request("a")
    step = report._latest("a")
    step.attempt, report.waits[step.id] = 4, 900
    assert (await report.request("a")).step_ids == ()
    assert report.queued() == ["a"]
    assert (report.waits[step.id], step.attempt) == (0, 1)


async def test_a_request_makes_a_waiting_repair_due_too(report: Report) -> None:
    await report.process()
    await report.request("a")
    report.start("a")
    await report.end("a")
    b = report._latest("b")
    b.attempt, report.waits[b.id] = 2, 120
    c = report._latest("c")
    c.attempt, report.waits[c.id] = 2, 120
    await report.request("d")
    assert (report.waits[b.id], report.waits[c.id]) == (0, 0)


# --- the outcome ----------------------------------------------------------------------

# The two results people use, and a step beside them.
USES = DagResolver({s.name: s for s in (
    _S("ocr"), _S("index", "ocr"), _S("facts", "ocr"), _S("side", "ocr"))})


async def ended(report: Report, **ends: str | dict[str, object]) -> ProcessingRun:
    """A run whose steps end as given: done with these gaps, or stopped as this kind."""
    report.resolver = USES
    if ends.get("facts") == {"awaiting_confirmation": True}:
        report.link_status = "awaiting_confirmation"
    await report.request("ocr")
    for stage in ("ocr", "facts", "index", "side"):
        if stage not in report.queued():
            continue
        report.start(stage)
        how = ends.get(stage, {})
        step = report._latest(stage)
        if isinstance(how, str):
            step.error_kind = how
        else:
            step.gaps = how or None
        await report.end(stage, "failed" if isinstance(how, str) else "done")
    return report.runs[-1]


@pytest.mark.parametrize(("ends", "outcome", "gaps"), [
    ({}, "complete", None),
    ({"index": "refused"}, "with_gaps", {"index": {"stopped": "refused"}}),
    ({"facts": "timed_out"}, "with_gaps", {"facts": {"stopped": "timed_out"}}),
    ({"side": "code_error"}, "with_gaps", {"side": {"stopped": "code_error"}}),
    ({"index": "refused", "facts": "refused"}, "stopped",
     {"index": {"stopped": "refused"}, "facts": {"stopped": "refused"}}),
    ({"index": "refused", "facts": {"awaiting_confirmation": True}}, "with_gaps",
     {"index": {"stopped": "refused"}, "facts": {"awaiting_confirmation": True}}),
    ({"index": {"nothing_to_search": True}, "facts": "refused"}, "stopped",
     {"index": {"nothing_to_search": True}, "facts": {"stopped": "refused"}}),
    ({"index": {"nothing_to_search": True}, "facts": {"awaiting_confirmation": True}},
     "with_gaps",
     {"index": {"nothing_to_search": True}, "facts": {"awaiting_confirmation": True}}),
    ({"index": {"nothing_to_search": True}, "facts": {"no_figures": True}}, "stopped",
     {"index": {"nothing_to_search": True}, "facts": {"no_figures": True}}),
    ({"facts": {"awaiting_confirmation": True}}, "with_gaps",
     {"facts": {"awaiting_confirmation": True}}),
    ({"ocr": "refused"}, "stopped",
     {"ocr": {"stopped": "refused"}, "index": {"not_made": True},
      "facts": {"not_made": True}, "side": {"not_made": True}}),
])
async def test_the_outcome_says_what_can_be_used_and_the_gaps_what_is_missing(
    report: Report, ends: dict[str, Any], outcome: str, gaps: dict[str, object] | None,
) -> None:
    run = await ended(report, **ends)
    assert (run.outcome, run.gaps) == (outcome, gaps)


async def test_a_report_of_no_known_company_may_still_get_figures(report: Report) -> None:
    """`facts` says no more than that there are none; the Report says why."""
    report.link_status = "unidentified"
    run = await ended(report, index="refused", facts={"no_figures": True})
    assert run.outcome == "with_gaps"


async def test_one_that_could_not_be_read_gives_none(report: Report) -> None:
    report.link_status = "unidentified"
    assert (await ended(report, ocr="refused")).outcome == "stopped"


async def test_what_an_earlier_run_made_usable_still_is(report: Report) -> None:
    await ended(report)
    assert (await ended(report, ocr="refused")).outcome == "with_gaps"


async def test_a_step_whose_input_was_out_of_date_is_not_stopped(report: Report) -> None:
    """It did not fail. It runs as soon as what it needs has been made again."""
    await report.process()
    await report.request("a")
    report.start("a")
    await report.end("a")
    report.start("c")
    await report.end("c")
    await report.queue_step(run_id=report.runs[-1].id, doc_id="doc", stage="d")
    report.start("d")
    report._latest("d").error_kind = "outdated_input"
    await report.end("d", "failed")
    assert report.queued() == ["b"]
    report.start("b")
    await report.end("b")
    assert report.queued() == ["d"]
    report.start("d")
    await report.end("d")
    assert report.runs[-1].outcome == "complete"
