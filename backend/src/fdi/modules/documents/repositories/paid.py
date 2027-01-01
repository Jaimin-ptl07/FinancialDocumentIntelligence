"""The saved answers of paid calls (`PaidAnswerRepository`; E2 spec §6.1). The caller owns
the transaction."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import PaidAnswer


@dataclass(frozen=True)
class SavedAnswer:
    id: str
    answer: object


class PaidAnswerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def saved(self, doc_id: str, stage: str) -> dict[str, SavedAnswer]:
        """Every answer the Report has for this step, by request hash."""
        rows = await self._s.execute(
            select(PaidAnswer.request_hash, PaidAnswer.id, PaidAnswer.answer)
            .where(PaidAnswer.doc_id == doc_id, PaidAnswer.stage_name == stage))
        return {request_hash: SavedAnswer(id, answer) for request_hash, id, answer in rows}

    async def find(self, doc_id: str, stage: str, request_hash: str) -> SavedAnswer | None:
        row = (await self._s.execute(
            select(PaidAnswer.id, PaidAnswer.answer)
            .where(PaidAnswer.doc_id == doc_id, PaidAnswer.stage_name == stage,
                   PaidAnswer.request_hash == request_hash))).one_or_none()
        return SavedAnswer(*row) if row is not None else None

    async def add(
        self, answer_id: str, *, doc_id: str, stage: str, request_hash: str, answer: object
    ) -> bool:
        """False if the request has an answer already, which is kept."""
        return await self._s.scalar(
            insert(PaidAnswer)
            .values(id=answer_id, doc_id=doc_id, stage_name=stage, request_hash=request_hash,
                    answer=answer, created_at=func.clock_timestamp())
            .on_conflict_do_nothing(
                index_elements=["doc_id", "stage_name", "request_hash"])
            .returning(PaidAnswer.id)) is not None

    async def replace(self, old_id: str, *, answer_id: str, answer: object) -> bool:
        """Put an answer in the place of one that cannot be read any more. False if that
        is not there, as when this was committed before.

        `created_at` stays: the step has not got further by it (`gained_since`)."""
        return await self._s.scalar(
            update(PaidAnswer).where(PaidAnswer.id == old_id)
            .values(id=answer_id, answer=answer)
            .returning(PaidAnswer.id)
            .execution_options(synchronize_session=False)) is not None

    async def count(self, doc_id: str, stage: str) -> int:
        return await self._s.scalar(
            select(func.count()).select_from(PaidAnswer)
            .where(PaidAnswer.doc_id == doc_id, PaidAnswer.stage_name == stage)) or 0

    async def gained_since(self, doc_id: str, stage: str, since: datetime) -> bool:
        """Whether a request was answered for the first time after `since`."""
        return bool(await self._s.scalar(select(exists().where(
            PaidAnswer.doc_id == doc_id, PaidAnswer.stage_name == stage,
            PaidAnswer.created_at > since))))
