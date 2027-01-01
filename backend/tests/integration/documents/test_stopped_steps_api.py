"""`/api/v1/processing` over HTTP, on a real Postgres (#226, E2 spec §5.2): who may see it,
what is listed, and the Retry of many Reports. Nothing publishes or runs a step."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy
from sqlalchemy import DateTime, delete, event, func, select, update

import fdi.workers.composition  # noqa: F401 -- registers every stage
from fdi.modules.documents import DocumentRepository, StepDispatcher, close_open_steps
from fdi.modules.documents.models import (
    Document,
    ProcessingBatch,
    ProcessingRun,
    ServiceHealth,
    StageRun,
)
from fdi.modules.identity.repository import UserRepository
from tests.integration.documents.test_processing_api import (
    GAPS,
    nothing_is_sent,  # noqa: F401 -- a fixture
    queued,
    read,
    runs,
)

pytestmark = pytest.mark.integration

RAW = "TimeoutError: no answer from db.internal"
FAILED = {"status": "failed", "error": RAW, "error_kind": "timed_out", "attempt": 3}
NOW = func.clock_timestamp(type_=DateTime(timezone=True))

# As it is before `nothing_is_sent` replaces it.
FLUSH = StepDispatcher.flush

STOPPED, SERVICES = "/api/v1/processing/stopped", "/api/v1/processing/services"
RETRY = STOPPED + "/retry"


@pytest.fixture
async def admin(invitee, session_factory) -> tuple[str, str]:
    async with session_factory() as s:
        users = UserRepository(s)
        user = await users.get_by_email(invitee[0])
        assert user is not None
        await users.set_admin(user.id, admin=True)
        await s.commit()
    return invitee


@pytest.fixture
def kind() -> str:
    """Of this test alone: the database is shared, and a kind is only a text to it."""
    return f"t_{uuid.uuid4().hex[:12]}"


async def a_report(session_factory, **but) -> str:
    doc_id = str(uuid.uuid4())
    async with session_factory() as s:
        s.add(Document(id=doc_id, checksum=uuid.uuid4().hex, filename=f"{doc_id}.pdf",
                       doc_key=doc_id, version=1, link_status="linked"))
        await s.commit()
    await read(session_factory, doc_id, but=but)
    return doc_id


async def audited(session_factory, doc_ids: list[str]) -> list[tuple[str, dict]]:
    async with session_factory() as s:
        rows = await s.execute(sqlalchemy.text(
            "SELECT subject_id, details FROM audit_event WHERE subject_id = ANY(:ids) "
            "AND action = 'report.processing_retried'"), {"ids": doc_ids})
        return [(row.subject_id, row.details) for row in rows]


async def of_kind(client, kind: str, **params) -> list[dict]:
    r = await client.get(STOPPED, params={"kind": kind, **params})
    assert r.status_code == 200, r.text
    return r.json()["steps"]


async def test_only_an_admin_gets_in(make_client, invitee, session_factory, kind) -> None:
    report = await a_report(session_factory, quality=FAILED | {"error_kind": kind})
    async with make_client(invitee) as client:
        answers = [
            await client.get(STOPPED), await client.get(SERVICES),
            await client.get(STOPPED + "/retry-cost", params={"kind": kind}),
            await client.post(RETRY, json={"kind": kind})]
    assert [r.status_code for r in answers] == [403] * 4
    assert not any(RAW in r.text for r in answers)
    assert await queued(session_factory, report) == []
    async with make_client(None) as client:
        assert (await client.get(STOPPED)).status_code == 401


async def test_a_stopped_step_is_listed_with_its_technical_error(
    make_client, admin, session_factory, kind
) -> None:
    failed = FAILED | {"error_kind": kind}
    report = await a_report(session_factory, quality=failed)
    async with make_client(admin) as client:
        (step,) = await of_kind(client, kind)
        everything = (await client.get(STOPPED)).json()
    assert step["doc_id"] == report and step["filename"] == f"{report}.pdf"
    assert step["error"] == RAW and RAW not in step["problem"]
    assert (step["step"], step["attempts"]) == ("quality", 3)
    assert {"kind": kind, "label": kind, "steps": 1, "reports": 1} in everything["kinds"]


async def test_only_the_latest_attempt_of_what_has_not_succeeded_since_is_listed(
    make_client, admin, session_factory, kind
) -> None:
    failed = FAILED | {"error_kind": kind}
    report = await a_report(session_factory, quality=failed, chunks=failed)
    again, mended = str(uuid.uuid4()), str(uuid.uuid4())
    async with session_factory() as s:
        later = datetime.now(UTC)
        s.add(StageRun(id=again, doc_id=report, stage_name="quality", created_at=later,
                       updated_at=later, **failed))
        s.add(StageRun(id=mended, doc_id=report, stage_name="chunks", created_at=later,
                       status="done", artifact_key="k", output_hash="h"))
        # From before there were kinds, which is a NULL.
        s.add(StageRun(id=str(uuid.uuid4()), doc_id=report, stage_name="graph",
                       created_at=later, status="failed", error="old " + kind))
        await s.commit()
    async with make_client(admin) as client:
        assert [step["id"] for step in await of_kind(client, kind)] == [again]
        old = [s["error"] for s in await of_kind(client, "unrecorded", limit=100)]
    assert "old " + kind in old


async def test_the_pages_hold_every_step_once(make_client, admin, session_factory, kind) -> None:
    reports = {await a_report(session_factory, quality=FAILED | {"error_kind": kind})
               for _ in range(5)}
    async with session_factory() as s:  # all at one moment
        await s.execute(update(StageRun).where(StageRun.error_kind == kind)
                        .values(updated_at=datetime.now(UTC) - timedelta(minutes=1)))
        await s.commit()
    seen: list[str] = []
    async with make_client(admin) as client:
        cursor = None
        while True:
            params = {"kind": kind, "limit": 2} | ({"cursor": cursor} if cursor else {})
            page = (await client.get(STOPPED, params=params)).json()
            seen += [step["doc_id"] for step in page["steps"]]
            if (cursor := page["next_cursor"]) is None:
                break
        assert (await client.get(STOPPED, params={"cursor": "x"})).status_code == 422
    assert len(seen) == 5 and set(seen) == reports


async def test_a_kind_is_retried_with_one_run_and_one_record_for_each_report(
    make_client, admin, session_factory, kind
) -> None:
    failed = FAILED | {"error_kind": kind}
    both = await a_report(session_factory, quality=failed, graph_load=failed)
    one = await a_report(session_factory, quality=failed)
    other = await a_report(session_factory, quality=FAILED)
    async with make_client(admin) as client:
        cost = (await client.get(STOPPED + "/retry-cost", params={"kind": kind})).json()
        assert len(cost.pop("step_ids")) == 2
        assert cost == {"reports": 2, "cost_inr": 0.0, "unknown_cost": 0, "not_now": 0,
                        "beyond_limit": 0, "from_batch": 0}
        r = await client.post(RETRY, json={"kind": kind})
        assert r.status_code == 200, r.text
        assert {x["doc_id"]: x["outcome"] for x in r.json()["reports"]} == {
            both: "started", one: "started"}
        assert r.headers["RateLimit-Remaining"] == str(int(r.headers["RateLimit-Limit"]) - 1), (
            "one press is one of the day's Retries")
        assert await of_kind(client, kind) == [], "they are being made again"
    assert await queued(session_factory, both) == ["graph_load", "quality"]
    for report in (both, one):
        assert len(await runs(session_factory, report)) == 2
    assert await queued(session_factory, other) == []
    records = await audited(session_factory, [both, one, other])
    assert sorted(doc_id for doc_id, _ in records) == sorted([both, one])
    assert all(details["retried_together"] == 2 for _, details in records)


async def test_steps_are_retried_and_each_report_says_what_came_of_it(
    make_client, admin, session_factory, kind
) -> None:
    failed = FAILED | {"error_kind": kind}
    first = await a_report(session_factory, quality=failed)
    paid = await a_report(session_factory, semantic=failed)
    async with make_client(admin) as client:
        ids = {s["doc_id"]: s["id"] for s in await of_kind(client, kind)}
        gone = str(uuid.uuid4())
        chosen = [ids[first], ids[paid], gone]
        r = await client.post(RETRY, json={"step_ids": chosen})
        assert {x["doc_id"]: x["outcome"] for x in r.json()["reports"]} == {
            first: "started", paid: "cost_not_accepted", None: "gone"}
        assert await queued(session_factory, paid) == []

        cost = (await client.get(STOPPED + "/retry-cost", params={"step_id": chosen})).json()
        assert cost["reports"] == 1 and cost["not_now"] == 2
        r = await client.post(RETRY, json={
            "step_ids": chosen, "accepted_cost_inr": cost["cost_inr"],
            "accepted_unknown_cost": cost["unknown_cost"]})
        assert {x["doc_id"]: x["outcome"] for x in r.json()["reports"]} == {
            first: "joined", paid: "started", None: "gone"}
    assert await queued(session_factory, paid) == ["semantic"]


async def test_what_asks_for_nothing_uses_none_of_the_days_retries(
    make_client, admin, session_factory, kind
) -> None:
    await a_report(session_factory, semantic=FAILED | {"error_kind": kind})
    async with make_client(admin) as client:
        for _ in range(21):
            r = await client.post(RETRY, json={"kind": kind})
            assert r.status_code == 200, r.text
            assert [x["outcome"] for x in r.json()["reports"]] == ["cost_not_accepted"]
            assert "RateLimit-Remaining" not in r.headers


async def test_two_presses_at_once_open_one_run_for_each_report(
    make_client, admin, session_factory, kind
) -> None:
    reports = [await a_report(session_factory, quality=FAILED | {"error_kind": kind})
               for _ in range(3)]
    async with make_client(admin) as client:
        ids = [s["id"] for s in await of_kind(client, kind)]
        both = await asyncio.gather(*(
            client.post(RETRY, json={"step_ids": order}) for order in (ids, ids[::-1])))
    assert all(r.status_code == 200 for r in both)
    outcomes = sorted(x["outcome"] for r in both for x in r.json()["reports"])
    assert outcomes == ["joined"] * 3 + ["started"] * 3
    for report in reports:
        assert len(await runs(session_factory, report)) == 2
    assert len(await audited(session_factory, reports)) == 3


@pytest.mark.parametrize("body", [
    {}, {"kind": "timed_out", "step_ids": ["x"]}, {"step_ids": []},
    {"step_ids": [str(n) for n in range(101)]}, {"kind": "x", "accepted_cost_inr": -1}])
async def test_a_request_that_is_not_clear_is_refused(make_client, admin, body) -> None:
    async with make_client(admin) as client:
        assert (await client.post(RETRY, json=body)).status_code == 422


async def test_the_list_takes_the_same_queries_however_long_it_is(
    make_client, admin, session_factory, migrated_engine, kind
) -> None:
    counted: list[str] = []
    for _ in range(2):
        await a_report(session_factory, quality=FAILED | {"error_kind": kind}, semantic=GAPS)

    def count(conn, cursor, statement, *_) -> None:  # noqa: ANN001
        counted.append(statement)

    async with make_client(admin) as client:
        engine = client._transport.app.state.engine.sync_engine
        event.listen(engine, "before_cursor_execute", count)
        try:
            await of_kind(client, kind, limit=1)
            short = len(counted)
            await of_kind(client, kind)
        finally:
            event.remove(engine, "before_cursor_execute", count)
    assert short and len(counted) == 2 * short


async def test_the_services_are_shown_as_they_are(make_client, admin, session_factory) -> None:
    async def clean() -> None:
        async with session_factory() as s:
            await s.execute(delete(ServiceHealth))
            await s.commit()

    await clean()
    try:
        async with session_factory() as s:
            s.add(ServiceHealth(
                service="azure_openai", state="open", cooldown_seconds=30, last_error=RAW,
                unavailable_since=NOW - timedelta(hours=1),
                retry_at=NOW + timedelta(minutes=5)))
            s.add(ServiceHealth(
                service="vector_store", state="open", cooldown_seconds=30, last_error=RAW,
                unavailable_since=NOW - timedelta(hours=1),
                retry_at=NOW - timedelta(minutes=5)))
            await s.commit()
        async with make_client(admin) as client:
            shown = {s["service"]: s for s in (await client.get(SERVICES)).json()["services"]}
    finally:
        await clean()
    assert {name: s["state"] for name, s in shown.items()} == {
        "azure_ocr": "available", "azure_openai": "unavailable",
        "object_store": "available", "vector_store": "not_tried"}
    assert shown["azure_openai"]["unavailable_since"] and shown["azure_openai"]["retry_at"]
    assert shown["azure_openai"]["error"] == RAW
    assert shown["vector_store"]["unavailable_since"] is None
    assert shown["vector_store"]["retry_at"] is None


async def test_a_deleted_report_is_not_listed(
    make_client, admin, session_factory, kind
) -> None:
    report = await a_report(session_factory, quality=FAILED | {"error_kind": kind})
    async with make_client(admin) as client:
        [step] = await of_kind(client, kind)
        async with session_factory() as s:
            documents = DocumentRepository(s)
            await documents.lock_for_deletion(report)
            await documents.delete(report)
            await s.commit()
        assert await of_kind(client, kind) == []
        assert (await client.post(RETRY, json={"kind": kind})).json() == {
            "reports": [], "beyond_limit": 0}
        r = await client.post(RETRY, json={"step_ids": [step["id"]]})
    assert r.json()["reports"] == [
        {"doc_id": None, "filename": None, "outcome": "gone", "cost_inr": None}]


@pytest.mark.parametrize("params", [
    {}, {"kind": "x", "step_id": "y"}, {"kind": ""}, {"step_id": [str(n) for n in range(101)]}])
async def test_a_cost_is_asked_for_clearly(make_client, admin, params) -> None:
    async with make_client(admin) as client:
        assert (await client.get(STOPPED + "/retry-cost", params=params)).status_code == 422


async def test_what_stopped_after_the_cost_was_shown_is_not_started(
    make_client, admin, session_factory, kind
) -> None:
    failed = FAILED | {"error_kind": kind}
    shown = await a_report(session_factory, quality=failed)
    async with make_client(admin) as client:
        cost = (await client.get(STOPPED + "/retry-cost", params={"kind": kind})).json()
        later = await a_report(session_factory, quality=failed)
        r = await client.post(RETRY, json={"step_ids": cost["step_ids"]})
    assert [(x["doc_id"], x["outcome"]) for x in r.json()["reports"]] == [(shown, "started")]
    assert await queued(session_factory, later) == []


async def test_of_more_than_a_hundred_the_rest_is_left(
    make_client, admin, session_factory, kind
) -> None:
    """From before there were Processing runs, so their cost is not known, and none starts."""
    at = datetime.now(UTC)
    ids = [str(uuid.uuid4()) for _ in range(101)]
    async with session_factory() as s:
        s.add_all(Document(id=doc_id, checksum=uuid.uuid4().hex, filename="r.pdf",
                           doc_key=doc_id, version=1) for doc_id in ids)
        await s.flush()
        s.add_all(StageRun(id=str(uuid.uuid4()), doc_id=doc_id, stage_name="ocr", created_at=at,
                           updated_at=at - timedelta(minutes=n), **FAILED | {"error_kind": kind})
                  for n, doc_id in enumerate(ids))
        await s.commit()
    async with make_client(admin) as client:
        cost = (await client.get(STOPPED + "/retry-cost", params={"kind": kind})).json()
        assert (cost["reports"], cost["beyond_limit"]) == (100, 1)
        assert len(set(cost["step_ids"])) == 100
        done = (await client.post(RETRY, json={"kind": kind})).json()
    assert done["beyond_limit"] == 1
    assert [x["doc_id"] for x in done["reports"]] == ids[:100], "the first to stop is left"
    assert {x["outcome"] for x in done["reports"]} == {"cost_not_accepted"}


async def test_nothing_starts_once_the_days_retries_are_used_up(
    make_client, admin, session_factory, kind, monkeypatch
) -> None:
    monkeypatch.setenv("FDI_RATE_LIMIT_RETRIES_PER_DAY", "1")
    first, second = [await a_report(session_factory, quality=FAILED | {"error_kind": kind + n})
                     for n in "ab"]
    async with make_client(admin) as client:
        assert (await client.post(RETRY, json={"kind": kind + "a"})).status_code == 200
        refused = await client.post(RETRY, json={"kind": kind + "b"})
    assert refused.status_code == 429
    assert await queued(session_factory, first) == ["quality"]
    assert await queued(session_factory, second) == []


async def test_what_a_press_starts_is_sent_at_once(
    make_client, admin, session_factory, kind, monkeypatch
) -> None:
    async with session_factory() as s:  # what other tests left would take the places
        await close_open_steps(s)
        await s.execute(delete(ServiceHealth))
        await s.commit()
    monkeypatch.setattr(StepDispatcher, "flush", FLUSH)
    report = await a_report(session_factory, quality=FAILED | {"error_kind": kind})
    sent: list[object] = []

    class Sender:
        def apply_async(self, args: list[object], kwargs: object, **_: object) -> None:
            sent.extend(args)

    async with make_client(admin) as client:
        monkeypatch.setattr(client._transport.app.state.dispatcher, "_sender", Sender())
        r = await client.post(RETRY, json={"kind": kind})
    assert r.status_code == 200, r.text
    async with session_factory() as s:
        [step] = list(await s.scalars(select(StageRun).where(
            StageRun.doc_id == report, StageRun.status == "queued")))
        assert sent == [step.id] and step.dispatched_at is not None
        await close_open_steps(s)
        await s.commit()


async def test_a_report_that_waits_in_a_batch_is_left_to_it(
    make_client, admin, session_factory, kind
) -> None:
    """The steps the Batch is to make are not in the list; one that it is not is."""
    failed = FAILED | {"error_kind": kind}
    held = await a_report(session_factory, quality=failed, chunks=failed)
    ended = await a_report(session_factory, quality=failed)
    async with session_factory() as s:
        owner = (await UserRepository(s).get_by_email(admin[0])).id
        for status, batch_id in (("paused", f"p-{kind}"), ("finished", f"f-{kind}")):
            s.add(ProcessingBatch(
                id=batch_id, name="Ten banks", owner_id=owner, status=status,
                spending_limit_inr=1, pause_reason="person" if status == "paused" else None,
                finished_at=NOW if status == "finished" else None))
        await s.flush()
        s.add(ProcessingRun(id=str(uuid.uuid4()), doc_id=held, from_stage="chunks",
                            plan=["chunks"], batch_id=f"p-{kind}", batch_doc_id=held))
        await s.execute(update(ProcessingRun).where(ProcessingRun.doc_id == ended)
                        .values(batch_id=f"f-{kind}", batch_doc_id=ended))
        await s.commit()
    async with make_client(admin) as client:
        listed = {(x["doc_id"], x["step"]): x for x in await of_kind(client, kind)}
        assert set(listed) == {(held, "quality"), (ended, "quality")}
        assert listed[held, "quality"]["being_processed"]
        cost = (await client.get(STOPPED + "/retry-cost", params={"kind": kind})).json()
        assert (cost["reports"], cost["not_now"], cost["from_batch"]) == (1, 1, 1)
        r = await client.post(RETRY, json={"step_ids": [x["id"] for x in listed.values()]})
    assert {x["doc_id"]: x["outcome"] for x in r.json()["reports"]} == {
        held: "in_batch", ended: "started"}
    assert (await runs(session_factory, ended))[-1].batch_id is None, "an everyday run"
