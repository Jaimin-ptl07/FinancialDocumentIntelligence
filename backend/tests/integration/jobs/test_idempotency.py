"""A question that is sent again with its `Idempotency-Key`, over HTTP on a real Postgres (E2
spec §8). `/ask` stands for the requests that start an API job; those of Reports and Batches
are in tests/integration/documents/test_idempotent_requests.py."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from fdi.modules.jobs import forget_old_answers, idempotency, limits
from fdi.modules.jobs.outbox import OutboxDispatcher
from fdi.modules.jobs.repository import IdempotencyRepository, KeyOwner
from tests.integration.jobs.test_rate_limits import (  # noqa: F401
    _new_invitee,
    make_client,
    session_factory,
)

# ruff: noqa: F811 -- pytest's fixtures are imported, and named as parameters

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_alembic_applied")]

KEY = "9d3c0b6e-6a0e-4a4e-8b7e-1f2d3c4b5a69"
ROOMY = {"jobs_per_day": 50, "max_concurrent_jobs": 50}


async def ask(client: Any, question: str = "What was revenue?", *, key: str | None = KEY) -> Any:
    headers = {} if key is None else {"Idempotency-Key": key}
    return await client.post("/ask", json={"question": question}, headers=headers)


def replayed(r: Any) -> bool:
    return r.headers.get("idempotency-replayed") == "true"


class Person:
    """What the requests of one person left behind."""

    def __init__(self, sf: Any, email: str) -> None:
        self.sf, self.email = sf, email

    async def _rows(self, sql: str) -> list[Any]:
        async with self.sf() as s:
            return list((await s.execute(text(sql), {"email": self.email})).all())

    async def id(self) -> str:
        return (await self._rows("SELECT id FROM app_user WHERE email = :email"))[0][0]

    async def runs(self) -> int:
        return (await self._rows(
            "SELECT count(*) FROM agent_run t JOIN app_user u ON u.id = t.user_id "
            "WHERE u.email = :email"))[0][0]

    async def jobs(self) -> int:
        return (await self._rows(
            "SELECT count(*) FROM api_job t JOIN app_user u ON u.id = t.user_id "
            "WHERE u.email = :email"))[0][0]

    async def quota_used(self) -> int:
        return (await self._rows(
            "SELECT coalesce(sum(t.count), 0) FROM daily_quota t "
            "JOIN app_user u ON u.id = t.user_id "
            "WHERE u.email = :email AND t.bucket = 'jobs'"))[0][0]

    async def keys(self) -> list[tuple[str, int | None]]:
        return [tuple(r) for r in await self._rows(
            "SELECT t.key, t.status_code FROM idempotency_key t "
            "JOIN app_user u ON u.id = t.user_id WHERE u.email = :email ORDER BY t.key")]

    async def age_keys(self, by: str) -> None:
        async with self.sf() as s:
            await s.execute(text(
                "UPDATE idempotency_key SET created_at = now() - CAST(:by AS text)::interval "
                "WHERE user_id = (SELECT id FROM app_user WHERE email = :email)"),
                {"by": by, "email": self.email})
            await s.commit()


@pytest.fixture
def person(session_factory: Any, invitee: tuple[str, str]) -> Person:
    return Person(session_factory, invitee[0])


class Gate:
    """Holds the first request where it is admitted: it has the key, and did no work yet."""

    def __init__(self) -> None:
        self.reached, self.open = asyncio.Event(), asyncio.Event()
        self.then_fail = False


@pytest.fixture
def first_is_slow(monkeypatch: pytest.MonkeyPatch) -> Gate:
    gate, admit = Gate(), limits.admit_job

    async def slow(*args: Any, **kwargs: Any) -> Any:
        if not gate.reached.is_set():
            gate.reached.set()
            await gate.open.wait()
            if gate.then_fail:
                raise HTTPException(503, "it failed")
        return await admit(*args, **kwargs)

    monkeypatch.setattr(limits, "admit_job", slow)
    return gate


@asynccontextmanager
async def second_waits(client: Any, gate: Gate) -> AsyncIterator[list[asyncio.Task[Any]]]:
    """The same question twice; the second came while the first is at the gate."""
    first = asyncio.create_task(ask(client))
    await asyncio.wait_for(gate.reached.wait(), timeout=30)
    second = asyncio.create_task(ask(client))
    await asyncio.sleep(1)
    assert not second.done(), "it waits for the first"
    try:
        yield [first, second]
    finally:
        gate.open.set()
        await asyncio.gather(first, second, return_exceptions=True)


# --- at the same moment -------------------------------------------------------------


async def test_two_identical_questions_at_once_start_one_run_and_use_one_of_the_days(
    make_client: Any, person: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    flush = OutboxDispatcher.flush

    async def counted(self: OutboxDispatcher, outbox_ids: Any) -> None:
        sent.extend(outbox_ids)
        await flush(self, outbox_ids)

    monkeypatch.setattr(OutboxDispatcher, "flush", counted)
    async with make_client(**ROOMY) as client:
        answers = await asyncio.gather(*(ask(client) for _ in range(4)))
    assert [r.status_code for r in answers] == [202] * 4, [r.text for r in answers]
    assert len({r.text for r in answers}) == 1
    assert sorted(replayed(r) for r in answers) == [False, True, True, True]
    assert (await person.runs(), await person.jobs(), await person.quota_used()) == (1, 1, 1)
    assert len(sent) == 1, "only the first had something to send"


async def test_the_second_waits_for_a_slow_first_and_gets_its_answer(
    make_client: Any, person: Person, first_is_slow: Gate
) -> None:
    async with (make_client(**ROOMY) as client,
                second_waits(client, first_is_slow) as (one, two)):
        first_is_slow.open.set()
        first, second = await asyncio.wait_for(asyncio.gather(one, two), timeout=30)
    assert (first.status_code, second.status_code) == (202, 202)
    assert first.json() == second.json() and replayed(second) and not replayed(first)
    assert await person.runs() == 1


async def test_the_second_does_the_work_if_the_first_fails(
    make_client: Any, person: Person, first_is_slow: Gate
) -> None:
    first_is_slow.then_fail = True
    async with (make_client(**ROOMY) as client,
                second_waits(client, first_is_slow) as (one, two)):
        first_is_slow.open.set()
        first, second = await asyncio.wait_for(asyncio.gather(one, two), timeout=30)
    assert (first.status_code, second.status_code) == (503, 202)
    assert not replayed(second)
    assert (await person.runs(), await person.quota_used()) == (1, 1)


async def test_the_second_does_the_work_if_the_process_of_the_first_dies(
    make_client: Any, person: Person, session_factory: Any
) -> None:
    """Its database connection is cut in the middle of the transaction."""
    owner = KeyOwner(await person.id(), "ask", KEY)
    async with make_client(**ROOMY) as client, session_factory() as dying:
        assert await IdempotencyRepository(dying).claim(
            owner, "x", kept=idempotency.KEPT, wait=timedelta(seconds=1)) is None
        pid = await dying.scalar(text("SELECT pg_backend_pid()"))
        waiting = asyncio.create_task(ask(client))
        await asyncio.sleep(1)
        assert not waiting.done()
        async with session_factory() as s:
            await s.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        r = await asyncio.wait_for(waiting, timeout=30)
        await dying.invalidate()
    assert r.status_code == 202 and not replayed(r)
    assert await person.runs() == 1


async def test_a_fifth_that_would_wait_is_told_at_once(
    make_client: Any, person: Person, first_is_slow: Gate
) -> None:
    """Six at the same moment: one works, four wait, one is sent away."""
    async with make_client(**ROOMY) as client:
        one = asyncio.create_task(ask(client))
        await asyncio.wait_for(first_is_slow.reached.wait(), timeout=30)
        others = [asyncio.create_task(ask(client)) for _ in range(5)]
        try:
            done, waiting = await asyncio.wait(
                others, timeout=3, return_when=asyncio.FIRST_COMPLETED)
        finally:
            first_is_slow.open.set()
        answers = await asyncio.wait_for(asyncio.gather(one, *waiting), timeout=30)
    [sent_away] = done
    assert sent_away.result().status_code == 409
    assert sent_away.result().json()["reason"] == "request_in_progress"
    assert [r.status_code for r in answers] == [202] * 5
    assert await person.runs() == 1


async def test_who_waited_too_long_is_told_to_send_it_again(
    make_client: Any, person: Person, first_is_slow: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(idempotency, "LONGEST_WAIT", timedelta(milliseconds=300))
    async with make_client(**ROOMY) as client:
        one = asyncio.create_task(ask(client))
        await asyncio.wait_for(first_is_slow.reached.wait(), timeout=30)
        try:
            busy = await asyncio.wait_for(ask(client), timeout=30)
        finally:
            first_is_slow.open.set()
        first = await asyncio.wait_for(one, timeout=30)
        again = await ask(client)
    assert busy.status_code == 409 and busy.json()["reason"] == "request_in_progress"
    assert int(busy.headers["Retry-After"]) >= 1
    assert first.status_code == 202 and replayed(again) and again.json() == first.json()
    assert await person.runs() == 1


# --- whose key, for what, for how long ----------------------------------------------


async def test_the_same_key_for_another_question_is_refused(
    make_client: Any, person: Person
) -> None:
    async with make_client(**ROOMY) as client:
        first = await ask(client)
        other = await ask(client, "What was profit?")
        again = await ask(client)
    assert other.status_code == 409 and other.json()["reason"] == "idempotency_key_reused"
    assert again.json() == first.json()
    assert (await person.runs(), await person.quota_used()) == (1, 1)


async def test_another_persons_same_key_is_another_key(
    make_client: Any, person: Person, session_factory: Any
) -> None:
    other = await _new_invitee(session_factory)
    async with make_client(**ROOMY) as client:
        first = await ask(client)
    async with make_client(creds=other, **ROOMY) as client:
        theirs = await ask(client)
    assert theirs.status_code == 202 and not replayed(theirs)
    assert theirs.json()["job_id"] != first.json()["job_id"]
    assert (await person.runs(), await Person(session_factory, other[0]).runs()) == (1, 1)


async def test_a_replay_needs_a_sign_in(make_client: Any) -> None:
    async with make_client(**ROOMY) as client:
        assert (await ask(client)).status_code == 202
        client.headers.pop("Authorization", None)
        client.cookies.clear()
        assert (await ask(client)).status_code == 401


async def test_the_key_is_free_after_24_hours(make_client: Any, person: Person) -> None:
    async with make_client(**ROOMY) as client:
        first = await ask(client)
        await person.age_keys("23 hours 59 minutes")
        assert replayed(await ask(client))
        await person.age_keys("24 hours")
        later = await ask(client, "What was profit?")
        assert replayed(await ask(client, "What was profit?")), "it is kept anew"
    assert later.status_code == 202 and later.json() != first.json()
    assert await person.runs() == 2


async def test_what_was_refused_is_not_kept(make_client: Any, person: Person) -> None:
    async with make_client(jobs_per_day=1, max_concurrent_jobs=50) as client:
        assert (await ask(client, "")).status_code == 422
        assert await person.keys() == []
        assert (await ask(client, key="first")).status_code == 202
        assert (await ask(client)).status_code == 429
    assert await person.keys() == [("first", 202)]


async def test_without_a_key_nothing_changes(make_client: Any, person: Person) -> None:
    async with make_client(**ROOMY) as client:
        answers = [await ask(client, key=None) for _ in range(2)]
    assert [r.status_code for r in answers] == [202, 202]
    assert await person.runs() == 2 and await person.keys() == []


async def test_old_keys_are_purged_and_nobody_is_waited_for(
    make_client: Any, person: Person, session_factory: Any
) -> None:
    async with make_client(**ROOMY) as client:
        await ask(client, key="held")
        await ask(client, key="old")
        await person.age_keys("25 hours")
        await ask(client, key="new")
    async with session_factory() as holding:
        await holding.execute(
            text("SELECT 1 FROM idempotency_key WHERE user_id = :id AND key = 'held' "
                 "FOR UPDATE"), {"id": await person.id()})
        assert await asyncio.wait_for(forget_old_answers(session_factory), timeout=10) >= 1
        assert [k for k, _ in await person.keys()] == ["held", "new"]
    await forget_old_answers(session_factory)
    assert [k for k, _ in await person.keys()] == ["new"]


async def test_an_eval_sent_again_is_one_job(make_client: Any, person: Person) -> None:
    body = {"candidate": "uppercase", "dataset": "toy", "dataset_version": 1}
    async with make_client(**ROOMY) as client:
        first, again = [await client.post(
            "/eval", json=body, headers={"Idempotency-Key": KEY}) for _ in range(2)]
    assert first.status_code == 202, first.text
    assert again.status_code == 202 and replayed(again) and again.json() == first.json()
    assert (await person.jobs(), await person.quota_used()) == (1, 1)


async def test_the_work_waits_for_locks_as_long_as_it_did_before(
    person: Person, session_factory: Any
) -> None:
    """The short wait is for the key only. Seven seconds: what the session was given."""
    owner = KeyOwner(await person.id(), "ask", KEY)
    async with session_factory() as s:
        await s.execute(text("SET lock_timeout = '7s'"))
        await s.commit()
        try:
            assert await IdempotencyRepository(s).claim(
                owner, "x", kept=idempotency.KEPT, wait=timedelta(seconds=1)) is None
            assert await s.scalar(text("SHOW lock_timeout")) == "7s"
            await s.rollback()
        finally:
            await s.execute(text("RESET lock_timeout"))
            await s.commit()
