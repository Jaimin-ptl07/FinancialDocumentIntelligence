"""A request that starts work can be sent again without starting it twice (E2 spec §8).

The sender puts a new `Idempotency-Key` on each action of a person, and the same one when that
action is sent again. A route that takes `IdempotencyDep` does this:

    if (again := await idempotency.replay(session, body)) is not None:
        return again.response()
    ...                                            # the work, in `session`
    await idempotency.record(session, status_code=202, body=answer)
    await session.commit()
    ...                                            # send what the commit owes

The key, the work and the answer are one transaction. So the same request at the same moment
waits at `replay` and then gets the stored answer, and if the first fails or its process dies,
nothing is stored and the second does the work. A refusal is never stored: raise before
`record`, and do not commit.

Call `replay` before anything is locked. A request then holds nothing else while it waits for a
key, and no two can wait for each other.

Without the header both calls do nothing."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

import structlog
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.jobs.repository import IdempotencyRepository, KeyInUse, KeyOwner

log = structlog.get_logger(__name__)

KEPT: Final = timedelta(hours=24)
# For how long a request waits for the same one that came before it. It holds a database
# connection meanwhile.
LONGEST_WAIT: Final = timedelta(seconds=5)
_TRY_AGAIN_AFTER_SECONDS: Final = 2

MAX_KEY_LENGTH: Final = 128
KEY_PATTERN: Final = r"^[A-Za-z0-9._:-]+$"
# On an answer that was stored: nothing was done for it.
REPLAYED_HEADER: Final = "Idempotency-Replayed"


@dataclass(frozen=True)
class Replay:
    """What the first request was answered."""

    status_code: int
    body: object

    def response(self) -> JSONResponse:
        return JSONResponse(self.body, self.status_code, headers={REPLAYED_HEADER: "true"})


@dataclass(frozen=True)
class Idempotency:
    """`owner` is None for a request without a key. `path`: its path parameters."""

    owner: KeyOwner | None
    path: Mapping[str, object]

    async def replay(self, s: AsyncSession, request: BaseModel | None) -> Replay | None:
        """The answer of the first request with this key, or None if this is the first. 409
        if the key was used for something else, or its request takes too long. `s` is rolled
        back unless this is the first."""
        if self.owner is None:
            return None
        asked = _hash(self.path, request)
        try:
            stored = await IdempotencyRepository(s).claim(
                self.owner, asked, kept=KEPT, wait=LONGEST_WAIT)
        except KeyInUse as exc:
            await s.rollback()
            raise HTTPException(
                409, {"message": "This request is still being worked on. Send it again in a "
                                 "moment.", "reason": "request_in_progress"},
                headers={"Retry-After": str(_TRY_AGAIN_AFTER_SECONDS)}) from exc
        if stored is None:
            return None
        await s.rollback()
        if stored.request_hash != asked:
            raise HTTPException(
                409, {"message": "This Idempotency-Key was used for another request. Use a "
                                 "new one.", "reason": "idempotency_key_reused"})
        log.info("idempotency.replayed", route=self.owner.route, status=stored.status_code)
        return Replay(stored.status_code, stored.body)

    async def record(self, s: AsyncSession, *, status_code: int, body: object) -> None:
        """Keep the answer. Call it last in the transaction that did the work."""
        if self.owner is not None:
            await IdempotencyRepository(s).answer(
                self.owner, status_code=status_code, body=jsonable_encoder(body))


async def forget_old_answers(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory.begin() as s:
        return await IdempotencyRepository(s).purge(kept=KEPT)


def _hash(path: Mapping[str, object], request: BaseModel | None) -> str:
    """Of what was asked, not of how it was written: a value left out is its default. It also
    stays the same when a release gives the request a new field with a default."""
    body = None if request is None else request.model_dump(mode="json", exclude_defaults=True)
    asked = json.dumps({"path": dict(path), "body": body}, sort_keys=True, default=str)
    return hashlib.sha256(asked.encode()).hexdigest()
