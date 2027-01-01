"""What becomes of a Report when a worker, a message or a step is lost (E2 spec §10).

Real workers, API and relay against a fake Azure; see tests/harness/processing. The
outcomes are those the spec asks for. A scenario the pipeline fails would carry
`fails_today(task)`, naming the E2 task that is to make it pass: none does.
Outages of a service are in test_processing_outages.py, load in test_processing_load.py.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection
from contextlib import AsyncExitStack
from datetime import datetime
from typing import Any

import httpx
import pytest

from tests.harness.processing.bounds import (
    KEEPS_KILLING,
    LOST_ATTEMPTS,
    LOST_MESSAGE,
    LOST_STEP,
    NEXT_ATTEMPT,
    REPORT,
    RETRIED,
    TAKEN_OVER,
)
from tests.harness.processing.cluster import Refused
from tests.harness.processing.environment import STEP_LEASE_SECONDS
from tests.harness.processing.fake_azure import Reply, asks_for_a_label
from tests.harness.processing.outcomes import (
    FROM_MAPPING,
    SECTIONS,
    STEPS,
    assert_clean,
    attempts,
    finish,
    is_processed,
    repeated_paid_calls,
    settle,
    steps_of,
    stop,
)
from tests.harness.processing.situations import (
    has_happened,
    new_report,
    prove,
    reach,
    recover,
    semantic_alone,
    setting_up,
    upload,
)
from tests.harness.processing.waiting import hold_still

pytestmark = [pytest.mark.integration, pytest.mark.harness(epic="E2")]


# --- a worker is lost ---------------------------------------------------------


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

    await recover(c, azure, scenario, doc, step="index", since=killed_at, within=LOST_STEP)
    await assert_clean(c, azure, doc)


async def test_f2_a_worker_killed_during_semantic(c, azure, scenario) -> None:
    scenario.row("F2", fault="worker killed during `semantic`, in its 5th call",
                 expected="recovered; at most 1 call repeated", epic="E2")
    azure.delay("chat", 3, only=asks_for_a_label)
    doc = await upload(c)
    await has_happened("semantic is in its 5th call", lambda: len(azure.labels.answered) >= 5)
    await reach(c, lambda s: s.latest(doc, "semantic") == "running")
    killed_at = await c.stores.now()
    await c.kill("worker")
    azure.delay("chat", 0)
    await c.start("worker")

    await recover(c, azure, scenario, doc, step="semantic", since=killed_at, within=LOST_STEP)
    repeated = repeated_paid_calls(azure)
    assert repeated <= 1, f"{repeated} model calls were paid for twice"
    await assert_clean(c, azure, doc)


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

    await recover(c, azure, scenario, doc, step="ocr", since=killed_at, within=LOST_STEP)
    assert azure.ocr_submits == 1, f"OCR was paid for {azure.ocr_submits} times"
    await assert_clean(c, azure, doc)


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

    await recover(c, azure, scenario, doc, step="ocr", since=killed_at, within=LOST_STEP)
    charges = await c.stores.count("ocr_usage_event", doc_id=doc)
    scenario.measure(charges_counted=charges)
    assert azure.ocr_submits == 2, f"OCR was sent {azure.ocr_submits} times"
    assert charges == 2, f"{charges} of the 2 OCR charges is counted"
    await assert_clean(c, azure, doc)


async def test_f18_a_worker_killed_during_a_batch(c, azure, scenario) -> None:
    scenario.row("F18", fault="Batch of 10, its worker killed partway",
                 expected="all 10 have an outcome", epic="E2")
    with setting_up():
        batch, docs = await c.start_batch([new_report() for _ in range(10)])

    def partway(snapshot) -> bool:
        started = [doc for doc in docs if steps_of(snapshot, doc).get("ocr") == "done"]
        finished = [doc for doc in docs if doc not in snapshot.open_runs]
        return len(finished) >= 2 and len(started) < 10 and any(
            s["status"] == "running" for s in snapshot.steps)

    await reach(c, partway, 4 * REPORT)
    await c.kill("worker")
    await c.start("worker")
    with scenario.recovering():
        await finish(c, azure, *docs, within=LOST_STEP + 10 * REPORT)
    for doc in docs:
        await assert_clean(c, azure, doc)
    seen = (await c.request("GET", f"/api/v1/batches/{batch}")).json()
    assert seen["status"] == "finished" and seen["outcomes"]["complete"] == 10, seen
    assert seen["finished_at"] and all(r["minutes"] is not None for r in seen["reports"])


ONE_CALL_INR = 0.034  # at most: the fake answers with 100 + 10 tokens


async def test_f19_a_batch_at_its_limit_paused_and_resumed(c, azure, scenario) -> None:
    scenario.row("F19", fault="a Batch of 3 reaches its spending limit; raised and resumed, "
                              "then paused by a person and resumed",
                 expected="stops within one call; continues from there", epic="E2")
    azure.delay("chat", 1, only=asks_for_a_label)
    # Enough to read one PDF of 6 pages, and for a few of the questions about it.
    limit = 6.1
    with setting_up():
        batch, docs = await c.start_batch([new_report() for _ in range(3)], limit_inr=limit)
    one = f"/api/v1/batches/{batch}"

    async def steps() -> list[tuple[str, str, str, str | None]]:
        return [(doc, s["stage_name"], s["status"], s["error_kind"])
                for doc in docs for s in await c.stores.steps(doc)]

    def waits_for_the_limit(seen: list[tuple[str, str, str, str | None]]) -> bool:
        """Every step that is free has been made, and each that is not was tried."""
        return all(status == "done" or (status, kind) == ("queued", "spending_limit")
                   for _, _, status, kind in seen)

    await c.until(lambda s: any(x["error_kind"] == "spending_limit" for x in s.steps), 2 * REPORT)
    held = await hold_still(steps, waits_for_the_limit, seconds=15, timeout_s=REPORT)
    waiting = [name for _, name, status, _ in held if status == "queued"]
    assert waiting.count("ocr") == 2 and "semantic" in waiting, waiting
    assert set(waiting) <= {"ocr", "semantic", "fog_mapping"}, "what is free was not made"
    seen = (await c.request("GET", one)).json()
    assert (seen["status"], seen["pause_reason"]) == ("paused", "spending_limit"), seen
    assert limit <= seen["spent_inr"] < limit + ONE_CALL_INR
    assert azure.ocr_submits == 1, "a PDF was sent without the money for it"
    with pytest.raises(Refused) as refused:
        await c.request("POST", f"{one}/resume")
    assert refused.value.status == 409
    scenario.measure(overspent_inr=round(seen["spent_inr"] - limit, 4))

    await c.request("PATCH", one, {"spending_limit_inr": 10000})
    answered = len(azure.labels.answered)
    await c.request("POST", f"{one}/resume")
    await has_happened("`semantic` asks again", lambda: len(azure.labels.answered) > answered)
    await c.request("POST", f"{one}/pause")
    answered = len(azure.chat_calls)

    def nothing_runs(seen: list[tuple[str, str, str, str | None]]) -> bool:
        return all(status != "running" for _, _, status, _ in seen)

    await hold_still(steps, nothing_runs, seconds=10, timeout_s=REPORT)
    assert len(azure.chat_calls) <= answered + 1, "it went on after the pause"
    assert (await c.request("GET", one)).json()["pause_reason"] == "person"

    await c.request("POST", f"{one}/resume")
    with scenario.recovering():
        await finish(c, azure, *docs, within=3 * REPORT)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure, reports=len(docs)))
    assert repeated_paid_calls(azure, reports=len(docs)) == 0 and azure.ocr_submits == 3
    assert len(azure.labels.answered) == 3 * SECTIONS
    for doc in docs:
        await assert_clean(c, azure, doc)
    seen = (await c.request("GET", one)).json()
    assert seen["status"] == "finished" and seen["outcomes"]["complete"] == 3, seen


# --- a message is lost, or comes more than once -------------------------------


async def _upload_during_the_fault(c) -> str:
    """Unlike with `upload`, a refusal is the product's failure."""
    pdf, year = new_report()
    try:
        return await c.upload(pdf, year=year)
    except (Refused, httpx.TransportError) as exc:
        raise AssertionError(f"the upload was not taken: {exc}") from exc


async def test_f5a_rabbitmq_restarted(c, azure, scenario) -> None:
    scenario.row("F5a", fault="RabbitMQ restarted while a step runs; a Report uploaded while "
                              "it is down",
                 expected="recovered; the upload is taken and processed later", epic="E2")
    azure.delay("chat", 2, only=asks_for_a_label)
    doc = await upload(c)
    await has_happened("semantic is in its 2nd call", lambda: len(azure.labels.answered) >= 2)
    with setting_up():
        held = (await c.stores.queue()).held
    prove("a worker holds a message", held > 0)
    try:
        await c.stop_service("rabbitmq")
        prove("RabbitMQ is down", await c.stores.queue_if_known() is None)
        late = await _upload_during_the_fault(c)
        [first] = await c.stores.steps(late)
    finally:
        await c.start_service("rabbitmq")
    scenario.note(f"{held} message(s) were held by the worker when RabbitMQ stopped")
    assert (first["stage_name"], first["status"], first["dispatched_at"]) == (
        "ocr", "queued", None), f"the upload did not leave its first step to be sent: {first}"

    # In two parts, each shorter than the time after which a message is sent again
    # (`RESEND`): RabbitMQ keeps its messages, so none may need that.
    with scenario.recovering():
        await c.until(lambda s: is_processed(s, [doc]), timeout_s=REPORT)
        await finish(c, azure, doc, late, within=REPORT)
    for report in (doc, late):
        await assert_clean(c, azure, report)


async def test_f5b_the_queue_emptied(c, azure, scenario) -> None:
    scenario.row("F5b", fault="RabbitMQ loses the messages it holds", expected="recovered",
                 epic="E2")
    await c.kill("worker")
    doc = await upload(c)
    await reach(c, lambda s: s.queue is not None and s.queue.waiting == 1)
    await c.purge_queue()
    prove("the queue is empty", (await c.stores.queue()).empty)
    await c.start("worker")

    with scenario.recovering():
        await finish(c, azure, doc, within=LOST_MESSAGE)
    await assert_clean(c, azure, doc)


async def test_f10_the_same_message_delivered_five_times(c, azure, scenario) -> None:
    scenario.row("F10", fault="the same message delivered 5 times",
                 expected="one execution, no duplicates", epic="E2")
    azure.delay("ocr", 3)  # some copies come while the first is at work, some after it
    await c.kill("worker")
    doc = await upload(c)
    await reach(c, lambda s: s.queue is not None and s.queue.waiting == 1)
    with setting_up():
        await c.stores.repeat_message(4)
    prove("five copies wait", (await c.stores.queue()).waiting == 5)
    await c.start("worker")

    await finish(c, azure, doc, within=REPORT)
    repeated = repeated_paid_calls(azure)
    runs = [s for s in await c.stores.steps(doc) if s["stage_name"] == "ocr"]
    scenario.note(f"{len(runs)} `ocr` record(s), {azure.ocr_submits} OCR sent to Azure")
    assert azure.ocr_submits == 1, f"OCR was done {azure.ocr_submits} times"
    assert repeated == 0, f"{repeated} paid calls were repeated"
    await assert_clean(c, azure, doc)


async def test_f12_the_last_of_several_inputs_lost(c, azure, scenario) -> None:
    scenario.row("F12", fault="`semantic`, the last input `chunks` and `knowledge` wait for, "
                              "is lost with its worker and its message",
                 expected="recovered", epic="E2")
    doc = await semantic_alone(c, azure)
    killed_at = await c.stores.now()
    await c.kill("worker")
    await c.take_back_messages()
    await reach(c, lambda s: s.queue is not None and s.queue.waiting > 0 and s.queue.held == 0)
    await c.purge_queue()
    prove("the queue is empty", (await c.stores.queue()).empty)
    prove("the lost message was not already that of the next attempt", len(
        [s for s in await c.stores.steps(doc) if s["stage_name"] == "semantic"]) == 1)
    azure.release("chat")
    await c.start("worker")

    await recover(c, azure, scenario, doc, step="semantic", since=killed_at, within=LOST_STEP)
    await assert_clean(c, azure, doc)


# --- a step that cannot succeed -----------------------------------------------


async def test_f11a_a_step_that_always_raises(c, azure, scenario) -> None:
    scenario.row("F11a", fault="`index` always raises: the vector store refuses the entries (422)",
                 expected="stopped with a reason", epic="E2")
    azure.down("vectors", Reply(status=422))
    doc = await upload(c)
    await has_happened("the entries were refused", lambda: azure.faulted["vectors"] > 0)

    stopped = await stop(c, doc, "index", within=RETRIED, outcome="with_gaps")
    assert stopped["error_kind"] == "code_error"
    tried = attempts([s for s in await c.stores.steps(doc) if s["stage_name"] == "index"])
    scenario.measure(attempts=tried)
    scenario.note(f"the reason recorded: {str(stopped['error'])[:160]}")
    # Spec §5.1: two attempts for a failure nobody foresaw.
    assert tried <= 2, f"{tried} attempts at a step that cannot succeed"
    await assert_clean(c, azure, doc, indexed=False)


async def test_f11b_a_step_that_kills_its_worker(c, azure, scenario) -> None:
    scenario.row("F11b", fault="`index` kills the process that runs it, every time",
                 expected="stopped with a reason", epic="E2")
    azure.down("vectors", Reply(kill_caller=True))
    doc = await upload(c)
    await has_happened("it was killed", lambda: azure.faulted["vectors"] > 0)

    try:
        stopped = await stop(c, doc, "index", within=KEEPS_KILLING, at_most=LOST_ATTEMPTS,
                             outcome="with_gaps")
    finally:
        scenario.note(f"{azure.faulted['vectors']} processes killed when the scenario ended")
    assert stopped["error_kind"] == "worker_lost"
    await settle(c, doc)
    assert all(s["status"] not in ("queued", "running") for s in await c.stores.steps(doc))
    assert not await c.stores.open_runs(doc), "its Processing run is still open"


# --- a stored result is lost --------------------------------------------------


async def _lose_results(c, doc: str, *steps: str) -> None:
    """Delete the stored results of these steps from MinIO, and check they are gone."""
    with setting_up():
        for step in steps:
            key = [s for s in await c.stores.steps(doc) if s["stage_name"] == step
                   and s["status"] == "done"][-1]["artifact_key"]
            await c.stores.delete_object(str(key))
            assert await c.stores.objects(str(key)) == set()


def _paid_calls(azure) -> tuple[int, int]:
    return len(azure.chat_calls), azure.ocr_submits


async def _process_again(c, doc: str, step: str) -> None:
    """Ask for `step` once more and wait until it has begun: until then, everything
    still looks finished."""
    await c.become_admin()
    asked_at = await c.stores.now()
    await c.request("POST", f"/docs/{doc}/reprocess?from={step}")
    await reach(c, lambda s: any(run["doc_id"] == doc and run["stage_name"] == step
                                 and run["created_at"] > asked_at for run in s.steps))


async def test_f14_a_lost_result_of_a_local_step(c, azure, scenario) -> None:
    scenario.row("F14-free", fault="the stored result of `chunks` is deleted, then `embedding` "
                                   "needs it",
                 expected="rebuilt at no cost", epic="E2")
    doc = await upload(c)
    with setting_up():
        await finish(c, azure, doc, within=REPORT)
    await _lose_results(c, doc, "chunks", "embedding")
    paid = _paid_calls(azure)
    await _process_again(c, doc, "embedding")

    with scenario.recovering():
        await finish(c, azure, doc, within=RETRIED)
    assert _paid_calls(azure) == paid, "the rebuilt result was paid for again"
    await assert_clean(c, azure, doc)


async def test_f14_a_lost_result_of_a_paid_step(c, azure, scenario) -> None:
    scenario.row("F14-paid", fault="the stored result of `semantic` is deleted, then `chunks` "
                                   "needs it",
                 expected="rebuilt from the saved answers at no cost", epic="E2")
    doc = await upload(c)
    with setting_up():
        await finish(c, azure, doc, within=REPORT)
    await _lose_results(c, doc, "semantic", "chunks")
    paid = _paid_calls(azure)
    await _process_again(c, doc, "chunks")

    with scenario.recovering():
        await finish(c, azure, doc, within=RETRIED)
    assert _paid_calls(azure) == paid, "the rebuilt result was paid for again"
    await assert_clean(c, azure, doc)


async def test_f14_a_lost_result_that_must_be_paid_for_again(c, azure, scenario) -> None:
    scenario.row("F14-ocr", fault="the stored result of `ocr` is deleted, then `normalize` "
                                  "needs it",
                 expected="stopped with a reason; nothing paid, and the cost of a repeat is shown",
                 epic="E2")
    doc = await upload(c)
    with setting_up():
        await finish(c, azure, doc, within=REPORT)
    await _lose_results(c, doc, "ocr", "normalize")
    paid = _paid_calls(azure)
    await _process_again(c, doc, "normalize")

    stopped = await stop(c, doc, "normalize", within=RETRIED, outcome="with_gaps")
    assert stopped["error_kind"] == "missing_input"
    scenario.note(f"the reason recorded: {str(stopped['error'])[:160]}")
    assert _paid_calls(azure) == paid, "the OCR was paid for again without asking"
    await assert_clean(c, azure, doc)
    try:
        shown = (await c.request("GET", f"/api/v1/reports/{doc}/processing")).json()
    except Refused as exc:
        raise AssertionError(f"nothing shows what repeating the OCR costs: {exc}") from exc
    assert shown["retry_cost_inr"], f"the cost of repeating the OCR is not shown: {shown}"


# --- something changes while a step runs --------------------------------------


async def test_f20_a_report_deleted_during_processing(c, azure, scenario) -> None:
    scenario.row("F20", fault="Report deleted while `semantic` waits for Azure",
                 expected="run cancelled and its cost kept; no rows, files or search entries "
                          "of the Report remain", epic="E2")
    azure.hold("chat", only=asks_for_a_label)
    pdf, year = new_report()
    with setting_up():
        doc = await c.upload(pdf, year=year)
    await reach(c, lambda s: s.latest(doc, "semantic") == "running")
    await has_happened("semantic is in a call", lambda: bool(azure.labels.answered))
    with setting_up():
        charges = await c.stores.rows("SELECT id FROM ocr_usage_event WHERE doc_id = $1", doc)
        prove("its OCR charge is recorded", len(charges) == 1)
        [run] = await c.stores.rows("SELECT id FROM processing_run WHERE doc_id = $1", doc)
    await c.request("DELETE", f"/api/v1/companies/{c.company_id}/reports/{doc}")
    azure.release("chat")
    await settle(c, doc)

    source = f"documents/{hashlib.sha256(pdf).hexdigest()}.pdf"
    left = {
        "row": await c.stores.count("document", id=doc),
        "steps": await c.stores.count("stage_run", doc_id=doc),
        "paid answers": await c.stores.count("paid_answer", doc_id=doc),
        "OCR operations": await c.stores.count("ocr_operation", doc_id=doc),
        "stored results": len(results := await c.stores.objects(f"artifacts/{doc}/")),
        "source PDF": len(await c.stores.objects(source)),
        "search entries": len(azure.vectors_of(doc)),
    }
    scenario.note(f"results left in MinIO, of: {sorted(k.split('/')[2] for k in results)}")
    # By their ids: what is kept no longer names the Report.
    [kept] = await c.stores.rows(
        "SELECT outcome, filename, cost_inr FROM processing_run WHERE id = $1", run["id"])
    scenario.note(f"its Processing run: {dict(kept)}")
    assert await c.stores.count("ocr_usage_event", id=charges[0]["id"]) == 1, (
        "the charge for OCR was deleted with the Report")
    assert (kept["outcome"], kept["filename"]) == ("cancelled", "report.pdf")
    assert kept["cost_inr"] > 0, "its Processing run does not keep its cost"
    assert not any(left.values()), f"left behind: { {k: n for k, n in left.items() if n} }"


async def _mapping_held(c, azure) -> str:
    """Upload a Report and wait until `fog_mapping`, after which its facts are stored,
    is held in a call."""
    azure.hold("chat", only=lambda body: not asks_for_a_label(body))
    doc = await upload(c)
    await has_happened("fog_mapping is in a call", lambda: bool(azure.mappings.answered))
    await reach(c, lambda s: all(steps_of(s, doc).get(step) == "done" for step in STEPS
                                 if step not in FROM_MAPPING))
    return doc


async def _waiting_for_a_lock(c, table: str) -> dict[int, int]:
    """Wait until queries about `table` wait for a lock. Returns their connections: the
    id at Postgres, and the port at the client."""
    with setting_up():
        waiting = await hold_still(lambda: c.stores.rows(
            "SELECT pid, client_port FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
            "AND query LIKE '%' || $1 || '%'", table), bool, seconds=0, timeout_s=90)
    return {int(w["pid"]): int(w["client_port"]) for w in waiting}


async def _are_connected(c, connections: Collection[int]) -> bool:
    return bool(await c.stores.rows(
        "SELECT 1 FROM pg_stat_activity WHERE pid = ANY($1)", list(connections)))


async def _have_ended(c, connections: Collection[int]) -> None:
    """Wait until the tasks that used these connections are over."""
    async def look() -> bool:
        return not await _are_connected(c, connections)

    with setting_up():
        await hold_still(look, bool, seconds=0, timeout_s=REPORT)


async def _facts_by_company(c, doc: str) -> dict[str, object]:
    return {str(r["company_id"]): r["n"] for r in await c.stores.rows(
        "SELECT f.company_id, count(*) AS n FROM financial_fact f "
        "JOIN financial_observation o ON o.id = f.selected_observation_id "
        "WHERE o.doc_id = $1 GROUP BY 1", doc)}


async def _assert_facts_under(c, doc: str, company: str) -> None:
    facts = await _facts_by_company(c, doc)
    right = facts.pop(company, 0)
    assert right and not facts, (f"{right} facts under the corrected Company, "
                                 f"{sum(facts.values())} under the earlier one")


async def test_f21_the_company_corrected_while_facts_are_stored(c, azure, scenario) -> None:
    scenario.row("F21a", fault="Company corrected while the step waits to store the facts",
                 expected="facts end under the corrected Company", epic="E2")
    with setting_up():
        other = await c.create_company("Kestrel Harness Castings Limited",
                                       "L27100MH1999PLC654321")
    doc = await _mapping_held(c, azure)
    # Storing facts locks the Company's row. Holding that lock stops it there, after it
    # has read which Company the Report belongs to.
    lock = await c.stores.connect()
    try:
        await lock.execute("BEGIN")
        await lock.execute("SELECT id FROM company WHERE id = $1 FOR UPDATE", c.company_id)
        azure.release("chat")
        await _waiting_for_a_lock(c, "company")
        await c.request("PUT", f"/api/v1/reports/{doc}/company", {"company_id": other})
    finally:
        await lock.close()  # which ends the transaction

    await finish(c, azure, doc, within=REPORT)
    await settle(c, doc)
    await _assert_facts_under(c, doc, other)
    await assert_clean(c, azure, doc)


async def test_f21_the_company_corrected_after_it_was_read(c, azure, scenario) -> None:
    scenario.row("F21b", fault="Company corrected, and the correction's facts stored by another "
                               "process, after the step had read the earlier Company",
                 expected="facts end under the corrected Company", epic="E2")
    with setting_up():
        other = await c.create_company("Osprey Harness Fasteners Limited", "L28990MH1999PLC654322")
    doc = await _mapping_held(c, azure)
    # What it reads right after the Report. That lock stops it there; freezing its process
    # keeps it there when the lock is gone. Only that process: its neighbour may be inside
    # a transaction that every other step waits for.
    lock = await c.stores.connect()
    async with AsyncExitStack() as frozen:
        try:
            await lock.execute("BEGIN")
            await lock.execute("LOCK TABLE financial_projection IN ACCESS EXCLUSIVE MODE")
            azure.release("chat")
            late = await _waiting_for_a_lock(c, "financial_projection")
            await frozen.enter_async_context(c.frozen_process(late.values()))
        finally:
            await lock.close()
        await c.request("PUT", f"/api/v1/reports/{doc}/company", {"company_id": other})
        with setting_up():
            await hold_still(lambda: c.stores.rows(
                "SELECT 1 FROM financial_projection WHERE doc_id = $1 AND company_id = $2 "
                "AND status = 'projected'", doc, other), bool, seconds=3, timeout_s=LOST_STEP)
            prove("the corrected facts are stored",
                  set(await _facts_by_company(c, doc)) == {other})
            prove("the late projection is still open", await _are_connected(c, late))
    await _have_ended(c, late)

    await finish(c, azure, doc, within=REPORT)
    await _assert_facts_under(c, doc, other)
    await assert_clean(c, azure, doc)


# --- two of everything --------------------------------------------------------


async def test_f17_one_of_two_apis_relays_and_workers_killed(clusters, azure, scenario) -> None:
    scenario.row("F17", fault="two APIs, relays and workers; one of each killed",
                 expected="no loss, no duplicates", epic="E2")
    # By default two steps run at once over all workers; here each worker is to run two.
    c = await clusters.get(workers=2, pairs=2, env={"FDI_STEP_LIMIT_TOTAL": "4"})
    azure.delay("ocr", 30)
    with setting_up():
        docs = await c.upload_together([new_report() for _ in range(4)])
        await c.until(lambda s: s.queue is not None and s.queue.held == 4, timeout_s=60)
    await has_happened("all four are at Azure", lambda: azure.ocr_submits == 4)
    # Each worker runs two steps, so the one killed had two of these.
    killed_at = await c.stores.now()
    for role in ("worker", "relay", "api"):
        await c.kill(role)
    azure.delay("ocr", 1)
    docs.append(await _upload_during_the_fault(c))

    await recover(c, azure, scenario, *docs, step="ocr", since=killed_at,
                  within=NEXT_ATTEMPT + 2 * REPORT)
    repeated, ocr_again = (repeated_paid_calls(azure, reports=len(docs)),
                           azure.ocr_submits - len(docs))
    assert ocr_again <= 2, f"{ocr_again} OCRs were repeated; the killed worker had two"
    assert repeated == ocr_again, f"{repeated - ocr_again} model calls were paid for twice"
    for doc in docs:
        await assert_clean(c, azure, doc)


async def test_f15_a_worker_that_wakes_after_losing_its_lease(clusters, azure, scenario) -> None:
    scenario.row("F15", fault="a worker frozen in `semantic` for longer than a lease "
                              f"({STEP_LEASE_SECONDS} s here), then resumed",
                 expected="another worker took over; the late one writes nothing", epic="E2")
    c = await clusters.get(workers=2, pairs=2)
    await c.kill("worker", 1)
    doc = await semantic_alone(c, azure)
    await c.start("worker")
    with setting_up():
        [frozen] = [s["id"] for s in await c.stores.steps(doc) if s["status"] == "running"]
    await c.pause("worker", 0)
    with setting_up():  # the calls it finished are saved already, under its own attempt
        paid_before = (await _written_by(c, doc, frozen))["usage"]
    azure.release("chat")

    try:
        scenario.measure(taken_over_seconds=round(await c.until(
            lambda s: s.latest(doc, "semantic") == "done", timeout_s=TAKEN_OVER), 1))
        before = await _written_by(c, doc, frozen)
        resumed_at = await c.stores.now()
    finally:
        await c.resume("worker", 0)
    # Without this the scenario could end before the late worker has tried to write.
    await _gives_up(c, since=resumed_at)
    await finish(c, azure, doc, within=REPORT)
    scenario.measure(repeated_paid_calls=repeated_paid_calls(azure))

    after = await _written_by(c, doc, frozen)
    assert before["row"]["status"] == "failed", f"the lost attempt is {before['row']['status']}"
    assert before["usage"] == paid_before, (
        "the other worker's calls are booked on the lost attempt")
    written = {what: after[what] for what in before if after[what] != before[what]}
    assert not written, f"the late worker wrote: {written}"
    await assert_clean(c, azure, doc)


async def _written_by(c, doc: str, step_id: str) -> dict[str, Any]:
    """What a worker that runs this attempt at `semantic` could write: its row, what its
    calls cost, and the stored results. Another attempt with the same inputs stores its
    result under the same name, so the time it was written counts."""
    results = await c.stores.objects(f"artifacts/{doc}/semantic/")
    return {
        "row": next(s for s in await c.stores.steps(doc) if s["id"] == step_id),
        "usage": await c.stores.count("llm_usage_event", stage_run_id=step_id),
        "results": {key: await c.stores.stored_at(key) for key in results},
    }


async def _gives_up(c, *, since: datetime) -> None:
    """Wait until the worker that lost its step has noticed and ended it."""
    async def look() -> bool:
        return bool(await c.has_logged("worker", "step.lease_lost", since=since))

    await hold_still(look, bool, seconds=0, timeout_s=REPORT)
