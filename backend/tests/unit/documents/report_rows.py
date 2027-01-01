"""A Report's stored steps and Processing runs, written down by hand: what
`StatusRepository` reads from Postgres, for tests of what is made of it."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import fdi.workers.composition  # noqa: F401 -- registers every stage
from fdi.modules.documents import REGISTRY, DagResolver
from fdi.modules.documents.domain.batch import HELD, BatchStatus
from fdi.modules.documents.domain.health import Service
from fdi.modules.documents.repositories.status import (
    BatchRef,
    Outage,
    ReportRows,
    RunRow,
    StepRow,
    StepRows,
)
from fdi.modules.documents.services.report_facts import StatusFacts, status_facts

RESOLVER = DagResolver(REGISTRY.all())
PLAN = tuple(RESOLVER.plan("ocr"))
INDIA = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2027, 1, 1, 14, 0, tzinfo=INDIA)


def minutes(n: float) -> datetime:
    return NOW + timedelta(minutes=n)


class Report:
    """Times are in minutes from `NOW`. `run` opens a Processing run that the steps after
    it belong to; `steps` are written in the order they were asked for."""

    def __init__(self, link_status: str | None = "linked") -> None:
        self.link_status, self.figures_stored = link_status, False
        self.rows: list[StepRow] = []
        self.runs: list[RunRow] = []
        self.ahead: int | None = None
        self.outages: dict[Service, Outage] = {}

    def run(self, at: float, *, plan: tuple[str, ...] = PLAN, ended: bool = True,
            retry_of: str | None = None, requested: tuple[str, ...] = (),
            batch: str | None = None, held: bool | None = None,
            pause_reason: str | None = None) -> "Report":
        """`batch`: the status of the Batch "Ten banks" that it belongs to. `held`: as that
        says, if not given."""
        self.runs.append(RunRow(
            id=f"run-{len(self.runs) + 1}", plan=plan, requested_steps=requested,
            retry_of=retry_of, requested_at=minutes(at), open=not ended,
            batch=BatchRef("batch", "Ten banks", BatchStatus(batch),
                           held=batch in HELD if held is None else held,
                           pause_reason=pause_reason) if batch else None))
        return self

    def step(self, stage: str, status: str = "done", at: float = -60, *, attempt: int = 1,
             kind: str | None = None, gaps: Mapping[str, object] | None = None,
             due: float | None = None, same_kind: int = 1, input_hash: str = "in") -> "Report":
        self.rows.append(StepRow(
            id=f"step-{len(self.rows) + 1}", stage=stage, status=status, attempt=attempt,
            run_id=self.runs[-1].id if self.runs else None, asked_at=minutes(at),
            began_at=minutes(at), ended_at=minutes(at + 0.5),
            available_at=minutes(at if due is None else due), error_kind=kind,
            same_kind=same_kind, gaps=gaps, input_hash=input_hash, stage_version=1,
            output_hash=f"out-{stage}", artifact_key=f"k/{stage}" if status == "done" else None))
        return self

    def all_done(self, at: float = -60, *, but: Mapping[str, Mapping[str, object] | None] | None
                 = None, without: tuple[str, ...] = ()) -> "Report":
        """Every step, one a second. `but`: what the result of a step is missing."""
        for n, stage in enumerate(s for s in PLAN if s not in without):
            self.step(stage, at=at + n / 60, gaps=(but or {}).get(stage))
        return self

    def away(self, service: Service, since: float, *, test_step_id: str | None = None) -> "Report":
        self.outages[service] = Outage(minutes(since), test_step_id)
        return self

    def facts(self, **more: object) -> StatusFacts:
        steps: dict[str, StepRows] = {}
        for stage in {row.stage for row in self.rows}:
            own = [row for row in self.rows if row.stage == stage]

            def last(status: str, own: list[StepRow] = own) -> StepRow | None:
                return next((row for row in reversed(own) if row.status == status), None)

            steps[stage] = StepRows(latest=own[-1], done=last("done"), failed=last("failed"))
        rows = ReportRows(
            doc_id="doc", link_status=self.link_status, figures_stored=self.figures_stored,
            steps=steps, runs=tuple(self.runs), ahead=self.ahead)
        return replace(status_facts(rows, RESOLVER, outages=self.outages), **more)  # type: ignore[arg-type]
