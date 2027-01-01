"""What needs a cluster with settings of its own (E2 spec §10): an outage of half an hour,
with and without the circuit breakers (P2), and a lost worker when Azure's steps have a lane
of their own. See test_processing_failures.py for how scenarios are written.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.harness.processing.bounds import LOST_STEP, OUTAGE_ATTEMPTS
from tests.harness.processing.fake_azure import asks_for_a_label
from tests.harness.processing.outcomes import (
    STEPS,
    assert_clean,
    most_attempts,
    needing_retry,
    repeated_paid_calls,
    steps_of,
)
from tests.harness.processing.situations import (
    has_happened,
    new_report,
    prove,
    reach,
    recover,
    setting_up,
    upload,
)
from tests.harness.processing.waiting import Snapshot

pytestmark = [pytest.mark.integration, pytest.mark.harness(epic="E2")]

# An outage of 30 minutes, and every wait of the product that it meets, 15 times shorter.
_SCALE = 15
_LONG_OUTAGE = {
    "FDI_STEP_RETRY_FIRST_WAIT_SECONDS": str(30 / _SCALE),
    "FDI_STEP_RETRY_LONGEST_WAIT_SECONDS": str(900 / _SCALE),
    "FDI_CIRCUIT_BREAKER_FIRST_COOLDOWN_SECONDS": str(30 / _SCALE),
    "FDI_CIRCUIT_BREAKER_LONGEST_COOLDOWN_SECONDS": str(600 / _SCALE),
    "FDI_OUTBOX_RELAY_INTERVAL_SECONDS": "0.5",
}


@pytest.mark.parametrize("breakers", ["on", "off"])
async def test_p2_ten_reports_and_an_outage_of_half_an_hour(
    clusters, azure, scenario, breakers: str
) -> None:
    """How many Reports somebody has to retry afterwards. The vector store is the service
    that is away: it refuses at once, so only the waits take time, which are scaled. The
    half hour begins when nothing is left for any Report but to be indexed."""
    scenario.row(f"P2-{breakers}", fault=f"vector store away for 30 minutes (15 times faster) "
                 f"with 10 Reports, circuit breakers {breakers}",
                 expected="no Report needs a manual Retry" if breakers == "on"
                 else "recorded, to compare", epic="E2")
    c = await clusters.get(env={
        **_LONG_OUTAGE, "FDI_CIRCUIT_BREAKERS_ENABLED": str(breakers == "on").lower()})
    azure.delay("chat", 0.05)
    azure.delay("ocr", 1)
    azure.down("vectors")
    with setting_up():
        docs = await c.upload_together([new_report() for _ in range(10)])

    def only_indexing_is_left(snapshot: Snapshot) -> bool:
        latest = [steps_of(snapshot, doc) for doc in docs]
        return all(steps.get("index") in ("queued", "failed") and all(
            steps.get(step) == "done" for step in STEPS if step != "index") for steps in latest)

    await reach(c, only_indexing_is_left, timeout_s=900)
    prove("the vector store was asked", azure.faulted["vectors"] > 0)
    await asyncio.sleep(1800 / _SCALE)
    azure.up("vectors")

    with scenario.recovering():
        await c.until(lambda snapshot: snapshot.open_runs.isdisjoint(docs), timeout_s=300)
    retry, most = await needing_retry(c, *docs), await most_attempts(c, *docs)
    scenario.measure(reports_needing_retry=retry, most_attempts=most)
    scenario.note(f"breakers {breakers}: {retry} of {len(docs)} Reports need a manual Retry; "
                  f"a step had at most {most} attempts; "
                  f"{azure.faulted['vectors']} requests were refused")
    if breakers == "on":
        assert retry == 0 and most <= OUTAGE_ATTEMPTS


async def test_f2_lanes_the_worker_of_azures_lane_killed_during_semantic(
    clusters, azure, scenario
) -> None:
    scenario.row("F2-lanes", fault="two lanes; `azure-worker` killed during `semantic`, in its "
                                   "5th call",
                 expected="recovered; at most the call it was in is repeated", epic="E2")
    c = await clusters.get(env={"FDI_SPLIT_LANES": "true"})
    azure.delay("chat", 3, only=asks_for_a_label)
    doc = await upload(c)
    await has_happened("semantic is in its 5th call", lambda: len(azure.labels.answered) >= 5)
    await reach(c, lambda s: s.latest(doc, "semantic") == "running")
    killed_at = await c.stores.now()
    await c.kill("azure-worker")
    azure.delay("chat", 0)
    await c.start("azure-worker")

    await recover(c, azure, scenario, doc, step="semantic", since=killed_at, within=LOST_STEP)
    runs = [s for s in await c.stores.steps(doc) if s["stage_name"] == "semantic"]
    assert [s["error_kind"] for s in runs] == ["worker_lost", None], "the other worker had it"
    repeated = repeated_paid_calls(azure)
    assert repeated <= 1, f"{repeated} model calls were paid for twice"
    await assert_clean(c, azure, doc)
