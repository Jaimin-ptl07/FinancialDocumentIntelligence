"""The moments at which scenarios inject their faults, and the marks they carry."""

import itertools
from collections.abc import Callable
from datetime import datetime

import pytest

from tests.harness.plugin import Scenario
from tests.harness.processing.cluster import Cluster
from tests.harness.processing.fake_azure import FakeAzure, asks_for_a_label
from tests.harness.processing.outcomes import (
    AFTER_SEMANTIC,
    STEPS,
    FaultNotInjected,
    finish,
    next_attempt_seconds,
    repeated_paid_calls,
    setting_up,
    steps_of,
)
from tests.harness.processing.report import REPORT_PDF
from tests.harness.processing.waiting import Snapshot, hold_still

# Until a Report reaches some step, with one worker on a slow machine.
REACH_SECONDS = 150.0

_numbers = itertools.count(1)


def fails_today(*tasks: int) -> pytest.MarkDecorator:
    """The product does not do this yet; E2's `tasks` will. The last one removes the mark."""
    reason = f"E2 Task{'s' if len(tasks) > 1 else ''} {' and '.join(map(str, tasks))}"
    return pytest.mark.xfail(strict=True, reason=reason, raises=(AssertionError, TimeoutError))


def new_report() -> tuple[bytes, str]:
    """(pdf, Fiscal year) of a Report no cluster has: the product takes the same
    bytes, or a second one for a year, as the same Report. Its content is always the
    same. A PDF may end with a comment. The years are two apart, since a Report also
    states the figures of the year before its own."""
    n = 2 * next(_numbers)
    return REPORT_PDF + b"%% copy %d\n" % n, f"FY{1900 + n}-{1901 + n}"


async def upload(c: Cluster) -> str:
    pdf, year = new_report()
    with setting_up():
        return await c.upload(pdf, year=year)


async def reach(c: Cluster, situation: Callable[[Snapshot], bool],
                timeout_s: float = REACH_SECONDS) -> None:
    with setting_up():
        await c.until(situation, timeout_s)


async def has_happened(what: str, happened: Callable[[], bool],
                       timeout_s: float = REACH_SECONDS) -> None:
    """Wait for something outside Postgres, such as a count of the fake."""
    async def look() -> bool:
        return happened()

    try:
        await hold_still(look, bool, seconds=0, timeout_s=timeout_s)
    except TimeoutError as exc:
        raise FaultNotInjected(f"{what}: not within {timeout_s:.0f} s") from exc


def prove(what: str, holds: bool) -> None:
    """The fault really is what the scenario says it is."""
    if not holds:
        raise FaultNotInjected(f"not so: {what}")


async def recover(c: Cluster, azure: FakeAzure, scenario: Scenario, *docs: str, step: str,
                  since: datetime, within: float) -> None:
    """Wait until the Reports whose `step` was interrupted at `since` are finished, and
    measure what the interruption cost, also if they do not finish."""
    try:
        with scenario.recovering():
            await finish(c, azure, *docs, within=within)
    finally:
        scenario.measure(repeated_paid_calls=repeated_paid_calls(azure, reports=len(docs)))
        waited = [seconds for doc in docs
                  if (seconds := await next_attempt_seconds(c, doc, step, since)) is not None]
        if waited:
            scenario.measure(next_attempt_seconds=max(waited))


async def semantic_alone(c: Cluster, azure: FakeAzure) -> str:
    """Upload a Report and wait until everything is done but `semantic`, which is
    held in a call, and what waits for it. Returns the Report."""
    azure.delay("chat", 8, only=asks_for_a_label)
    doc = await upload(c)

    def reached(snapshot: Snapshot) -> bool:
        latest = steps_of(snapshot, doc)
        return (latest.get("semantic") == "running"
                and all(latest.get(step) == "done" for step in STEPS
                        if step != "semantic" and step not in AFTER_SEMANTIC))

    await reach(c, reached)
    azure.hold("chat")
    azure.delay("chat", 0)
    return doc
