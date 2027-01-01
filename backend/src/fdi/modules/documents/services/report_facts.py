"""What is known about the processing of one Report, and which steps a Retry would ask for
(E2 spec §5.2, §9). Pure: `repositories/status.py` reads it, `services/status.py` says it."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from fdi.modules.documents.domain.health import Service
from fdi.modules.documents.domain.usefulness import (
    FIGURES,
    SEARCH,
    UNCONFIRMED,
    came_to_nothing,
)
from fdi.modules.documents.models import StageStatus
from fdi.modules.documents.pipeline.failures import DEFAULT_RULES, FailureKind, RetryRules
from fdi.modules.documents.pipeline.filling import can_be_filled
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import SAVED_ANSWER_STAGES
from fdi.modules.documents.repositories.status import (
    Outage,
    ReportRows,
    RunRow,
    StepRow,
    StepRows,
)
from fdi.modules.documents.schemas import ProgressOut
from fdi.modules.documents.services.lost_results import to_pay_for
from fdi.modules.documents.services.retry_cost import RetryCost

FIRST_STEP: Final = "ocr"


@dataclass(frozen=True)
class StepFacts:
    """`needs`: every step before it."""

    name: str
    needs: frozenset[str]
    latest: StepRow | None = None
    done: StepRow | None = None
    failed: StepRow | None = None

    @property
    def stopped(self) -> bool:
        """It failed and is not tried again. One that only waited for an earlier step to be
        made again did not fail."""
        return (self.latest is not None and self.latest.status == StageStatus.FAILED
                and self.latest.error_kind != FailureKind.OUTDATED_INPUT)

    @property
    def gaps(self) -> Mapping[str, object]:
        return (self.done.gaps if self.done is not None else None) or {}


@dataclass(frozen=True)
class StatusFacts:
    """`steps`: those the Report has or is to have, each after what it needs. `for_batch`:
    the Batch whose admin is asking; None for the Report's own page."""

    report: ReportRows
    steps: tuple[StepFacts, ...]
    outages: Mapping[Service, Outage] = field(default_factory=dict)
    rules: RetryRules = DEFAULT_RULES
    progress: ProgressOut | None = None
    retry_cost: RetryCost | None = None
    cost_inr: float = 0.0
    for_batch: str | None = None

    @property
    def last_run(self) -> RunRow | None:
        return self.report.runs[-1] if self.report.runs else None

    @property
    def open_run(self) -> RunRow | None:
        return self.last_run if self.last_run is not None and self.last_run.open else None

    @property
    def joins_open_run(self) -> bool:
        """Whether a Retry asked for now would belong to the open run: that is a Retry too,
        and was asked for from the same Batch, or from the Report's page like this one."""
        run = self.open_run
        return run is not None and run.retry_of is not None and (
            run.batch.id if run.batch is not None else None) == self.for_batch

    def step(self, name: str) -> StepFacts | None:
        return next((step for step in self.steps if step.name == name), None)

    @property
    def search_ready(self) -> bool:
        index = self.step(SEARCH)
        return index is not None and index.done is not None and not index.gaps

    @property
    def unconfirmed(self) -> bool:
        return self.report.link_status in UNCONFIRMED

    @property
    def figures_ready(self) -> bool:
        """A Report from before `facts` was a step has its figures without it."""
        if self.unconfirmed:
            return False
        facts = self.step(FIGURES)
        if facts is None or facts.done is None:
            return self.report.figures_stored
        return not facts.gaps

    @property
    def came_to_nothing(self) -> bool:
        results: dict[str, Mapping[str, object] | None] = {
            step.name: step.gaps for step in self.steps if step.done is not None}
        if self.report.figures_stored:
            results.setdefault(FIGURES, None)
        return came_to_nothing(
            results, link_status=self.report.link_status,
            unfinished=any(step.stopped or self.owed(step) for step in self.steps))

    @property
    def never_asked_for(self) -> bool:
        return not self.report.runs and not self.report.steps

    def owed(self, step: StepFacts) -> bool:
        """No Processing run is open, and the step has no result it was asked for."""
        last = self.last_run
        if self.open_run is not None or step.stopped or self.never_asked_for:
            return False
        if step.latest is None or step.latest.status != StageStatus.DONE:
            return True
        return (last is not None and step.name in last.requested_steps
                and step.latest.run_id != last.id)


def steps_of_report(resolver: DagResolver, plans: Sequence[Sequence[str]]) -> set[str]:
    """The steps a Report's progress is counted over: those its Processing runs cover.
    When none of them read it from the start, it was read before there were Processing
    runs, by all that follows an upload but the effects, which it only has if a run does."""
    covered = {step for plan in plans for step in plan}
    if FIRST_STEP not in covered:
        covered |= {s for s in resolver.plan(FIRST_STEP) if not resolver.is_effect(s)}
    return covered


def _figures_never_stored(report: ReportRows, names: Collection[str]) -> bool:
    """A Report from before `facts` was a step, that has all that its figures are made from
    and none of them. Then they are owed, and cost nothing."""
    reason = report.steps.get("fog_reason")
    return (FIGURES not in names and not report.figures_stored
            and report.link_status == "linked" and reason is not None
            and reason.done is not None)


def status_facts(
    report: ReportRows, resolver: DagResolver, *, outages: Mapping[Service, Outage],
    rules: RetryRules = DEFAULT_RULES,
) -> StatusFacts:
    names = steps_of_report(resolver, [run.plan for run in report.runs]).union(report.steps)
    if _figures_never_stored(report, names):
        names.add(FIGURES)
    needs: dict[str, frozenset[str]] = {}
    for name in resolver.topological_order():
        direct = resolver.dependencies(name)
        needs[name] = frozenset(direct).union(*(needs[d] for d in direct))

    def facts(name: str) -> StepFacts:
        rows: StepRows | None = report.steps.get(name)
        if rows is None:
            return StepFacts(name, needs[name])
        return StepFacts(name, needs[name], rows.latest, rows.done, rows.failed)

    return StatusFacts(report, tuple(facts(name) for name in resolver.ordered(names)),
                       outages=outages, rules=rules)


def steps_to_retry(facts: StatusFacts) -> tuple[str, ...]:
    """Every step that stopped or whose result has gaps that can be filled, and each that is
    owed with nothing before it that is. Never `ocr`, which is paid for by the page, unless
    it stopped itself or its stored result is what another step has lost.

    While a Retry is open: without what it has asked for, which a failure from before it
    would otherwise ask for again. For `ocr` that would lift its limit once more."""
    run = facts.open_run
    covered: set[str] = set()
    if run is not None:
        covered = set(run.requested_steps) | {
            step.name for step in facts.steps if step.latest is not None
            and step.latest.run_id == run.id and step.latest.status != StageStatus.FAILED}
    owed = {step.name for step in facts.steps if facts.owed(step)}
    wanted: set[str] = set()
    for step in facts.steps:
        if step.stopped:
            wanted.add(step.name)
            wanted.update(to_pay_for(step.latest.gaps if step.latest is not None else None))
        elif _can_be_filled(step) and (run is None or step.latest is not None
                                       and step.latest.run_id != run.id):
            wanted.add(step.name)
    for step in facts.steps:
        if step.name in owed and step.needs.isdisjoint(wanted | owed):
            wanted.add(step.name)
    return tuple(s.name for s in facts.steps if s.name in wanted and s.name not in covered)


def would_retry(facts: StatusFacts) -> tuple[str, ...]:
    """What a Retry asked for now would ask for. Nothing while a run is open that it cannot
    join."""
    return () if facts.open_run and not facts.joins_open_run else steps_to_retry(facts)


def _can_be_filled(step: StepFacts) -> bool:
    return (step.name in SAVED_ANSWER_STAGES and step.latest is not None
            and step.latest.status == StageStatus.DONE and can_be_filled(step.latest.gaps))
