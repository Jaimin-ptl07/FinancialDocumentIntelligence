"""Retry, and creating and starting a Batch, sent again with the same `Idempotency-Key`, over
HTTP on a real Postgres (E2 spec §8). The key itself is tests/integration/jobs/
test_idempotency.py."""

import asyncio
import uuid
from typing import Any

import pytest
import sqlalchemy

from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.dispatching import StepDispatcher
from tests.integration.documents.test_batch_retry import InBatch, batch  # noqa: F401
from tests.integration.documents.test_batches import BATCHES, admin, create_batch  # noqa: F401
from tests.integration.documents.test_processing_api import (  # noqa: F401
    FAILED,
    GAPS,
    LOST_OCR,
    processing,
    queued,
    read,
    report,
    retries_on_record,
    runs,
)

# ruff: noqa: F811 -- pytest's fixtures are imported, and named as parameters

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """One entry per time a request had steps sent; none is."""
    flushes: list[str] = []

    async def flush(self: StepDispatcher, *, wait: bool = False) -> None:
        flushes.append("steps")

    monkeypatch.setattr(StepDispatcher, "flush", flush)
    return flushes


def key() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid.uuid4())}


def is_replay(r: Any) -> bool:
    return r.headers.get("idempotency-replayed") == "true"


async def agreed(client: Any, doc_id: str) -> dict[str, object]:
    cost = (await client.get(processing(doc_id))).json()["retry_cost_inr"]
    return {"accept_unknown_cost": True} if cost is None else {"accepted_cost_inr": cost}


async def retries_used(session_factory: Any, email: str) -> int:
    async with session_factory() as s:
        return await s.scalar(sqlalchemy.text(
            "SELECT coalesce(sum(q.count), 0) FROM daily_quota q "
            "JOIN app_user u ON u.id = q.user_id "
            "WHERE q.bucket = 'retries' AND u.email = :email"), {"email": email})


async def end_open_run(session_factory: Any, doc_id: str) -> None:
    """It fails once more, so there is something to retry again."""
    async with session_factory() as s:
        steps = StepRepository(s)
        run = await steps.open_run(doc_id)
        assert run is not None
        await s.execute(sqlalchemy.text(
            "UPDATE stage_run SET status = 'failed', error_kind = 'timed_out', attempt = 3 "
            "WHERE processing_run_id = :run"), {"run": run.id})
        await steps.close_run(run, "stopped")
        await s.commit()


async def test_a_retry_sent_twice_at_once_is_one_retry(
    make_client: Any, invitee: Any, session_factory: Any, report: str, sent: list[str]
) -> None:
    await read(session_factory, report, but={"semantic": GAPS, "quality": FAILED})
    async with make_client(invitee) as client:
        cost, one_key = await agreed(client, report), key()
        both = await asyncio.gather(*(
            client.post(processing(report) + "/retry", json=cost, headers=one_key)
            for _ in range(2)))
    assert [r.status_code for r in both] == [202, 202], [r.text for r in both]
    assert both[0].json() == both[1].json()
    assert both[0].json()["updating"] and not both[0].json()["can_retry"]
    assert sorted(is_replay(r) for r in both) == [False, True]
    assert len(await runs(session_factory, report)) == 2, "the first, and one Retry"
    assert await retries_on_record(session_factory, report) == 1
    assert await retries_used(session_factory, invitee[0]) == 1
    assert sent == ["steps"]


async def test_a_retry_that_arrives_late_does_not_start_the_next_one(
    make_client: Any, invitee: Any, session_factory: Any, report: str
) -> None:
    """Without a key it would: what the first asked for has ended, and failed again."""
    await read(session_factory, report, but={"quality": FAILED})
    async with make_client(invitee) as client:
        cost, first_key = await agreed(client, report), key()

        async def press(headers: dict[str, str]) -> Any:
            return await client.post(processing(report) + "/retry", json=cost, headers=headers)

        first = await press(first_key)
        await end_open_run(session_factory, report)
        late = await press(first_key)
        assert late.status_code == 202 and late.json() == first.json() and is_replay(late)
        assert await queued(session_factory, report) == []
        new = await press(key())
    assert new.status_code == 202 and not is_replay(new)
    assert len(await runs(session_factory, report)) == 3


async def test_a_press_that_joined_a_retry_is_kept_too(
    make_client: Any, invitee: Any, session_factory: Any, report: str
) -> None:
    await read(session_factory, report, but={"quality": FAILED})
    async with make_client(invitee) as client:
        cost, second = await agreed(client, report), key()
        url = processing(report) + "/retry"
        await client.post(url, json=cost, headers=key())
        joined = await client.post(url, json=cost, headers=second)
        again = await client.post(url, json=cost, headers=second)
    assert joined.status_code == 202 and not is_replay(joined)
    assert is_replay(again) and again.json() == joined.json()
    assert await retries_used(session_factory, invitee[0]) == 1
    assert await retries_on_record(session_factory, report) == 1


async def test_a_cost_that_was_not_accepted_leaves_the_key_free(
    make_client: Any, invitee: Any, session_factory: Any, report: str
) -> None:
    await read(session_factory, report, but=LOST_OCR)
    async with make_client(invitee) as client:
        one_key, url = key(), processing(report) + "/retry"
        refused = await client.post(url, headers=one_key)
        assert refused.status_code == 409 and refused.json()["reason"] == "cost_not_accepted"
        accepted = await client.post(
            url, json=await agreed(client, report), headers=one_key)
    assert accepted.status_code == 202, accepted.text
    assert await queued(session_factory, report) == ["ocr"]


async def test_a_limit_that_is_used_up_leaves_the_key_free(
    make_client: Any, invitee: Any, session_factory: Any, report: str,
    monkeypatch: pytest.MonkeyPatch
) -> None:
    await read(session_factory, report, but={"quality": FAILED})
    url, one_key = processing(report) + "/retry", key()
    monkeypatch.setenv("FDI_RATE_LIMIT_RETRIES_PER_DAY", "1")
    async with make_client(invitee) as client:
        cost = await agreed(client, report)
        assert (await client.post(url, json=cost, headers=key())).status_code == 202
        await end_open_run(session_factory, report)
        refused = await client.post(url, json=cost, headers=one_key)
    assert refused.status_code == 429, refused.text
    assert await queued(session_factory, report) == []
    monkeypatch.setenv("FDI_RATE_LIMIT_RETRIES_PER_DAY", "2")
    async with make_client(invitee) as client:
        later = await client.post(url, json=cost, headers=one_key)
    assert later.status_code == 202 and not is_replay(later)
    assert await queued(session_factory, report) == ["quality"]


async def test_the_key_is_for_one_report(
    make_client: Any, invitee: Any, session_factory: Any, report: str
) -> None:
    await read(session_factory, report, but={"quality": FAILED})
    async with make_client(invitee) as client:
        cost, one_key = await agreed(client, report), key()
        first = await client.post(processing(report) + "/retry", json=cost, headers=one_key)
        other = await client.post(
            processing(str(uuid.uuid4())) + "/retry", json=cost, headers=one_key)
    assert first.status_code == 202
    assert other.status_code == 409 and other.json()["reason"] == "idempotency_key_reused"


async def test_a_batch_is_created_once(
    make_client: Any, admin: Any, session_factory: Any
) -> None:
    name, one_key = f"Banks {uuid.uuid4().hex}", key()
    async with make_client(admin) as client:
        both = await asyncio.gather(*(
            client.post(BATCHES, json={"name": name, "spending_limit_inr": 500},
                        headers=one_key) for _ in range(2)))
        listed = (await client.get(BATCHES)).json()["batches"]
    assert [r.status_code for r in both] == [201, 201], [r.text for r in both]
    assert both[0].json() == both[1].json()
    assert [b["id"] for b in listed if b["name"] == name] == [both[0].json()["id"]]


async def test_a_batch_starts_once_and_says_so_twice(
    make_client: Any, admin: Any, session_factory: Any, report: str, sent: list[str]
) -> None:
    """Without the key the second is refused: the Batch runs already."""
    await read(session_factory, report, but={"quality": FAILED})
    async with make_client(admin) as client:
        one = f"{BATCHES}/{(await create_batch(client))['id']}"
        empty_key = key()
        assert (await client.post(f"{one}/start", headers=empty_key)).status_code == 409
        added = await client.post(f"{one}/reports", json={"doc_ids": [report]})
        assert added.status_code == 200 and added.json()["added"] == [report], added.text
        sent.clear()
        both = await asyncio.gather(*(
            client.post(f"{one}/start", headers=empty_key) for _ in range(2)))
        assert (await client.post(f"{one}/start")).status_code == 409
    assert [r.status_code for r in both] == [200, 200], [r.text for r in both]
    assert both[0].json() == both[1].json() and both[0].json()["status"] == "running"
    assert both[0].json()["reports"][0]["doc_id"] == report
    assert sent == ["steps"], "the refused and the repeated ones send nothing"


async def test_a_retry_from_a_batch_is_one_retry(batch: InBatch, sent: list[str]) -> None:
    [shown] = (await batch.seen())["reports"]
    cost = shown["processing"]["retry_cost_inr"]
    body = {"accept_unknown_cost": True} if cost is None else {"accepted_cost_inr": cost}
    one_key = key()
    both = await asyncio.gather(*(
        batch.client.post(f"{batch.one}/reports/{batch.doc_id}/retry", json=body,
                          headers=one_key) for _ in range(2)))
    assert [r.status_code for r in both] == [202, 202], [r.text for r in both]
    assert both[0].json() == both[1].json() and not both[0].json()["can_retry"]
    assert sorted(is_replay(r) for r in both) == [False, True]
    assert len(await runs(batch.sf, batch.doc_id)) == 2
    assert sent == ["steps"]
