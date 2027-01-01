"""An outage of half an hour, with and without the circuit breakers (E2 spec §10: P2). See
test_processing_failures.py for how scenarios are written.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.harness.processing.bounds import OUTAGE_ATTEMPTS
from tests.harness.processing.outcomes import STEPS, most_attempts, needing_retry, steps_of
from tests.harness.processing.situations import new_report, prove, reach, setting_up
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
