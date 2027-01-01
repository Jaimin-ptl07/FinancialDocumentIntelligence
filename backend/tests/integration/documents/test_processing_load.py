"""How fast Reports are processed without faults, many at once, and an everyday one during
a Batch (E2 spec §10: P1 and F13). See test_processing_failures.py for how scenarios are
written.
"""

from __future__ import annotations

import math
from datetime import datetime
from statistics import median

import pytest

from tests.harness.processing.bounds import REPORT
from tests.harness.processing.outcomes import (
    assert_clean,
    finish,
    is_processed,
    repeated_paid_calls,
)
from tests.harness.processing.situations import new_report, reach, setting_up

pytestmark = [pytest.mark.integration, pytest.mark.harness(epic="E2")]

_RUNS = 3
_REPORTS = 10


async def _process(c, azure, count: int, *, within: float) -> tuple[float, float]:
    """Upload `count` Reports at once; returns Reports per minute, from the first
    upload until the last step of all, and the 95th percentile of the seconds each
    took from its own upload to its own last step. All times are the database's."""
    with setting_up():
        docs = await c.upload_together([new_report() for _ in range(count)])
    await finish(c, azure, *docs, within=within)
    for doc in docs:
        await assert_clean(c, azure, doc)
    times = await c.stores.rows(
        "SELECT d.created_at AS uploaded, max(s.updated_at) AS finished FROM document d "
        "JOIN stage_run s ON s.doc_id = d.id WHERE d.id = ANY($1) GROUP BY d.id", docs)
    uploaded: list[datetime] = [t["uploaded"] for t in times]
    finished: list[datetime] = [t["finished"] for t in times]
    seconds = sorted((f - u).total_seconds() for u, f in zip(uploaded, finished, strict=True))
    whole = (max(finished) - min(uploaded)).total_seconds()
    return 60 * count / whole, seconds[math.ceil(0.95 * count) - 1]


async def test_p1_ten_reports_without_faults(c, azure, scenario) -> None:
    scenario.row("P1", fault="none: 10 Reports at once, median of 3 runs",
                 expected="all finish", epic="E2")
    per_minute, p95 = [], []
    for run in range(1, _RUNS + 1):
        azure.reset()
        azure.delay("chat", 0.05)
        azure.delay("ocr", 1)
        speed, slowest = await _process(c, azure, _REPORTS, within=900)
        per_minute.append(speed)
        p95.append(slowest)
        scenario.note(f"run {run}: {speed:.2f} Reports per minute, p95 {slowest:.1f} s")
        assert repeated_paid_calls(azure, reports=_REPORTS) == 0
    scenario.measure(reports_per_minute=round(median(per_minute), 3),
                     p95_report_seconds=round(median(p95), 1))
    spread = (max(per_minute) - min(per_minute)) / median(per_minute)
    scenario.note(f"the runs lie {spread:.0%} of the median apart")


async def test_f13a_twenty_uploads_at_once(c, azure, scenario) -> None:
    scenario.row("F13a", fault="20 uploads at once", expected="all finish", epic="E2")
    azure.delay("chat", 0.05)
    azure.delay("ocr", 1)
    speed, slowest = await _process(c, azure, 20, within=1200)
    scenario.note(f"{speed:.2f} Reports per minute, p95 {slowest:.1f} s")
    scenario.measure(burst_reports_per_minute=round(speed, 3),
                     burst_p95_report_seconds=round(slowest, 1))
    assert repeated_paid_calls(azure, reports=20) == 0


async def test_f13b_an_ordinary_upload_during_a_batch(c, azure, scenario) -> None:
    scenario.row("F13b", fault="an ordinary upload during a Batch of 6",
                 expected="it is not stuck behind the Batch", epic="E2")
    azure.delay("chat", 0.5)
    azure.delay("ocr", 1)
    with setting_up():
        batch, docs = await c.start_batch([new_report() for _ in range(6)])
    await reach(c, lambda s: any(s.latest(doc, "semantic") == "running" for doc in docs),
                4 * REPORT)
    pdf, year = new_report()
    everyday = await c.upload(pdf, year=year)
    open_then: list[str] = []

    def processed(snapshot) -> bool:
        open_then[:] = [doc for doc in docs if doc in snapshot.open_runs]
        return is_processed(snapshot, [everyday])

    seconds = await c.until(processed, 2 * REPORT)
    scenario.note(f"processed after {seconds:.1f} s, with {len(open_then)} of the Batch's 6 "
                  "Reports unfinished")
    scenario.measure(everyday_report_seconds=round(seconds, 1))
    # A Batch goes Report by Report, one step at a time: meanwhile it can finish the one it
    # was at and, in the place the ordinary one leaves free, hardly more than another.
    assert len(open_then) >= 4, "the Batch went first"

    await finish(c, azure, everyday, *docs, within=6 * REPORT)
    for doc in (everyday, *docs):
        await assert_clean(c, azure, doc)
    assert (await c.request("GET", f"/api/v1/batches/{batch}")).json()["status"] == "finished"
