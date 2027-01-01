"""What becomes of a Report when a service it needs is down, busy or refuses (E2 spec
§10: F6 to F9, F16). See test_processing_failures.py for how scenarios are written.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import httpx
import pytest

from tests.harness.processing.bounds import LOST_STEP, REPORT, RETRIED
from tests.harness.processing.cluster import Refused
from tests.harness.processing.fake_azure import Reply, asks_for_a_label
from tests.harness.processing.outcomes import (
    SECTIONS,
    STEPS,
    assert_clean,
    finish,
    most_attempts,
    needing_retry,
    repeated_paid_calls,
    steps_of,
    stop,
    unreported_losses,
)
from tests.harness.processing.situations import (
    fails_today,
    has_happened,
    new_report,
    prove,
    reach,
    semantic_alone,
    setting_up,
    upload,
)
from tests.harness.processing.waiting import ReplicaCrashed, Snapshot

pytestmark = [pytest.mark.integration, pytest.mark.harness(epic="E2")]


async def _postgres_answers(c) -> bool:
    try:
        await c.stores.query("SELECT 1")
    except Exception:
        return False
    return True


# However long a service is away, a step that needs it has no more attempts than it takes
# to find that out.
ATTEMPTS = 3


async def _uses_few_attempts(c, scenario, *docs: str) -> None:
    most = await most_attempts(c, *docs)
    scenario.measure(most_attempts=most, reports_needing_retry=await needing_retry(c, *docs))
    assert most <= ATTEMPTS, f"a step was at its attempt {most}"


# --- Postgres -----------------------------------------------------------------


async def test_f6a_postgres_down_during_a_step(c, azure, scenario) -> None:
    scenario.row("F6a", fault="Postgres restarted while `semantic` waits for Azure",
                 expected="recovered", epic="E2")
    doc = await semantic_alone(c, azure)
    try:
        await c.stop_service("postgres")
        prove("Postgres is down", not await _postgres_answers(c))
    finally:
        await c.start_service("postgres")
    azure.release("chat")

    with scenario.recovering():
        await finish(c, azure, doc, within=LOST_STEP)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure))
    await assert_clean(c, azure, doc)


async def test_f6b_postgres_down_when_a_step_finishes(c, azure, scenario) -> None:
    scenario.row("F6b", fault="Postgres down when `semantic` finishes, back 15 s later",
                 expected="recovered", epic="E2")
    doc = await semantic_alone(c, azure)
    try:
        await c.stop_service("postgres")
        azure.release("chat")
        await has_happened("every section was answered",
                           lambda: len(set(azure.labels.answered)) >= SECTIONS, timeout_s=60)
        await asyncio.sleep(15)
        prove("Postgres is down", not await _postgres_answers(c))
    finally:
        await c.start_service("postgres")

    with scenario.recovering():
        await finish(c, azure, doc, within=LOST_STEP)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure))
    await assert_clean(c, azure, doc)


# --- MinIO and the vector store -----------------------------------------------


async def test_f7a_minio_down(c, azure, scenario) -> None:
    scenario.row("F7a", fault="MinIO down when `ocr` stores its result, back 60 s later",
                 expected="recovered without using up attempts", epic="E2")
    azure.delay("ocr", 45)  # longer than MinIO may take to stop
    doc = await upload(c)
    await has_happened("the OCR is at Azure", lambda: azure.ocr_polls > 0)
    try:
        await c.stop_service("minio")
        prove("the result is not collected yet", azure.ocr_collects == 0)
        await has_happened("the worker has the result", lambda: azure.ocr_collects > 0)
        # MinIO's client tries for over 20 s by itself.
        await asyncio.sleep(60)
    finally:
        await c.start_service("minio")

    with scenario.recovering():
        await finish(c, azure, doc, within=RETRIED)
    await _uses_few_attempts(c, scenario, doc)
    await assert_clean(c, azure, doc)


async def test_f7b_the_vector_store_down(c, azure, scenario) -> None:
    scenario.row("F7b", fault="vector store down when `index` writes to it, back 20 s later",
                 expected="recovered without using up attempts", epic="E2")
    azure.down("vectors")
    doc = await upload(c)
    await has_happened("an upsert failed", lambda: azure.faulted["vectors"] > 0)
    await asyncio.sleep(20)
    azure.up("vectors")

    with scenario.recovering():
        await finish(c, azure, doc, within=RETRIED)
    await _uses_few_attempts(c, scenario, doc)
    await assert_clean(c, azure, doc)


# --- Azure is busy, slow or down ----------------------------------------------


async def test_f8_short_faults_of_azure(c, azure, scenario) -> None:
    scenario.row("F8-short", fault="one 429 asking for 2 s, one dropped connection and one 503, "
                                   "each on a model call; one 503 on OCR",
                 expected="recovered within the step, by the quick attempts of each call",
                 epic="E2")
    azure.script("ocr", Reply(status=503))
    azure.script("chat", Reply(status=429, retry_after="2"), Reply(drop="before"),
                 Reply(status=503))
    doc = await upload(c)

    await finish(c, azure, doc, within=REPORT)
    prove("every fault happened", azure.faulted == {"ocr": 1, "chat": 3})
    await assert_clean(c, azure, doc)


async def test_f8a_azure_rate_limits(c, azure, scenario) -> None:
    scenario.row("F8a", fault="429 on section labels, asking for 90 s: longer than a call waits",
                 expected="recovered", epic="E2")
    azure.down("chat", Reply(status=429, retry_after="90"), only=asks_for_a_label)
    doc = await upload(c)
    await has_happened("two sections were refused", lambda: azure.labels.faulted >= 2)
    await asyncio.sleep(2)
    azure.up("chat")

    with scenario.recovering():
        await finish(c, azure, doc, within=RETRIED)
    await assert_clean(c, azure, doc)


async def test_f8b_azure_times_out(clusters, azure, scenario) -> None:
    scenario.row("F8b", fault="two sections time out in all 4 quick attempts (timeout set to "
                              "5 s; the default is 60 s)",
                 expected="recovered", epic="E2")
    c = await clusters.get(env={"FDI_MODEL_TIMEOUT_SECONDS": "5"})
    azure.hold("chat", only=asks_for_a_label)
    doc = await upload(c)
    await has_happened("two sections were asked four times each", lambda: [
        n for _, n in Counter(azure.labels.answered).most_common(2)] == [4, 4])
    await asyncio.sleep(6)  # the last attempt times out too
    azure.release("chat")

    with scenario.recovering():
        await finish(c, azure, doc, within=RETRIED)
    await assert_clean(c, azure, doc)


@fails_today(10)  # `fog_mapping` stores calls that failed as answers
async def test_f8c_azure_down_for_longer_than_the_quick_attempts(c, azure, scenario) -> None:
    scenario.row("F8c", fault="Azure OpenAI answers 503 for 60 s",
                 expected="recovered; the breaker opens and closes", epic="E2")
    azure.down("chat")
    doc = await upload(c)
    await has_happened("the outage is felt", lambda: azure.faulted["chat"] > 0)
    await asyncio.sleep(60)
    prove("two sections used up their quick attempts", azure.labels.faulted >= 8)
    await has_happened("line mappings failed too", lambda: azure.mappings.faulted >= 4)
    azure.up("chat")

    try:
        with scenario.recovering():
            await finish(c, azure, doc, within=RETRIED)
    finally:
        scenario.note(f"missing in steps recorded as done: {await unreported_losses(c, doc)}")
    await _uses_few_attempts(c, scenario, doc)
    await assert_clean(c, azure, doc)


# --- Azure refuses ------------------------------------------------------------


async def test_f9a_ocr_refuses_the_pdf(c, azure, scenario) -> None:
    scenario.row("F9a", fault="Azure refuses the PDF (400)",
                 expected="stopped with a reason, no retry", epic="E2")
    azure.script("ocr", Reply(status=400))
    doc = await upload(c)

    stopped = await stop(c, doc, "ocr", within=REPORT)
    prove("the PDF was refused", azure.faulted["ocr"] == 1)
    scenario.note(f"the reason recorded: {str(stopped['error'])[:160]!r}")
    assert stopped["error_kind"] == "refused"
    assert azure.ocr_submits == 0, "the PDF was sent again"
    await assert_clean(c, azure, doc)


@fails_today(10)
async def test_f9b_azure_refuses_the_key(c, azure, scenario) -> None:
    scenario.row("F9b", fault="Azure OpenAI refuses the key (401)",
                 expected="stopped with a reason, no retry; what is missing is reported",
                 epic="E2")
    azure.down("chat", Reply(status=401))
    doc = await upload(c)

    stopped = await stop(c, doc, "semantic", within=REPORT)
    prove("labels and mappings were refused", azure.labels.faulted > 0 < azure.mappings.faulted)
    scenario.note(f"the reason recorded: {str(stopped['error'])[:160]!r}")
    asked_again = len(azure.chat_requests) - len(set(azure.chat_requests))
    assert asked_again == 0, f"{asked_again} refused question(s) were asked again"
    await assert_clean(c, azure, doc)
    lost = await unreported_losses(c, doc)
    assert not lost, f"recorded as done, though failed calls left out: {lost}"


# --- Redis --------------------------------------------------------------------


async def test_f16_redis_down(c, azure, scenario) -> None:
    scenario.row("F16", fault="Redis down during processing and for an upload",
                 expected="no effect on uploads or processing", epic="E2")
    azure.delay("ocr", 10)
    under_way = await upload(c)
    await has_happened("its OCR is at Azure", lambda: azure.ocr_polls > 0)
    await c.stop_service("redis")

    pdf, year = new_report()
    docs, refusal = [under_way], ""
    try:
        docs.append(await c.upload(pdf, year=year))
    except (Refused, httpx.TimeoutException) as exc:
        refusal = f"{type(exc).__name__}: {str(exc)[:200]}"
    processing = "finished"
    try:
        await finish(c, azure, *docs, within=RETRIED)
    except (AssertionError, TimeoutError, ReplicaCrashed) as exc:
        processing = str(exc)
    scenario.note(f"upload while Redis is down: {refusal or 'accepted'}")
    scenario.note(f"processing while Redis is down: {processing.partition(chr(10))[0]}")
    assert not refusal, f"the upload failed: {refusal}; processing: {processing}"
    assert processing == "finished", processing
    for doc in docs:
        await assert_clean(c, azure, doc)


# --- A long outage, with and without the circuit breakers ------------------------------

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
        assert retry == 0 and most <= ATTEMPTS
