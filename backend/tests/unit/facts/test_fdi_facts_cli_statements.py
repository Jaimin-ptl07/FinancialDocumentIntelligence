"""`fdi-facts` runs its SQL through repositories, with the statements it always ran.

`backfill` lists the Report versions filed under a Company through documents'
`DocumentRepository.filed_document_ids`; `rebuild` drops facts' projection
through facts' `drop_projection`, deleting the four tables in the same order."""

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from fdi.modules.documents import DocumentRepository
from fdi.modules.documents.models import Document
from fdi.modules.facts.models import (
    FinancialFactRow,
    FinancialObservationRow,
    FinancialProjection,
    FinancialValidationRow,
)
from fdi.modules.facts.repository import drop_projection


def _sql(stmt: Any) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


class _Result:
    def scalars(self) -> list[str]:
        return ["d1", "d2"]


class _Session:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, stmt: Any) -> _Result:
        self.statements.append(_sql(stmt))
        return _Result()


async def test_filed_document_ids_runs_the_backfill_listing() -> None:
    session = _Session()
    ids = await DocumentRepository(session).filed_document_ids()  # type: ignore[arg-type]
    assert ids == ["d1", "d2"]
    assert session.statements == [_sql(
        sa.select(Document.id).where(Document.company_id.is_not(None))
        .order_by(Document.created_at, Document.id)
    )]


async def test_drop_projection_deletes_the_four_tables_in_order() -> None:
    session = _Session()
    await drop_projection(session)  # type: ignore[arg-type]
    assert session.statements == [
        _sql(sa.delete(model)) for model in (
            FinancialFactRow, FinancialValidationRow, FinancialObservationRow,
            FinancialProjection)
    ]
