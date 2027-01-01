"""What becomes of a Report when a service it needs is down, busy or refuses (E2 spec
§10: F6 to F9, F16). A long outage is in
test_processing_long_outage.py. See test_processing_failures.py for how scenarios are
written.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import httpx
import pytest

from tests.harness.processing.bounds import (
    BACKOFF,
    LOST_STEP,
    OUTAGE_ATTEMPTS,
    REPORT,
    RETRIED,
)
from tests.harness.processing.cluster import Refused
from tests.harness.processing.fake_azure import Reply, asks_for_a_label
from tests.harness.processing.outcomes import (
    SECTIONS,
    assert_clean,
    finish,
    most_attempts,
    needing_retry,
    repeated_paid_calls,
    stop,
    unreported_losses,
)
from tests.harness.processing.situations import (
    has_happened,
    new_report,
    prove,
    semantic_alone,
    upload,
)
from tests.harness.processing.waiting import ReplicaCrashed

pytestmark = [pytest.mark.integration, pytest.mark.harness(epic="E2")]


async def _postgres_answers(c) -> bool:
    try:
        await c.stores.query("SELECT 1")
    except Exception:
        return False
    return True


async def _uses_few_attempts(c, scenario, *docs: str) -> None:
    most = await most_attempts(c, *docs)
    scenario.measure(most_attempts=most, reports_needing_retry=await needing_retry(c, *docs))
    assert most <= OUTAGE_ATTEMPTS, f"a step was at its attempt {most}"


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
    scenario.row("F6b", fault="Postgres down during the last call of `semantic`, back 15 s later",
                 expected="recovered; at most 1 call repeated", epic="E2")

    def in_its_last_call() -> bool:
        return len(set(azure.labels.answered)) >= SECTIONS

    doc = await semantic_alone(c, azure)
    try:
        # Each answer is saved as it arrives, so `semantic` gets to its end only with
        # Postgres there. Its last call is held until Postgres is down.
        if not in_its_last_call():
            azure.release("chat")
            azure.hold("chat", only=lambda _: in_its_last_call())
        await has_happened("every section was answered", in_its_last_call, timeout_s=60)
        await c.stop_service("postgres")
        azure.release("chat")
        await asyncio.sleep(15)
        prove("Postgres is down", not await _postgres_answers(c))
    finally:
        await c.start_service("postgres")

    with scenario.recovering():
        await finish(c, azure, doc, within=LOST_STEP)
    # None if Postgres is back before the lease runs out, else the one being saved.
    repeated = repeated_paid_calls(azure)
    scenario.measure(repeated_paid_calls=repeated)
    assert repeated <= 1, f"{repeated} model calls were paid for twice"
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
    assert azure.ocr_submits == 1, f"OCR was paid for {azure.ocr_submits} times"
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
                 expected="recovered: the model calls within the step, by their quick attempts; "
                          "the OCR, which is never sent twice by itself, in its next attempt",
                 epic="E2")
    azure.script("ocr", Reply(status=503))
    azure.script("chat", Reply(status=429, retry_after="2"), Reply(drop="before"),
                 Reply(status=503))
    doc = await upload(c)

    await finish(c, azure, doc, within=BACKOFF[0] + REPORT)
    prove("every fault happened", azure.faulted == {"ocr": 1, "chat": 3})
    assert azure.ocr_submits == 1, f"OCR was paid for {azure.ocr_submits} times"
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


async def test_f8c_azure_down_for_longer_than_the_quick_attempts(c, azure, scenario) -> None:
    scenario.row("F8c", fault="Azure OpenAI answers 503 for 60 s",
                 expected="recovered without using up attempts", epic="E2")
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


async def test_f9b_azure_refuses_the_key(c, azure, scenario) -> None:
    scenario.row("F9b", fault="Azure OpenAI refuses the key (401)",
                 expected="`semantic` stopped with a reason, no retry; what is missing is "
                          "reported",
                 epic="E2")
    azure.down("chat", Reply(status=401))
    doc = await upload(c)

    # The lines that need no model still give figures, so the Report is of use (spec §9).
    stopped = await stop(c, doc, "semantic", within=REPORT, outcome="with_gaps")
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
