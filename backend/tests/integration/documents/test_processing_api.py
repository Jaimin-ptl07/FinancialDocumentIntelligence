"""`/api/v1/reports/{id}/processing` and its Retry over HTTP, on a real Postgres (E2 spec
§9). The steps are written down as a worker leaves them; nothing publishes or runs one."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy
from sqlalchemy import event, select

import fdi.workers.composition  # noqa: F401 -- registers every stage
from fdi.modules.documents import REGISTRY, DagResolver
from fdi.modules.documents.models import Document, ProcessingRun, StageRun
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
        r = await client.post(processing(report) + "/retry")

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
        both = await asyncio.gather(
            *(client.post(processing(report) + "/retry") for _ in range(2)))
    assert [r.status_code for r in both] == [202, 202]
    assert len(await runs(session_factory, report)) == 2, "the first, and one Retry"
    assert await queued(session_factory, report) == ["quality", "semantic"]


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
    await read(session_factory, report, but={"quality": FAILED})
    async with make_client(invitee) as client:
        assert (await client.post(processing(report) + "/retry")).status_code == 202
        refused = await client.post(processing(report) + "/retry")
    assert refused.status_code == 429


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
