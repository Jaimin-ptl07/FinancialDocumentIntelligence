"""`/api/v1/reports/{id}/processing` and its Retry over HTTP, on a real Postgres (E2 spec
§9). The steps are written down as a worker leaves them; nothing publishes or runs one."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy
from sqlalchemy import event, select

import fdi.workers.composition  # noqa: F401 -- registers every stage
from fdi.modules.documents import REGISTRY, DagResolver, RegistryRepository
from fdi.modules.documents.models import Document, OcrOperation, ProcessingRun, StageRun
from fdi.modules.documents.services.dispatching import StepDispatcher
from fdi.modules.identity.repository import UserRepository

pytestmark = pytest.mark.integration

PLAN = DagResolver(REGISTRY.all()).plan("ocr")
RAW = "psycopg.errors.Secret: host=db.internal"
FAILED = {"status": "failed", "error": RAW, "error_kind": "timed_out", "attempt": 3}
GAPS = {"gaps": {"sections": ["Risk factors"]}}


@pytest.fixture(autouse=True)
def nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    async def flush(self: StepDispatcher, *, wait: bool = False) -> None: ...

    monkeypatch.setattr(StepDispatcher, "flush", flush)


async def read(session_factory, doc_id: str, *, but=None, steps=PLAN) -> str:
    """One Processing run of the Report, finished an hour ago: every step done, but those
    that end as given. With only some `steps`: one that is open now."""
    finished = steps is PLAN
    run_id = str(uuid.uuid4())
    began = datetime.now(UTC) - timedelta(minutes=90 if finished else 5)
    async with session_factory() as s:
        s.add(ProcessingRun(
            id=run_id, doc_id=doc_id, from_stage="ocr", plan=list(PLAN), requested_at=began,
            finished_at=began + timedelta(minutes=30) if finished else None,
            outcome="with_gaps" if finished else None))
        await s.flush()
        for n, stage in enumerate(steps):
            at = began + timedelta(seconds=n + 1)
            how = {"status": "done"} | (but or {}).get(stage, {})
            made = {} if how["status"] != "done" else {
                "artifact_key": f"{doc_id}/{stage}", "output_hash": "out",
                "input_hash": "in", "stage_version": 1}
            s.add(StageRun(
                id=str(uuid.uuid4()), doc_id=doc_id, stage_name=stage, processing_run_id=run_id,
                created_at=at, started_at=at, updated_at=at, **made | how))
        await s.commit()
    return run_id


@pytest.fixture
async def report(session_factory, _alembic_applied) -> str:
    doc_id = str(uuid.uuid4())
    async with session_factory() as s:
        s.add(Document(id=doc_id, checksum=uuid.uuid4().hex, filename="report.pdf",
                       doc_key=doc_id, version=1, link_status="linked"))
        await s.commit()
    return doc_id


async def queued(session_factory, doc_id: str) -> list[str]:
    async with session_factory() as s:
        return sorted(await s.scalars(select(StageRun.stage_name).where(
            StageRun.doc_id == doc_id, StageRun.status == "queued")))


async def runs(session_factory, doc_id: str) -> list[ProcessingRun]:
    async with session_factory() as s:
        return list(await s.scalars(
            select(ProcessingRun).where(ProcessingRun.doc_id == doc_id)
            .order_by(ProcessingRun.requested_at)))


def processing(doc_id: str) -> str:
    return f"/api/v1/reports/{doc_id}/processing"


async def press(client, doc_id: str):
    """Retry at the cost that is shown, as the screen does."""
    cost = (await client.get(processing(doc_id))).json()["retry_cost_inr"]
    agreed = {"accept_unknown_cost": True} if cost is None else {"accepted_cost_inr": cost}
    return await client.post(processing(doc_id) + "/retry", json=agreed)


async def retries_on_record(session_factory, doc_id: str) -> int:
    async with session_factory() as s:
        return await s.scalar(sqlalchemy.text(
            "SELECT count(*) FROM audit_event WHERE subject_id = :id "
            "AND action = 'report.processing_retried'"), {"id": doc_id})


async def test_the_status_says_what_is_ready_and_what_is_missing(
    make_client, invitee, session_factory, report
) -> None:
    await read(session_factory, report, but={"semantic": GAPS})
    async with make_client(invitee) as client:
        shown = (await client.get(processing(report))).json()
    assert shown["state"] == "with_gaps"
    assert (shown["search"], shown["figures"]) == ("ready", "ready")
    assert shown["gaps"] == ["1 section could not be read: Risk factors"]
    assert shown["can_retry"] and not shown["updating"]
    assert shown["steps_done"] == shown["steps_total"] == len(PLAN)


async def test_a_retry_repeats_only_failed_stopped_and_gap_steps(
    make_client, invitee, session_factory, report
) -> None:
    first = await read(session_factory, report, but={"semantic": GAPS, "quality": FAILED})
    async with make_client(invitee) as client:
        r = await press(client, report)

    assert r.status_code == 202, r.text
    assert r.json()["updating"] and not r.json()["can_retry"]
    assert r.headers["RateLimit-Limit"] == "20"
    assert await queued(session_factory, report) == ["quality", "semantic"]
    _, retry = await runs(session_factory, report)
    assert retry.retry_of == first and retry.requested_by is not None
    assert not {"ocr", "ast", "fog_mapping"} & set(retry.plan), "what is there is kept"
    async with session_factory() as s:
        [event_row] = (await s.execute(sqlalchemy.text(
            "SELECT action, details->>'processing_run_id' FROM audit_event "
            "WHERE subject_id = :id"), {"id": report})).all()
    assert tuple(event_row) == ("report.processing_retried", retry.id)


async def test_two_simultaneous_retries_give_one_run(
    make_client, invitee, session_factory, report
) -> None:
    await read(session_factory, report, but={"semantic": GAPS, "quality": FAILED})
    async with make_client(invitee) as client:
        both = await asyncio.gather(*(press(client, report) for _ in range(2)))
    assert [r.status_code for r in both] == [202, 202]
    assert len(await runs(session_factory, report)) == 2, "the first, and one Retry"
    assert await queued(session_factory, report) == ["quality", "semantic"]
    assert await retries_on_record(session_factory, report) == 1, "the other asked for nothing"


LOST_OCR = {"normalize": {"status": "failed", "error": RAW, "error_kind": "missing_input",
                          "gaps": {"to_pay_for": ["ocr"]}}}


async def test_a_cost_that_was_not_accepted_starts_nothing(
    make_client, invitee, session_factory, report
) -> None:
    await read(session_factory, report, but=LOST_OCR)
    async with make_client(invitee) as client:
        shown = (await client.get(processing(report))).json()
        refused = await client.post(processing(report) + "/retry")
    assert refused.status_code == 409
    problem = refused.json()
    assert problem["reason"] == "cost_not_accepted"
    assert problem["processing"]["retry_cost_basis"] == shown["retry_cost_basis"]
    assert "reading the PDF" in shown["retry_cost_basis"]
    assert await queued(session_factory, report) == []
    assert len(await runs(session_factory, report)) == 1


@pytest.mark.parametrize("status", ["queued", "running"])
async def test_a_second_press_does_not_lift_the_limit_of_ocr_again(
    make_client, invitee, session_factory, report, status
) -> None:
    """Since the first press the PDF was sent once, and nothing came of it."""
    await read(session_factory, report, but=LOST_OCR)
    async with make_client(invitee) as client:
        assert (await press(client, report)).status_code == 202
        assert await queued(session_factory, report) == ["ocr"]
        async with session_factory() as s:
            [step] = await s.scalars(select(StageRun).where(
                StageRun.doc_id == report, StageRun.status == "queued"))
            if status == "running":
                step.status, step.started_at = "running", datetime.now(UTC)
            s.add(OcrOperation(
                id=str(uuid.uuid4()), doc_id=report, stage_run_id=step.id, state="uncertain",
                pages=3, page_price_inr=1, azure_model="m"))
            await s.commit()
        again = await client.post(
            processing(report) + "/retry",
            json={"accepted_cost_inr": 1e6, "accept_unknown_cost": True})
    assert again.status_code == 202
    async with session_factory() as s:
        allowed = await s.scalar(
            select(OcrOperation.repeat_allowed).where(OcrOperation.doc_id == report))
        rerun = await s.scalar(
            select(StageRun.rerun_requested).where(StageRun.id == step.id))
    assert (allowed, rerun) == (False, False)
    assert await retries_on_record(session_factory, report) == 1


async def test_a_press_while_the_report_is_deleted_finds_it_gone(
    make_client, invitee, session_factory, report
) -> None:
    await read(session_factory, report, but={"quality": FAILED})
    async with make_client(invitee) as client, session_factory() as deleting:
        await RegistryRepository(deleting).lock_document(report)
        pressed = asyncio.create_task(client.post(processing(report) + "/retry"))
        await asyncio.sleep(1)
        assert not pressed.done(), "it waits for the deletion"
        for statement in ("DELETE FROM stage_run WHERE doc_id = :id",
                          "UPDATE processing_run SET doc_id = NULL WHERE doc_id = :id",
                          "DELETE FROM document WHERE id = :id"):
            await deleting.execute(sqlalchemy.text(statement), {"id": report})
        await deleting.commit()
        answer = await asyncio.wait_for(pressed, timeout=30)
    assert answer.status_code == 404
    assert await retries_on_record(session_factory, report) == 0


async def test_what_cannot_be_retried_is_refused_and_costs_no_retry(
    make_client, invitee, session_factory, report
) -> None:
    async with make_client(invitee) as client:
        unknown = str(uuid.uuid4())
        assert (await client.get(processing(unknown))).status_code == 404
        assert (await client.post(processing(unknown) + "/retry")).status_code == 404
        await read(session_factory, report)
        complete = await client.post(processing(report) + "/retry")
        await read(session_factory, report, steps=("ocr",), but={"ocr": {"status": "running"}})
        busy = await client.post(processing(report) + "/retry")
    assert (complete.status_code, busy.status_code) == (409, 409)
    assert complete.json()["reason"] == "nothing_to_retry"
    assert busy.json()["reason"] == "being_processed"
    assert "being processed" in busy.text and report not in busy.text
    async with session_factory() as s:
        spent = await s.scalar(sqlalchemy.text(
            "SELECT count(*) FROM daily_quota q JOIN app_user u ON u.id = q.user_id "
            "WHERE q.bucket = 'retries' AND u.email = :email"), {"email": invitee[0]})
    assert spent == 0


async def test_a_person_may_retry_twenty_times_a_day(
    make_client, invitee, session_factory, report, monkeypatch
) -> None:
    monkeypatch.setenv("FDI_RATE_LIMIT_RETRIES_PER_DAY", "1")
    other = str(uuid.uuid4())
    async with session_factory() as s:
        s.add(Document(id=other, checksum=uuid.uuid4().hex, filename="b.pdf", doc_key=other,
                       version=1, link_status="linked"))
        await s.commit()
    for doc_id in (report, other):
        await read(session_factory, doc_id, but={"quality": FAILED})
    async with make_client(invitee) as client:
        assert (await press(client, report)).status_code == 202
        assert (await press(client, report)).status_code == 202, "it asks for nothing more"
        refused = await press(client, other)
    assert refused.status_code == 429
    assert await queued(session_factory, other) == []


async def test_only_an_admin_sees_the_technical_text(
    make_client, invitee, another_invitee, session_factory, report
) -> None:
    await read(session_factory, report, but={"quality": FAILED})
    async with session_factory() as s:
        users = UserRepository(s)
        admin = await users.get_by_email(another_invitee[0])
        assert admin is not None
        await users.set_admin(admin.id, admin=True)
        await s.commit()

    async def seen_by(who) -> tuple[str, str | None]:
        async with make_client(who) as client:
            status = await client.get(processing(report))
            stages = (await client.get(f"/documents/{report}/stages")).json()["stages"]
        return status.text, next(s["error"] for s in stages if s["name"] == "quality")

    status, error = await seen_by(invitee)
    assert error and "Secret" not in error and "timed_out" not in error
    assert "Secret" not in status and "timed_out" not in status
    status, error = await seen_by(another_invitee)
    assert error == RAW and "Secret" not in status


async def test_a_company_page_stays_ready_and_takes_no_query_per_report(
    make_client, invitee, session_factory, report, filed_report
) -> None:
    """Each `index` is being made again. The query count is the same for one and three."""
    company = filed_report["company_id"]

    async def file(doc_id: str) -> None:
        async with session_factory() as s:
            await s.execute(sqlalchemy.update(Document).where(Document.id == doc_id)
                            .values(company_id=company, link_status="linked"))
            await s.commit()
        await read(session_factory, doc_id, but={"semantic": GAPS})
        await read(session_factory, doc_id, steps=("index",), but={"index": {"status": "running"}})

    await file(filed_report["doc_id"])
    async with make_client(invitee) as client:
        sent: list[str] = []
        engine = client._transport.app.state.engine.sync_engine
        event.listen(engine, "before_cursor_execute", lambda *args: sent.append(args[2]))

        async def listed() -> tuple[list[dict], int]:
            before = len(sent)
            r = await client.get(f"/api/v1/companies/{company}/reports")
            return r.json()["reports"], len(sent) - before

        await listed()  # what a first request reads once
        one, for_one = await listed()
        for doc_id in (report, str(uuid.uuid4())):
            if doc_id != report:
                async with session_factory() as s:
                    s.add(Document(id=doc_id, checksum=uuid.uuid4().hex, filename="b.pdf",
                                   doc_key=doc_id, version=1))
                    await s.commit()
            await file(doc_id)
        three, for_three = await listed()
    assert (len(one), len(three)) == (1, 3)
    assert for_three == for_one
    assert {r["processing_status"] for r in three} == {"ready"}
    assert all(r["processing"]["updating"] for r in three)


async def test_reading_the_status_of_an_old_report_changes_nothing(
    make_client, invitee, session_factory, filed_report
) -> None:
    """From before there were Processing runs."""
    async with make_client(invitee) as client:
        shown = (await client.get(processing(filed_report["doc_id"]))).json()
    assert shown["state"] == "stopped" and shown["can_retry"]
    assert await runs(session_factory, filed_report["doc_id"]) == []
    assert await queued(session_factory, filed_report["doc_id"]) == []
