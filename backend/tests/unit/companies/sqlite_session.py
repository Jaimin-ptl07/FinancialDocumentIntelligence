"""An `AsyncSession` stand-in over in-memory SQLite, so the registry's rules
run against the repositories' real SQL without a container. It covers plain
SELECT / UPDATE / flush only: PostgreSQL's locks and `INSERT .. ON CONFLICT`
are the integration tests' to prove."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from fdi.infrastructure.db.base import Base
from fdi.modules.companies.models import Company, CompanyIdentifier, ReportLinkChange
from fdi.modules.documents.models import Document
from fdi.modules.identity.models import AppUser


@compiles(JSONB, "sqlite")  # type: ignore[no-untyped-call, untyped-decorator]
def _jsonb(element: object, compiler: object, **kw: object) -> str:
    return "JSON"


class AsyncOverSync:
    def __init__(self, session: Session) -> None:
        self.sync = session

    async def execute(self, *args: Any, **kw: Any) -> Any:
        return self.sync.execute(*args, **kw)

    async def scalar(self, *args: Any, **kw: Any) -> Any:
        return self.sync.scalar(*args, **kw)

    async def get(self, *args: Any, **kw: Any) -> Any:
        return self.sync.get(*args, **kw)

    async def flush(self) -> None:
        self.sync.flush()

    def add(self, row: object) -> None:
        self.sync.add(row)


@contextmanager
def sqlite_session() -> Iterator[AsyncOverSync]:
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def _functions(connection: Any, _: object) -> None:
        connection.create_function(
            "clock_timestamp", 0, lambda: datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S.%f"))
        connection.create_function("hashtextextended", 2, lambda text, seed: 0)
        connection.create_function("pg_advisory_xact_lock", 1, lambda key: None)
        connection.create_function("set_config", 3, lambda name, value, is_local: value)

    tables = [m.__table__ for m in (
        AppUser, Company, CompanyIdentifier, Document, ReportLinkChange)]
    Base.metadata.create_all(engine, tables=tables)  # type: ignore[arg-type]
    with Session(engine) as session:
        yield AsyncOverSync(session)
    engine.dispose()
