"""What becomes of a Report when a worker, a message or a step is lost (E2 spec §10).

Real workers, API and relay against a fake Azure; see tests/harness/processing. The
outcomes are those the spec asks for. A scenario today's pipeline fails carries
`fails_today(task)`, naming the E2 task that is to make it pass.
Outages of a service are in test_processing_outages.py, load in test_processing_load.py.
"""

from __future__ import annotations

import hashlib

import pytest

from tests.harness.processing.fake_azure import Reply, asks_for_a_label
from tests.harness.processing.outcomes import (
    assert_clean,
    finish,
    next_attempt_seconds,
    repeated_paid_calls,
    settle,
    steps_of,
    stop,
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
from tests.harness.processing.waiting import hold_still

pytestmark = [pytest.mark.integration, pytest.mark.harness(epic="E2")]


# --- a worker is lost ---------------------------------------------------------


@fails_today(5)
async def test_f1_a_worker_killed_during_a_local_step(c, azure, scenario) -> None:
    scenario.row("F1", fault="worker killed during a local step (`index`)",
                 expected="recovered", epic="E2")
    azure.delay("vectors", 60)
    doc = await upload(c)
    await has_happened("the entries reached the vector store", lambda: bool(azure.vectors_of(doc)))
    await reach(c, lambda s: s.latest(doc, "index") == "running")
    killed_at = await c.stores.now()
    await c.kill("worker")
    azure.delay("vectors", 0)
    await c.start("worker")

    with scenario.recovering():
        await finish(c, doc, within=120)
    scenario.measure(next_attempt_seconds=await next_attempt_seconds(c, doc, "index", killed_at),
                     repeated_paid_calls=repeated_paid_calls(azure))
    await assert_clean(c, azure, doc)


@fails_today(9)
async def test_f2_a_worker_killed_during_semantic(c, azure, scenario) -> None:
    scenario.row("F2", fault="worker killed during `semantic`, in its 5th call",
                 expected="recovered; at most 1 call repeated", epic="E2")
    azure.delay("chat", 3, only=asks_for_a_label)
    doc = await upload(c)
    await has_happened("semantic is in its 5th call", lambda: len(azure.chat_calls) >= 5)
    await reach(c, lambda s: s.latest(doc, "semantic") == "running")
    killed_at = await c.stores.now()
    await c.kill("worker")
    azure.delay("chat", 0)
    await c.start("worker")

    with scenario.recovering():
        await finish(c, doc, within=120)
    repeated = repeated_paid_calls(azure)
    scenario.measure(
        next_attempt_seconds=await next_attempt_seconds(c, doc, "semantic", killed_at),
        repeated_paid_calls=repeated)
    assert repeated <= 1, f"{repeated} model calls were paid for twice"
    await assert_clean(c, azure, doc)


@fails_today(11)
async def test_f3_a_worker_killed_after_ocr_was_accepted(c, azure, scenario) -> None:
    scenario.row("F3", fault="worker killed after Azure accepted the OCR",
                 expected="recovered; no second OCR charge", epic="E2")
    azure.delay("ocr", 30)
    doc = await upload(c)
    # It asks for the result, so it has the reply to its submission.
    await has_happened("the worker asks for the result", lambda: azure.ocr_polls > 0)
    prove("the result is not collected yet", azure.ocr_collects == 0)
    killed_at = await c.stores.now()
    await c.kill("worker")
    await c.start("worker")

    with scenario.recovering():
        await finish(c, doc, within=180)
    scenario.measure(next_attempt_seconds=await next_attempt_seconds(c, doc, "ocr", killed_at),
                     repeated_paid_calls=repeated_paid_calls(azure))
    assert azure.ocr_submits == 1, f"OCR was paid for {azure.ocr_submits} times"
    await assert_clean(c, azure, doc)


@fails_today(11)
async def test_f4_a_worker_killed_while_ocr_was_being_sent(c, azure, scenario) -> None:
    scenario.row("F4", fault="worker killed while the OCR was being sent: Azure has it, "
                             "its reply is lost",
                 expected="one repeat, both charges counted", epic="E2")
    azure.script("ocr", Reply(drop="after", wait=60))
    doc = await upload(c)
    await has_happened("Azure has the submission", lambda: azure.ocr_submits == 1)
    killed_at = await c.stores.now()
    await c.kill("worker")
    prove("the worker never learned that it was accepted", azure.ocr_polls == 0)
    await c.start("worker")

    with scenario.recovering():
        await finish(c, doc, within=120)
    charges = await c.stores.count("ocr_usage_event", doc_id=doc)
    scenario.measure(next_attempt_seconds=await next_attempt_seconds(c, doc, "ocr", killed_at),
                     repeated_paid_calls=repeated_paid_calls(azure), charges_counted=charges)
    assert azure.ocr_submits == 2, f"OCR was sent {azure.ocr_submits} times"
    assert charges == 2, f"{charges} of the 2 OCR charges is counted"
    await assert_clean(c, azure, doc)


# --- a message is lost, or comes more than once -------------------------------


async def test_f5a_rabbitmq_restarted(c, azure, scenario) -> None:
    scenario.row("F5a", fault="RabbitMQ restarted while a step runs", expected="recovered",
                 epic="E2")
    azure.delay("chat", 2, only=asks_for_a_label)
    doc = await upload(c)
    await has_happened("semantic is in its 2nd call", lambda: len(azure.chat_calls) >= 2)
    with setting_up():
        held = (await c.stores.queue()).held
    prove("a worker holds a message", held > 0)
    try:
        await c.stop_service("rabbitmq")
    finally:
        await c.start_service("rabbitmq")
    scenario.note(f"{held} message(s) were held by the worker when RabbitMQ stopped")

    with scenario.recovering():
        await finish(c, doc, within=150)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure))
    await assert_clean(c, azure, doc)


@fails_today(5)
async def test_f5b_the_queue_emptied(c, azure, scenario) -> None:
    scenario.row("F5b", fault="RabbitMQ loses the messages it holds", expected="recovered",
                 epic="E2")
    await c.kill("worker")
    doc = await upload(c)
    prove("the first step waits in the queue", (await c.stores.queue()).waiting == 1)
    await c.purge_queue()
    prove("the queue is empty", (await c.stores.queue()).empty)
    await c.start("worker")

    with scenario.recovering():
        await finish(c, doc, within=60)
    await assert_clean(c, azure, doc)


async def test_f10_the_same_message_delivered_five_times(c, azure, scenario) -> None:
    scenario.row("F10", fault="the same message delivered 5 times",
                 expected="one execution, no duplicates", epic="E2")
    azure.delay("ocr", 3)  # some copies come while the first is at work, some after it
    await c.kill("worker")
    doc = await upload(c)
    with setting_up():
        await c.stores.repeat_message(4)
    prove("five copies wait", (await c.stores.queue()).waiting == 5)
    await c.start("worker")

    await finish(c, doc, within=180)
    repeated = repeated_paid_calls(azure)
    runs = [s for s in await c.stores.steps(doc) if s["stage_name"] == "ocr"]
    scenario.measure(repeated_paid_calls=repeated)
    scenario.note(f"{len(runs)} `ocr` record(s), {azure.ocr_submits} OCR sent to Azure")
    assert azure.ocr_submits == 1, f"OCR was done {azure.ocr_submits} times"
    assert repeated == 0, f"{repeated} paid calls were repeated"
    await assert_clean(c, azure, doc)


@fails_today(5)
async def test_f12_the_last_of_several_inputs_lost(c, azure, scenario) -> None:
    scenario.row("F12", fault="`semantic`, the last input `chunks` and `knowledge` wait for, "
                              "is lost with its worker and its message",
                 expected="recovered", epic="E2")
    doc = await semantic_alone(c, azure)
    await c.kill("worker")
    await c.take_back_messages()
    await reach(c, lambda s: s.queue is not None and s.queue.waiting > 0 and s.queue.held == 0)
    await c.purge_queue()
    prove("the queue is empty", (await c.stores.queue()).empty)
    azure.release("chat")
    await c.start("worker")

    with scenario.recovering():
        await finish(c, doc, within=90)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure))
    await assert_clean(c, azure, doc)


# --- a step that cannot succeed -----------------------------------------------


async def test_f11a_a_step_that_always_raises(c, azure, scenario) -> None:
    scenario.row("F11a", fault="`index` always raises: the vector store refuses the entries (422)",
                 expected="stopped with a reason", epic="E2")
    azure.down("vectors", Reply(status=422))
    doc = await upload(c)
    await has_happened("the entries were refused", lambda: azure.faulted["vectors"] > 0)

    stopped = await stop(c, doc, "index", within=180)
    runs = [s for s in await c.stores.steps(doc) if s["stage_name"] == "index"]
    scenario.measure(attempts=len(runs))
    scenario.note(f"the reason recorded: {str(stopped['error'])[:160]}")
    # Spec §5.1: two attempts for a failure nobody foresaw.
    assert len(runs) <= 2, f"{len(runs)} attempts at a step that cannot succeed"
    await assert_clean(c, azure, doc)


@fails_today(5)
async def test_f11b_a_step_that_kills_its_worker(c, azure, scenario) -> None:
    scenario.row("F11b", fault="`index` kills the process that runs it, every time",
                 expected="stopped with a reason", epic="E2")
    azure.down("vectors", Reply(kill_caller=True))
    doc = await upload(c)
    await has_happened("it was killed", lambda: azure.faulted["vectors"] > 0)

    try:
        await stop(c, doc, "index", within=60)
    finally:
        runs = [s for s in await c.stores.steps(doc) if s["stage_name"] == "index"]
        scenario.measure(attempts=len(runs))
        scenario.note(f"{azure.faulted['vectors']} processes killed by the time it was given up")
    await settle(c, doc)
    assert all(s["status"] != "running" for s in await c.stores.steps(doc))


# --- a stored result is lost --------------------------------------------------


async def _lose_results(c, doc: str, *steps: str) -> None:
    """Delete the stored results of these steps from MinIO, and check they are gone."""
    with setting_up():
        for step in steps:
            key = [s for s in await c.stores.steps(doc) if s["stage_name"] == step
                   and s["status"] == "done"][-1]["artifact_key"]
            await c.stores.delete_object(str(key))
            assert await c.stores.objects(str(key)) == set()


async def _process_again(c, doc: str, step: str) -> None:
    """Ask for `step` once more and wait until it has begun: until then, everything
    still looks finished."""
    asked_at = await c.stores.now()
    await c.request("POST", f"/docs/{doc}/reprocess?from={step}")
    await reach(c, lambda s: any(run["doc_id"] == doc and run["stage_name"] == step
                                 and run["created_at"] > asked_at for run in s.steps))


@fails_today(7)
async def test_f14_a_lost_result_of_a_local_step(c, azure, scenario) -> None:
    scenario.row("F14-free", fault="the stored result of `chunks` is deleted, then `embedding` "
                                   "needs it",
                 expected="rebuilt at no cost", epic="E2")
    doc = await upload(c)
    with setting_up():
        await finish(c, doc, within=180)
    await _lose_results(c, doc, "chunks", "embedding")
    paid = len(azure.chat_calls), azure.ocr_submits
    await _process_again(c, doc, "embedding")

    with scenario.recovering():
        await finish(c, doc, within=90)
    assert (len(azure.chat_calls), azure.ocr_submits) == paid
    await assert_clean(c, azure, doc)


@fails_today(9)
async def test_f14_a_lost_result_of_a_paid_step(c, azure, scenario) -> None:
    scenario.row("F14-paid", fault="the stored result of `semantic` is deleted, then `chunks` "
                                   "needs it",
                 expected="rebuilt from the saved answers at no cost", epic="E2")
    doc = await upload(c)
    with setting_up():
        await finish(c, doc, within=180)
    await _lose_results(c, doc, "semantic", "chunks")
    paid = len(azure.chat_calls), azure.ocr_submits
    await _process_again(c, doc, "chunks")

    with scenario.recovering():
        await finish(c, doc, within=90)
    assert (len(azure.chat_calls), azure.ocr_submits) == paid
    await assert_clean(c, azure, doc)


# --- something changes while a step runs --------------------------------------


@fails_today(12)
async def test_f20_a_report_deleted_during_processing(c, azure, scenario) -> None:
    scenario.row("F20", fault="Report deleted while `semantic` waits for Azure",
                 expected="run cancelled and its cost kept; no rows, files or search entries "
                          "of the Report remain", epic="E2")
    azure.hold("chat", only=asks_for_a_label)
    pdf, year = new_report()
    with setting_up():
        doc = await c.upload(pdf, year=year)
    await reach(c, lambda s: s.latest(doc, "semantic") == "running")
    await has_happened("semantic is in a call", lambda: bool(azure.chat_calls))
    with setting_up():
        prove("its OCR charge is recorded",
              await c.stores.count("ocr_usage_event", doc_id=doc) == 1)
    await c.request("DELETE", f"/api/v1/companies/{c.company_id}/reports/{doc}")
    azure.release("chat")
    await settle(c, doc)

    source = f"documents/{hashlib.sha256(pdf).hexdigest()}.pdf"
    left = {
        "row": await c.stores.count("document", id=doc),
        "steps": await c.stores.count("stage_run", doc_id=doc),
        "stored results": len(results := await c.stores.objects(f"artifacts/{doc}/")),
        "source PDF": len(await c.stores.objects(source)),
        "search entries": len(azure.vectors_of(doc)),
    }
    charges = await c.stores.count("ocr_usage_event", doc_id=doc)
    scenario.note(f"results left in MinIO, of: {sorted(k.split('/')[2] for k in results)}")
    scenario.note(f"{charges} of its usage records are left; no Processing run keeps its cost")
    assert not any(left.values()), f"left behind: { {k: n for k, n in left.items() if n} }"


async def test_f21_the_company_corrected_while_facts_are_stored(c, azure, scenario) -> None:
    scenario.row("F21", fault="Company corrected while the Report's facts are being stored",
                 expected="facts end under the corrected Company", epic="E2")
    with setting_up():
        other = await c.create_company("Kestrel Harness Castings Limited",
                                       "L27100MH1999PLC654321")
    azure.hold("chat")
    doc = await upload(c)
    await reach(c, lambda s: steps_of(s, doc).get("fog_mapping") == "running")
    # Storing facts locks the Company's row. Holding that lock stops it there, after it
    # has read which Company the Report belongs to.
    lock = await c.stores.connect()
    try:
        held = lock.transaction()
        await held.start()
        await lock.execute("SELECT id FROM company WHERE id = $1 FOR UPDATE", c.company_id)
        azure.release("chat")
        with setting_up():
            await hold_still(lambda: c.stores.rows(
                "SELECT pid FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                "AND query LIKE '%company%'"), bool, seconds=0, timeout_s=90)
        await c.request("PUT", f"/api/v1/reports/{doc}/company", {"company_id": other})
    finally:
        await lock.close()  # which ends the transaction

    await finish(c, doc, within=120)
    await settle(c, doc)
    facts = {str(r["company_id"]): r["n"] for r in await c.stores.rows(
        "SELECT f.company_id, count(*) AS n FROM financial_fact f "
        "JOIN financial_observation o ON o.id = f.selected_observation_id "
        "WHERE o.doc_id = $1 GROUP BY 1", doc)}
    assert set(facts) == {other}, (f"facts under the corrected Company: {facts.get(other, 0)}, "
                                   f"under the earlier one: {facts.get(c.company_id, 0)}")
    await assert_clean(c, azure, doc)


# --- two of everything --------------------------------------------------------


@fails_today(5)
async def test_f17_one_of_two_apis_relays_and_workers_killed(clusters, azure, scenario) -> None:
    scenario.row("F17", fault="two APIs, relays and workers; one of each killed",
                 expected="no loss, no duplicates", epic="E2")
    c = await clusters.get(workers=2, pairs=2)
    azure.delay("ocr", 30)
    with setting_up():
        docs = await c.upload_together([new_report() for _ in range(4)])
        await c.until(lambda s: s.queue is not None and s.queue.held == 4, timeout_s=60)
    await has_happened("all four are at Azure", lambda: azure.ocr_submits == 4)
    # Each worker runs two steps, so the one killed had two of these.
    for role in ("worker", "relay", "api"):
        await c.kill(role)
    azure.delay("ocr", 1)
    docs.append(await upload(c))

    with scenario.recovering():
        await finish(c, *docs, within=240)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure, reports=len(docs)))
    for doc in docs:
        await assert_clean(c, azure, doc)


@fails_today(5)
async def test_f15_a_worker_that_wakes_after_losing_its_lease(clusters, azure, scenario) -> None:
    scenario.row("F15", fault="a worker frozen in `semantic` for longer than a lease (120 s), "
                              "then resumed",
                 expected="another worker took over; the late one writes nothing", epic="E2")
    c = await clusters.get(workers=2, pairs=2)
    await c.kill("worker", 1)
    doc = await semantic_alone(c, azure)
    await c.start("worker")
    with setting_up():
        [frozen] = [s["id"] for s in await c.stores.steps(doc) if s["status"] == "running"]
    await c.pause("worker", 0)
    azure.release("chat")

    try:
        taken_over = True
        await c.until(lambda s: s.latest(doc, "semantic") == "done", timeout_s=200)
    except TimeoutError:
        taken_over = False
    finally:
        await c.resume("worker", 0)
    await finish(c, doc, within=120)
    late = next(s for s in await c.stores.steps(doc) if s["id"] == frozen)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure))
    scenario.note(f"another worker finished the step while the first was frozen: {taken_over}; "
                  f"the frozen worker's own run ended as {late['status']}")
    assert taken_over, "no other worker took the step over in 200 s"
    assert late["status"] != "done", "the worker finished its step after it had lost it"
    await assert_clean(c, azure, doc)
