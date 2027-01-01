"""A request that is sent again with its `Idempotency-Key` (E2 spec §8), without a database:
what counts as the same request, what is answered, and when `submit_job` records the answer.
That two at once wait for each other is tests/integration/jobs/test_idempotency.py."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Annotated, Any
from unittest.mock import AsyncMock

import pytest
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Response
from fastapi.routing import iter_route_contexts
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from fdi.modules.identity.dependencies import require_access_token
from fdi.modules.jobs import idempotency, submission
from fdi.modules.jobs.dependencies import IdempotencyDep, get_idempotency
from fdi.modules.jobs.repository import KeyInUse, KeyOwner, StoredAnswer

KEY = "5f0c2c1e-3f0e-4f55-9d3a-0d6f5a3c1b11"


class Session:
    """Keeps what was done with it, in order."""

    def __init__(self, did: list[str]) -> None:
        self.did = did
        self.info: dict[str, object] = {}
        self.sync_session = self
        self._transaction = object()

    def get_transaction(self) -> object:
        return self._transaction

    async def commit(self) -> None:
        self.did.append("commit")
        self._transaction = object()

    async def rollback(self) -> None:
        self.did.append("rollback")
        self._transaction = object()


class Keys:
    """Stands in for `IdempotencyRepository`: one dict for every request of a test."""

    stored: dict[KeyOwner, StoredAnswer]
    held: set[KeyOwner]
    did: list[str]

    def __init__(self, _session: object) -> None: ...

    async def claim(self, owner: KeyOwner, request_hash: str, *, wait: Any, **_: object) -> Any:
        if owner in self.held:
            if wait >= idempotency.LONGEST_WAIT and self.let_go is not None:
                self.arrived.release()
                await self.let_go.wait()
            raise KeyInUse(owner.key)
        if owner not in self.stored:
            self.hashes[owner] = request_hash
        return self.stored.get(owner)

    async def answer(self, owner: KeyOwner, *, status_code: int, body: object) -> None:
        self.did.append("record")
        self.stored[owner] = StoredAnswer(self.hashes[owner], status_code, body)

    hashes: dict[KeyOwner, str]
    # Counts who waits, if the test lets them.
    arrived: asyncio.Semaphore
    let_go: asyncio.Event | None = None


@pytest.fixture
def did() -> list[str]:
    return []


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch, did: list[str]) -> type[Keys]:
    fresh = type("FreshKeys", (Keys,), {"stored": {}, "held": set(), "hashes": {}, "did": did,
                                    "arrived": asyncio.Semaphore(0)})
    monkeypatch.setattr(idempotency, "IdempotencyRepository", fresh)
    return fresh


class Question(BaseModel):
    text: str
    pages: int = 5


@pytest.fixture
async def client(did: list[str], keys: type[Keys]) -> AsyncIterator[AsyncClient]:
    router = APIRouter(prefix="/things")

    def session() -> Session:
        return Session(did)

    @router.post("/{thing_id}/ask", status_code=202)
    async def ask(
        thing_id: str, body: Question, s: Annotated[Any, Depends(session)], idem: IdempotencyDep
    ) -> Any:
        if (again := await idem.replay(s, body)) is not None:
            return again.response()
        if body.text == "refuse":
            raise HTTPException(429, "not today")
        did.append("work")
        answer = {"run": did.count("work"), "thing": thing_id}
        await idem.record(s, status_code=202, body=answer)
        await s.commit()
        return answer

    def user(authorization: Annotated[str, Header()] = "ann") -> str:
        return authorization

    app = FastAPI()
    app.include_router(router, prefix="/v1")
    app.dependency_overrides[require_access_token] = user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def ask(
    client: AsyncClient, body: object = None, *, key: str | None = KEY, thing: str = "1",
    user: str = "ann",
) -> Any:
    headers = {"authorization": user} | ({} if key is None else {"Idempotency-Key": key})
    return await client.post(f"/v1/things/{thing}/ask", json=body or {"text": "a"},
                             headers=headers)


async def test_the_same_request_gets_the_first_answer_and_no_second_work(
    client: AsyncClient, did: list[str]
) -> None:
    first, again = await ask(client), await ask(client)
    assert (first.status_code, again.status_code) == (202, 202)
    assert first.json() == again.json() == {"run": 1, "thing": "1"}
    assert "idempotency-replayed" not in first.headers
    assert again.headers["idempotency-replayed"] == "true"
    assert did == ["work", "record", "commit", "rollback"], "the second lets go of the key"


async def test_a_value_left_out_is_the_same_as_its_default(
    client: AsyncClient, did: list[str]
) -> None:
    await ask(client, {"text": "a"})
    again = await ask(client, {"pages": 5, "text": "a"})
    assert again.status_code == 202 and did.count("work") == 1


@pytest.mark.parametrize("other", [{"body": {"text": "b"}}, {"thing": "2"}])
async def test_the_same_key_for_something_else_is_refused(
    client: AsyncClient, did: list[str], other: dict[str, Any]
) -> None:
    await ask(client)
    refused = await ask(client, other.get("body"), thing=other.get("thing", "1"))
    assert refused.status_code == 409
    assert refused.json()["detail"]["reason"] == "idempotency_key_reused"
    assert did.count("work") == 1 and did[-1] == "rollback"


async def test_another_persons_same_key_is_another_key(
    client: AsyncClient, did: list[str]
) -> None:
    await ask(client, {"text": "a"})
    other = await ask(client, {"text": "b"}, user="bob")
    assert other.json()["run"] == 2


async def test_a_refusal_is_not_kept(client: AsyncClient, keys: type[Keys]) -> None:
    assert (await ask(client, {"text": "refuse"})).status_code == 429
    assert keys.stored == {}


async def test_a_key_that_stays_in_use_says_to_try_again(
    client: AsyncClient, keys: type[Keys], did: list[str]
) -> None:
    keys.held.add(KeyOwner("ann", "ask", KEY))
    busy = await ask(client)
    assert busy.status_code == 409
    assert busy.json()["detail"]["reason"] == "request_in_progress"
    assert int(busy.headers["retry-after"]) >= 1
    assert set(did) == {"rollback"}


async def test_only_four_requests_of_a_person_wait_at_once(
    client: AsyncClient, keys: type[Keys]
) -> None:
    """Each holds a connection of the pool that everybody shares."""
    keys.held |= {KeyOwner(user, "ask", KEY) for user in ("ann", "bob")}
    keys.let_go = asyncio.Event()

    async def until_waiting(count: int) -> None:
        async with asyncio.timeout(10):
            for _ in range(count):
                await keys.arrived.acquire()

    waiting = [asyncio.create_task(ask(client)) for _ in range(4)]
    await until_waiting(4)
    fifth = await asyncio.wait_for(ask(client), timeout=10)
    assert fifth.status_code == 409
    assert fifth.json()["detail"]["reason"] == "request_in_progress"
    assert (await ask(client, key="another")).status_code == 202, "it has nobody to wait for"
    waiting.append(asyncio.create_task(ask(client, user="bob")))
    await until_waiting(1)
    keys.let_go.set()
    await asyncio.gather(*waiting)
    await ask(client)
    await until_waiting(1)  # there is room again


async def test_no_more_than_four_wait_if_all_come_together(
    client: AsyncClient, keys: type[Keys], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(self: Session) -> None:
        await asyncio.sleep(0.01)

    monkeypatch.setattr(Session, "rollback", slow)
    keys.held.add(KeyOwner("ann", "ask", KEY))
    keys.let_go = asyncio.Event()
    together = [asyncio.create_task(ask(client)) for _ in range(6)]
    done, _ = await asyncio.wait(together, timeout=1)
    keys.let_go.set()
    await asyncio.gather(*together)
    assert len(done) == 2


async def test_an_answer_is_recorded_only_with_the_work(
    keys: type[Keys], did: list[str]
) -> None:
    """A commit before it lets go of the key: another request could do the work again."""
    idem = idempotency.Idempotency(KeyOwner("ann", "ask", KEY), {})
    session: Any = Session(did)
    with pytest.raises(RuntimeError):
        await idem.record(session, status_code=202, body={})
    assert await idem.replay(session, None) is None
    await session.commit()
    with pytest.raises(RuntimeError):
        await idem.record(session, status_code=202, body={})
    assert keys.stored == {}


class Money(BaseModel):
    limit: Decimal


@pytest.mark.parametrize(("other", "same"), [("500.00", True), ("5E+2", True), ("500.01", False)])
async def test_the_same_sum_written_otherwise_is_the_same_request(
    keys: type[Keys], did: list[str], other: str, same: bool
) -> None:
    idem = idempotency.Idempotency(KeyOwner("ann", "ask", KEY), {})
    session: Any = Session(did)
    assert await idem.replay(session, Money(limit=Decimal("500"))) is None
    await idem.record(session, status_code=202, body={})
    if same:
        assert await idem.replay(session, Money(limit=Decimal(other))) is not None
    else:
        with pytest.raises(HTTPException):
            await idem.replay(session, Money(limit=Decimal(other)))


async def test_without_a_key_nothing_is_looked_up_or_kept(
    client: AsyncClient, keys: type[Keys], did: list[str]
) -> None:
    await ask(client, key=None)
    await ask(client, key=None)
    assert did == ["work", "commit"] * 2
    assert keys.stored == {}


@pytest.mark.parametrize("key", ["", "a" * 129, "two words", "a/b", "k\u00e9y"])
async def test_a_key_of_another_form_is_a_validation_error(
    client: AsyncClient, did: list[str], key: str
) -> None:
    r = await client.post("/v1/things/1/ask", json={"text": "a"},
                          headers=[(b"Idempotency-Key", key.encode())])
    assert r.status_code == 422, r.text
    assert did == []


# --- submit_job ------------------------------------------------------------------


@pytest.fixture
def submit(
    monkeypatch: pytest.MonkeyPatch, did: list[str], keys: type[Keys]
) -> Iterator[Any]:
    monkeypatch.setattr(submission.ratelimit, "admit_job", AsyncMock(
        return_value=SimpleNamespace(window_start=None, limit=1, remaining=0, reset_seconds=1)))
    refund = AsyncMock()
    monkeypatch.setattr(submission.ratelimit, "refund", refund)
    monkeypatch.setattr(submission, "JobRepository",
                        lambda s: SimpleNamespace(create=AsyncMock()))

    class Dispatcher:
        async def flush(self, ids: list[str]) -> None:
            did.append("sent")

    async def run(enqueue: Any, **more: Any) -> Any:
        idem = idempotency.Idempotency(KeyOwner("ann", "ask", KEY), {})
        session: Any = Session(did)
        assert await idem.replay(session, None) is None
        return await submission.submit_job(
            session, Dispatcher(), SimpleNamespace(spend=None), Response(),  # type: ignore[arg-type]
            user_id="ann", kind="ask", params={}, correlation_id="c", enqueue=enqueue,
            idempotency=idem, **more)

    run.refund = refund  # type: ignore[attr-defined]
    yield run


async def test_submit_job_records_its_answer_with_the_work_and_then_sends_it(
    submit: Any, keys: type[Keys], did: list[str]
) -> None:
    async def enqueue(job_id: str) -> str:
        did.append("work")
        return "outbox"

    accepted = await submit(enqueue)
    assert did == ["work", "record", "commit", "sent"]
    [stored] = keys.stored.values()
    assert (stored.status_code, stored.body) == (202, accepted.model_dump())


async def test_submit_job_records_what_the_route_answers(
    submit: Any, keys: type[Keys]
) -> None:
    async def enqueue(job_id: str) -> str:
        return "outbox"

    accepted = await submit(enqueue, answer=lambda a: {"run_id": "r", "job_id": a.job_id})
    [stored] = keys.stored.values()
    assert stored.body == {"run_id": "r", "job_id": accepted.job_id}


async def test_submit_job_that_fails_records_nothing(
    submit: Any, keys: type[Keys], did: list[str]
) -> None:
    async def enqueue(job_id: str) -> str:
        raise ValueError("refused")

    with pytest.raises(ValueError, match="refused"):
        await submit(enqueue)
    assert keys.stored == {} and "sent" not in did
    submit.refund.assert_awaited_once()


# --- the routes --------------------------------------------------------------------

HONOUR_THE_KEY = {
    "/ask", "/eval",
    "/api/v1/conversations", "/api/v1/conversations/{conversation_id}/messages",
    "/api/v1/research/{session_id}/messages", "/api/v1/research-reports",
    "/api/v1/agent-runs/{run_id}/resume",
    "/api/v1/extractions", "/api/v1/extractions/{run_id}/retry",
    "/api/v1/admin/llm-registry/{kind}/{name}/draft/eval",
    "/api/v1/reports/{doc_id}/processing/retry",
    "/api/v1/batches", "/api/v1/batches/{batch_id}/start",
    "/api/v1/batches/{batch_id}/reports/{doc_id}/retry",
}


# Starts paid work too, but each Report in a transaction of its own, which one key cannot
# cover. Sent again it joins what is open, and starts no more than the accepted cost.
TAKES_NO_KEY = "/api/v1/processing/stopped/retry"


def test_every_request_that_starts_paid_work_honours_the_key() -> None:
    """And their endpoints have different names, which is what tells their keys apart."""
    from fdi.main import create_app

    def asks_for_it(dependant: Any) -> bool:
        return any(d.call is get_idempotency or asks_for_it(d) for d in dependant.dependencies)

    routes = list(iter_route_contexts(create_app().routes))
    assert TAKES_NO_KEY in {r.path for r in routes}
    found = [r for r in routes
             if getattr(r, "dependant", None) is not None and asks_for_it(r.dependant)]
    assert {r.path for r in found} == HONOUR_THE_KEY
    assert {m for r in found for m in r.methods or ()} == {"POST"}
    assert len({r.endpoint.__name__ for r in found}) == len(found)
