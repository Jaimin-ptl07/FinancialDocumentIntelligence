"""What a person is told about a Report's processing (E2 spec §9): `report_status` turns
facts into words, without I/O. `services/report_statuses.py` reads them."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final, Literal, cast

from fdi.modules.documents.domain.batch import HELD, BatchStatus
from fdi.modules.documents.domain.health import Service, needed_services
from fdi.modules.documents.domain.step_titles import step_title
from fdi.modules.documents.models import StageRun, StageStatus
from fdi.modules.documents.pipeline.failures import (
    ACCESS_REFUSED,
    NO_ACCESS,
    FailureKind,
    public_message,
)
from fdi.modules.documents.pipeline.run import PAID_STAGES
from fdi.modules.documents.repositories.status import BatchRef, StepRow
from fdi.modules.documents.schemas import ProcessingOut, StepOut
from fdi.modules.documents.services.report_facts import (
    FIGURES,
    SEARCH,
    StatusFacts,
    StepFacts,
    would_retry,
)

State = Literal["waiting", "processing", "retrying", "waiting_for_service", "finished",
                "with_gaps", "stopped"]
Figures = Literal["ready", "incomplete", "needs_confirmation", "not_ready"]

CONFIRM_COMPANY: Final = "Figures waiting for you to confirm the Company"
NEXT_COPY: Final = "Upload another copy"

_SERVICE_NAMES: Final = {
    Service.AZURE_OCR: "Azure", Service.AZURE_OPENAI: "Azure",
    Service.VECTOR_STORE: "The search service", Service.OBJECT_STORE: "The file store"}

_WHY_AGAIN: Final = {
    FailureKind.RATE_LIMITED: "Azure is busy",
    FailureKind.WORKER_LOST: "The work was cut off",
    FailureKind.TIMED_OUT: "It took too long",
    FailureKind.RESOURCE: "There was not enough memory",
    FailureKind.UNCERTAIN_CHARGE: "Azure gave no result and may have charged for the PDF",
    FailureKind.CODE_ERROR: "Something went wrong",
}


@dataclass(frozen=True)
class _Now:
    state: State
    message: str
    step: str | None = None
    attempt: int | None = None
    max_attempts: int | None = None
    next_attempt_at: datetime | None = None


def report_status(facts: StatusFacts, now: datetime) -> ProcessingOut:
    """`now` is in the time zone the messages are to be in."""
    figures = _figures(facts)
    gaps = [] if facts.open_run else _gaps(facts, figures)
    at = _at_work(facts, now) if facts.open_run else _at_rest(facts, figures, gaps)
    retry = facts.retry_cost
    return ProcessingOut(
        state=at.state, message=at.message, step=at.step, attempt=at.attempt,
        max_attempts=at.max_attempts, next_attempt_at=at.next_attempt_at,
        search="ready" if facts.search_ready else "not_ready", figures=figures,
        updating=_updating(facts),
        steps_done=sum(_step_status(facts, step) == "done" for step in facts.steps),
        steps_total=len(facts.steps),
        ahead=facts.report.ahead if at.state == "waiting" and not _held_by(facts) else None,
        progress=facts.progress if at.state == "processing" else None,
        gaps=[gap.in_full for gap in gaps],
        can_retry=bool(would_retry(facts)),
        retry_cost_inr=retry.inr if retry else None,
        retry_cost_basis=retry.basis if retry else None,
        cost_inr=round(facts.cost_inr, 2),
        steps=[_step_out(facts, step) for step in facts.steps])


def _held_by(facts: StatusFacts) -> BatchRef | None:
    """The Batch, if it keeps every step of the Report that is queued from starting."""
    batch = facts.open_run.batch if facts.open_run is not None else None
    return batch if batch is not None and batch.held else None


def _of_run(facts: StatusFacts) -> list[tuple[StepFacts, StepRow]]:
    """The steps the open run has begun with, as they are in it."""
    run = facts.open_run
    return [(step, step.latest) for step in facts.steps
            if step.latest is not None and run is not None and step.latest.run_id == run.id]


def _let_through(
    facts: StatusFacts, queued: list[tuple[StepFacts, StepRow]]
) -> list[tuple[StepFacts, StepRow]]:
    """Of the queued steps of a run that its Batch does not hold: those that may start. In a
    paused Batch that is what costs nothing, if it paused at its limit, or else an `ocr` that
    only collects what Azure has read (`held_back`)."""
    batch = facts.open_run.batch if facts.open_run is not None else None
    if batch is None or batch.status not in HELD:
        return queued
    free = [(step, row) for step, row in queued
            if batch.at_limit and row.stage not in PAID_STAGES]
    return free or [(step, row) for step, row in queued if row.stage == "ocr"]


def _updating(facts: StatusFacts) -> bool:
    """A run is open, and what can be used was there before it."""
    run = facts.open_run
    if run is None:
        return False
    return any(
        usable and ((step := facts.step(name)) is None or step.done is None
                    or step.done.run_id != run.id)
        for name, usable in ((SEARCH, facts.search_ready), (FIGURES, facts.figures_ready)))


# --- while a Processing run is open -------------------------------------------


def _at_work(facts: StatusFacts, now: datetime) -> _Now:
    of_run = _of_run(facts)
    queued = [(step, row) for step, row in of_run if row.status == StageStatus.QUEUED]
    for _, row in of_run:
        if row.status == StageStatus.RUNNING:
            return _processing(facts, row)
    if (batch := _held_by(facts)) is not None:
        return _held(facts, batch)
    started = len(queued) < len(of_run) or any(row.attempt > 1 for _, row in queued)
    queued = _let_through(facts, queued)
    held = [(row, service) for _, row in queued if (service := _away(facts, row)) is not None]
    free = [(step, row) for step, row in queued if _away(facts, row) is None]
    due = [row for _, row in free if row.available_at is None or row.available_at <= now]
    if due:
        return _processing(facts, due[0]) if started else _waiting(facts, due[0])
    if free:
        return _retrying(facts, *min(free, key=lambda f: f[1].available_at or now), now)
    if held:
        row, service = held[0]
        since = facts.outages[service].since
        away = f" since {_clock(since, now)}" if since else ""
        return _Now("waiting_for_service",
                    f"{_SERVICE_NAMES[service]} has been unavailable{away}. Continues by itself",
                    step=row.stage)
    return _Now("processing", "Processing the Report")


def _held(facts: StatusFacts, batch: BatchRef) -> _Now:
    """Whatever else its steps wait for, they wait for this first."""
    message = (f'Waiting for the Batch "{batch.name}" to start'
               if batch.status == BatchStatus.DRAFT
               else f'Waiting: the Batch "{batch.name}" has reached its spending limit'
               if batch.at_limit else f'Waiting: the Batch "{batch.name}" is paused')
    step = next((step.name for step in facts.steps if step.latest is not None
                 and step.latest.status == StageStatus.QUEUED), None)
    return _Now("waiting", message, step=step)


def _waiting(facts: StatusFacts, row: StepRow) -> _Now:
    ahead = facts.report.ahead or 0
    reports = f". {ahead:,} Report{'' if ahead == 1 else 's'} ahead" if ahead else ""
    return _Now("waiting", f"Waiting to start{reports}", step=row.stage)


def _processing(facts: StatusFacts, row: StepRow) -> _Now:
    message = step_title(row.stage)
    if facts.progress is not None:
        message += f": {facts.progress.done:,} of {facts.progress.total:,}"
    return _Now("processing", message, step=row.stage, attempt=row.attempt)


def _retrying(facts: StatusFacts, step: StepFacts, row: StepRow, now: datetime) -> _Now:
    at = row.available_at or now
    again = f"Trying again at {_clock(at, now)}"
    before = step.failed
    if before is None or before.run_id != row.run_id or before.attempt >= row.attempt:
        # It could not be started, or an outage ended the attempt: none was used.
        return _Now("retrying", again, step=row.stage, next_attempt_at=at)
    kind = _kind(before)
    left = facts.rules.attempts.get(kind, 1) - before.same_kind
    most = max(row.attempt, min(facts.rules.total, row.attempt - 1 + left))
    return _Now("retrying", f"{_why_again(kind, row.stage)}. {again} "
                            f"(attempt {row.attempt} of {most})",
                step=row.stage, attempt=row.attempt, max_attempts=most, next_attempt_at=at)


def _why_again(kind: FailureKind, stage: str) -> str:
    if kind is FailureKind.UNAVAILABLE:
        own = [s for s in needed_services(stage) if s is not Service.OBJECT_STORE]
        return f"{_SERVICE_NAMES[own[0]] if own else 'A service'} could not be reached"
    return _WHY_AGAIN.get(kind, "Something went wrong")


def _away(facts: StatusFacts, row: StepRow) -> Service | None:
    """The service that holds the step up."""
    return next((service for service in needed_services(row.stage)
                 if (outage := facts.outages.get(service)) is not None
                 and outage.test_step_id != row.id), None)


def _clock(at: datetime, now: datetime) -> str:
    at = at.astimezone(now.tzinfo)
    return f"{at:%H:%M}" if at.date() == now.date() else f"{at.day} {at:%b %H:%M}"


# --- when nothing is left to run ----------------------------------------------


@dataclass(frozen=True)
class _Gap:
    """`short` is without the names of what is missing. `of_figures`: the message counts it
    with the figures."""

    short: str
    names: str = ""
    of_figures: bool = False

    @property
    def in_full(self) -> str:
        return self.short + self.names


def _at_rest(facts: StatusFacts, figures: Figures, gaps: list[_Gap]) -> _Now:
    if facts.never_asked_for:
        return _Now("waiting", "Processing has not been started")
    if not (facts.search_ready or facts.figures_ready):
        return _stopped(facts)
    if facts.search_ready and figures == "ready" and not gaps:
        return _Now("finished", "Search ready. Figures ready")
    first = next((step.name for step in facts.steps if step.stopped), None)
    if _update_failed(facts):
        return _Now("with_gaps", "Update failed. Earlier results are still in use", step=first)
    about_figures = " and ".join(gap.short for gap in gaps if gap.of_figures)
    said = ["Search ready" if facts.search_ready else "Search not ready", {
        "ready": "Figures ready", "incomplete": f"Figures incomplete: {about_figures}",
        "needs_confirmation": CONFIRM_COMPANY, "not_ready": "Figures not ready"}[figures]]
    said += [gap.short for gap in gaps if not gap.of_figures and gap.short not in said]
    return _Now("with_gaps", ". ".join(said), step=first)


def _stopped(facts: StatusFacts) -> _Now:
    step = next((step for step in facts.steps if step.stopped), None)
    if step is None or step.latest is None:
        if any(facts.owed(step) for step in facts.steps):
            return _Now("stopped", "Stopped before it was finished")
        return _Now("stopped", f"Nothing in this PDF could be used. {NEXT_COPY}")
    kind, attempts = _kind(step.latest), step.latest.attempt
    if _no_access(step.latest):
        message = ACCESS_REFUSED
    elif kind is FailureKind.REFUSED and step.name == "ocr":
        message = f"This PDF could not be read. {NEXT_COPY}"
    else:
        message = f"Stopped after {_counted(attempts, 'attempt')}"
        if kind is FailureKind.UNCERTAIN_CHARGE:
            times = facts.rules.attempts.get(kind, 1)
            message += (
                ". Azure may have charged for this PDF without giving a result. Retry sends it "
                "again" + {1: ", which", 2: ", twice if need be, and each time"}.get(
                    times, f", up to {times} times, and each time") + " may be charged")
    return _Now("stopped", message, step=step.name, attempt=attempts)


def _update_failed(facts: StatusFacts) -> bool:
    """Something that is in use was to be made again, and a step on the way to it stopped."""
    for name, usable in ((SEARCH, facts.search_ready), (FIGURES, facts.figures_ready)):
        used = facts.step(name)
        if not usable or used is None or used.done is None:
            continue
        for step in facts.steps:
            if (step.stopped and step.latest is not None
                    and (step.name == name or step.name in used.needs)
                    and step.latest.asked_at > used.done.ended_at):
                return True
    return False


def _figures(facts: StatusFacts) -> Figures:
    if facts.unconfirmed:
        return "needs_confirmation"
    if not facts.figures_ready:
        return "not_ready"
    return "incomplete" if any(_feeds_figures(facts, step) and step.gaps
                               for step in facts.steps) else "ready"


def _feeds_figures(facts: StatusFacts, step: StepFacts) -> bool:
    figures = facts.step(FIGURES)
    return figures is not None and step.name in figures.needs


def _gaps(facts: StatusFacts, figures: Figures) -> list[_Gap]:
    found: list[_Gap] = []
    unmade = {step.name for step in facts.steps if step.stopped or facts.owed(step)}
    for step in facts.steps:
        of_figures = figures == "incomplete" and _feeds_figures(facts, step)
        if step.gaps and not (step.name == FIGURES and figures == "needs_confirmation"):
            found.append(replace(_gap(step.name, step.gaps), of_figures=of_figures))
        if step.stopped:
            found.append(_Gap(f"{step_title(step.name)} stopped"))
        elif facts.owed(step) and step.needs.isdisjoint(unmade):
            found.append(_Gap(f"{step_title(step.name)} not done"))
    if figures == "needs_confirmation":
        found.append(_Gap(CONFIRM_COMPANY))
    return found


def _gap(stage: str, gaps: Mapping[str, object]) -> _Gap:
    if stage == SEARCH:
        return _Gap("No text to search was found")
    if stage == FIGURES:
        return _Gap(CONFIRM_COMPANY if "awaiting_confirmation" in gaps
                    else "No figures were found")
    unnamed = gaps.get("unnamed")
    many = unnamed if isinstance(unnamed, int) else 0
    if stage == "fog_mapping":
        groups = cast("list[Mapping[str, str]]", gaps.get("line_groups") or [])
        names = [_group_name(group) for group in groups]
        what = _counted(len(groups) + many, "group") + " of lines"
    else:
        names = [_plain(heading) for heading in cast("list[str]", gaps.get("sections") or [])]
        what = _counted(len(names) + many, "section")
    return _Gap(f"{what} could not be read", _listed(names, many))


SHOWN_NAMES: Final = 3
LONGEST_NAME: Final = 60


def _listed(names: list[str], unnamed: int) -> str:
    shown = [name for name in names if name][:SHOWN_NAMES]
    if not shown:
        return ""
    others = len(names) + unnamed - len(shown)
    return f": {', '.join(shown)}" + (f" and {others} more" if others else "")


def _group_name(group: Mapping[str, str]) -> str:
    name, basis = _plain(group.get("title") or ""), group.get("basis")
    return f"{name} ({basis})" if name and basis else name


def _plain(name: str) -> str:
    """A title as it is printed: short, and nothing that is an id of ours."""
    name = " ".join(name.split())
    if re.fullmatch(r"[a-z]+(_[a-z]+)+", name):
        name = name.replace("_", " ").capitalize()
    elif " " not in name and re.search(r"[:_/#]", name):
        return ""
    return name if len(name) <= LONGEST_NAME else name[:LONGEST_NAME].rstrip() + "…"


def _counted(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


# --- the steps ----------------------------------------------------------------


def _step_status(
    facts: StatusFacts, step: StepFacts
) -> Literal["done", "running", "queued", "failed", "not_done"]:
    run, row = facts.open_run, step.latest
    if run is None:
        return ("failed" if step.stopped
                else "not_done" if row is None or facts.owed(step) else "done")
    covered = step.name in run.plan or step.name in run.requested_steps
    if row is None or row.run_id != run.id:  # not yet its turn, or none of its steps
        if covered:
            return "queued"
        return ("failed" if step.stopped
                else "done" if row is not None and row.status == StageStatus.DONE
                else "not_done")
    if row.status == StageStatus.FAILED:
        # It runs once more if it was asked for again, or waits for an earlier step.
        return "failed" if step.stopped and step.name not in run.requested_steps else "queued"
    return {StageStatus.RUNNING: "running", StageStatus.DONE: "done"}.get(
        StageStatus(row.status), "queued")  # type: ignore[return-value]


def _step_out(facts: StatusFacts, step: StepFacts) -> StepOut:
    status, row = _step_status(facts, step), step.latest
    problem = (public_message(_kind(row), step.name, row.attempt, no_access=_no_access(row))
               if status == "failed" and row is not None else None)
    return StepOut(name=step.name, title=step_title(step.name), status=status, problem=problem)


def _no_access(row: StepRow) -> bool:
    return NO_ACCESS in (row.gaps or {})


def _kind(row: StepRow) -> FailureKind:
    return known_kind(row.error_kind)


def known_kind(stored: str | None) -> FailureKind:
    """Failures from before they had a kind were all tried and given up alike."""
    try:
        return FailureKind(stored or "")
    except ValueError:
        return FailureKind.CODE_ERROR


def public_failure(row: StageRun) -> str | None:
    """What anyone is told of an attempt: the technical text is for admins only."""
    if row.status != StageStatus.FAILED:
        return None
    return public_message(known_kind(row.error_kind), row.stage_name, row.attempt,
                          no_access=NO_ACCESS in (row.gaps or {}))
