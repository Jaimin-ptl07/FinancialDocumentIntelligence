"""The list of stopped steps for admins, and the Retry of many Reports at once (E2 spec
§5.2)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

import structlog
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath, Cursor, encode_cursor
from fdi.modules.documents.domain.step_titles import step_title
from fdi.modules.documents.pipeline.failures import NO_ACCESS, FailureKind, public_message
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.stopped import (
    UNRECORDED,
    StoppedRepository,
    StoppedStep,
)
from fdi.modules.documents.services.processing import (
    HeldByBatch,
    NoSuchRun,
    ReportBusy,
    ReportGone,
)
from fdi.modules.documents.services.report_facts import StatusFacts, would_retry
from fdi.modules.documents.services.report_retry import (
    AcceptedCost,
    CostNotAccepted,
    NothingToRetry,
    Retry,
    retry_processing,
)
from fdi.modules.documents.services.report_statuses import ReportStatuses
from fdi.modules.documents.services.status import known_kind
from fdi.modules.documents.services.technical_text import shown_error
from fdi.modules.documents.stopped_schemas import (
    MOST_REPORTS,
    RetriedReportOut,
    RetryCostOut,
    RetryOutcome,
    StoppedKindOut,
    StoppedStepOut,
    StoppedStepsOut,
)

log = structlog.get_logger(__name__)

_LABELS: Final[Mapping[str, str]] = {
    FailureKind.RATE_LIMITED: "Azure was busy",
    FailureKind.UNAVAILABLE: "A service could not be reached",
    FailureKind.WORKER_LOST: "The work was cut off",
    FailureKind.TIMED_OUT: "It took too long",
    FailureKind.RESOURCE: "Not enough memory",
    FailureKind.MISSING_INPUT: "An earlier result is missing",
    FailureKind.REFUSED: "Refused by the service",
    FailureKind.UNCERTAIN_CHARGE: "No result, perhaps charged for",
    FailureKind.CODE_ERROR: "An error in FDI",
    FailureKind.INTERRUPTED: "Ended by an admin or an update",
    UNRECORDED: "From before reasons were recorded",
}


# --- the list -----------------------------------------------------------------


async def stopped_steps(
    s: AsyncSession, *, kind: str | None, after: tuple[datetime, str] | None, limit: int
) -> StoppedStepsOut:
    stopped = StoppedRepository(s)
    found = await stopped.page(kind=kind, after=after, limit=limit + 1)
    page = found[:limit]
    more = (encode_cursor(Cursor(page[-1].stopped_at, page[-1].id))
            if len(found) > limit else None)
    kinds = [StoppedKindOut(kind=c.kind, label=_LABELS.get(c.kind, c.kind),
                            steps=c.steps, reports=c.reports) for c in await stopped.counts()]
    return StoppedStepsOut(
        steps=[_shown(step) for step in page], next_cursor=more, kinds=kinds)


def _shown(step: StoppedStep) -> StoppedStepOut:
    error, cut = shown_error(step.error)
    return StoppedStepOut(
        id=step.id, doc_id=step.doc_id, filename=step.filename, company=step.company,
        fiscal_year=step.fiscal_year, step=step.stage, title=step_title(step.stage),
        kind=step.kind, attempts=step.attempt, stopped_at=step.stopped_at,
        problem=public_message(known_kind(step.kind), step.stage, step.attempt,
                               no_access=NO_ACCESS in (step.gaps or {})),
        error=error, error_cut=cut, being_processed=step.being_processed)


# --- which Reports a Retry is for ---------------------------------------------


@dataclass(frozen=True)
class Chosen:
    """`steps`: by Report, one of its steps. `gone`: how many of the steps do not exist any
    more, nor perhaps their Reports."""

    steps: Mapping[str, str]
    gone: int = 0
    beyond_limit: int = 0

    @property
    def doc_ids(self) -> list[str]:
        return list(self.steps)


async def choose_reports(
    s: AsyncSession, *, step_ids: Sequence[str] | None, kind: str | None
) -> Chosen:
    """A Report is retried as a whole, so several of its steps are one Retry."""
    stopped = StoppedRepository(s)
    if step_ids is not None:
        reports = await stopped.reports_of_steps(step_ids)
        wanted = list(dict.fromkeys(step_ids))
        return Chosen({reports[i]: i for i in wanted if i in reports},
                      gone=sum(i not in reports for i in wanted))
    assert kind is not None  # the request has one of them
    steps = await stopped.reports_of_kind(kind, MOST_REPORTS)
    total = next((c.reports for c in await stopped.counts() if c.kind == kind), 0)
    return Chosen(steps, beyond_limit=max(0, total - len(steps)))


async def cost_of(s: AsyncSession, statuses: ReportStatuses, chosen: Chosen) -> RetryCostOut:
    """Of those that a Retry would ask something for; `step_ids` names them."""
    asked = {doc_id: facts for doc_id, facts in (await _facts(s, statuses, chosen)).items()
             if would_retry(facts)}
    costs = [facts.retry_cost.inr if facts.retry_cost is not None else 0.0
             for facts in asked.values()]
    return RetryCostOut(
        step_ids=[step_id for doc_id, step_id in chosen.steps.items() if doc_id in asked],
        from_batch=sum(facts.last_run is not None and facts.last_run.batch is not None
                       for facts in asked.values()),
        reports=len(costs), cost_inr=round(sum(c for c in costs if c is not None), 2),
        unknown_cost=sum(c is None for c in costs),
        not_now=len(chosen.doc_ids) + chosen.gone - len(costs),
        beyond_limit=chosen.beyond_limit)


async def _facts(
    s: AsyncSession, statuses: ReportStatuses, chosen: Chosen
) -> dict[str, StatusFacts]:
    """Without a Report that cannot be looked at. They are read together, and one by one only
    when that fails for one of them. Not if it is the database that fails."""
    outside = statuses.outside()
    try:
        return await statuses.facts(s, chosen.doc_ids, outside)
    except SQLAlchemyError:
        raise
    except Exception as exc:  # noqa: BLE001 -- the log below says for which
        log.warning("processing.cost_one_by_one", error_type=type(exc).__name__)
    found: dict[str, StatusFacts] = {}
    for doc_id in chosen.doc_ids:
        try:
            found |= await statuses.facts(s, [doc_id], outside)
        except SQLAlchemyError:
            raise
        except Exception as exc:  # noqa: BLE001 -- the others have a cost all the same
            log.error("processing.no_cost", doc_id=doc_id, error_type=type(exc).__name__)
    return found


# --- the Retry ----------------------------------------------------------------


@dataclass
class Budget:
    """What is left of the cost that was accepted for all the Reports together. It never
    allows more than that, whichever of them have become dearer."""

    inr: float
    unknown: int

    def accepted(self) -> AcceptedCost:
        return AcceptedCost(self.inr, self.unknown > 0)

    def spend(self, retry: Retry) -> None:
        if retry.cost.inr is None:
            self.unknown -= 1
        else:
            self.inr = round(self.inr - retry.cost.inr, 2)


@dataclass
class Retried:
    """`asked`: for how many of them something was started or added."""

    reports: list[RetriedReportOut] = field(default_factory=list)
    asked: int = 0


async def retry_reports(
    s: AsyncSession, resolver: DagResolver, statuses: ReportStatuses, done: Retried, *,
    chosen: Chosen, budget: Budget, user_id: str, correlation_id: str, kind: str | None,
) -> None:
    """Retry each Report in a transaction of its own, as `retry_processing` does for one: one
    that cannot be retried leaves the others as they are, and no lock is held for long.
    `done` says what was done so far, also if this breaks off."""
    done.reports += [_gone()] * chosen.gone
    outside = statuses.outside()
    for doc_id in chosen.doc_ids:
        name: str | None = None
        outcome: RetryOutcome
        cost: float | None = None
        try:
            doc = await RegistryRepository(s).get_document(doc_id)
            name = doc.filename if doc is not None else None
            company_id = doc.company_id if doc is not None else None
            retry = await retry_processing(
                s, resolver, statuses, doc_id=doc_id, user_id=user_id,
                accepted=budget.accepted(), correlation_id=correlation_id, outside=outside)
            outcome = "started" if retry.created else "added" if retry.steps else "joined"
            cost = retry.cost.inr
            if retry.steps:
                record_audit(
                    s, action="report.processing_retried", path=AuditPath.FILINGS,
                    subject_type="report", subject_id=doc_id, company_id=company_id,
                    user_id=user_id, actor_kind=ActorKind.USER,
                    summary=f"retried the processing of Report {name or doc_id}",
                    details={"processing_run_id": retry.run_id, "joined": not retry.created,
                             "steps": list(retry.steps), "expected_cost_inr": cost,
                             "retried_together": len(chosen.steps), "stopped_kind": kind})
                # Before the commit: if its reply is lost, the money may be spent.
                budget.spend(retry)
                await s.commit()
                done.asked += 1
        except HeldByBatch:
            outcome = "in_batch"
        except ReportBusy:
            outcome = "being_processed"
        except NothingToRetry:
            outcome = "nothing_to_retry"
        except CostNotAccepted as exc:
            outcome, cost = "cost_not_accepted", exc.processing.retry_cost_inr
        except (ReportGone, NoSuchRun):
            outcome = "gone"
        except Exception as exc:  # noqa: BLE001 -- the others are to be retried all the same
            log.error("processing.retry_failed", doc_id=doc_id, error_type=type(exc).__name__)
            outcome, cost = "failed", None
        await s.rollback()  # lets go of the Report's lock if nothing was asked for
        done.reports.append(RetriedReportOut(
            doc_id=doc_id, filename=name, outcome=outcome, cost_inr=cost))


def _gone() -> RetriedReportOut:
    return RetriedReportOut(doc_id=None, filename=None, outcome="gone", cost_inr=None)
