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
        self._ticks = itertools.count()
        self.runs: list[ProcessingRun] = []
        self.steps: list[StageRun] = []

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=next(self._ticks))

    # -- what the service calls ------------------------------------------------

    async def flush(self) -> None: ...

    async def lock_document(self, doc_id: str) -> None: ...

    async def get_document(self, doc_id: str) -> object:
        return SimpleNamespace(filename="report.pdf")

    async def completed_history(self, doc_id: str) -> dict[str, list[CompletedRun]]:
        history: dict[str, list[CompletedRun]] = {}
        for s in self.steps:
            if s.status == "done":
                history.setdefault(s.stage_name, []).append(CompletedRun(
                    s.output_hash or "", s.id, s.started_at or s.created_at, s.updated_at))
        return history

    async def get_run(self, run_id: str) -> ProcessingRun:
        return self.runs[int(run_id)]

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

    async def latest_attempts(self, run_id: str) -> dict[str, StageRun]:
        return {s.stage_name: s for s in self.steps if s.processing_run_id == run_id}

    async def request_rerun(self, step: StageRun) -> None:
        step.rerun_requested = True

    async def queue_step(self, *, run_id: str, doc_id: str, stage: str, **_: object) -> str:
        step = StageRun(id=str(len(self.steps)), processing_run_id=run_id, doc_id=doc_id,
                        stage_name=stage, status="queued", created_at=self.now(),
                        rerun_requested=False)
        self.steps.append(step)
        return step.id

    # -- what a test does --------------------------------------------------------

    async def request(
        self, stage: str, *, only: set[str] | None = None
    ) -> processing.RequestedRun:
        return await processing.request_processing(
            self, self.resolver, doc_id="doc", from_stage=stage, only=only)  # type: ignore[arg-type]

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


async def test_a_limited_request_does_not_join_an_open_run(report: Report) -> None:
    """That run would go on to steps the request must not start, or end as stopped."""
    await report.request("b", only={"b"})
    with pytest.raises(processing.ReportBusy):
        await report.request("b", only={"b"})
    assert (len(report.runs), report.runs[0].plan, report.queued()) == (1, ["b"], ["b"])


async def test_a_limited_request_must_name_its_own_stage(report: Report) -> None:
    with pytest.raises(ValueError, match="only"):
        await report.request("a", only={"b"})
