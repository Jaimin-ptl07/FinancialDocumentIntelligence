"""A process that freezes keeps its connection, and with it the locks of its transaction."""

import pytest
from sqlalchemy.dialects import postgresql

from fdi.infrastructure.db import bounded
from fdi.infrastructure.db.bounded import IDLE_LIMIT, BoundedTransactions
from fdi.modules.documents import RegistryRepository


class _Session:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def execute(self, query) -> None:  # type: ignore[no-untyped-def]
        self.sent.append(str(query.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})))

    async def scalar(self, query) -> bool:  # type: ignore[no-untyped-def]
        await self.execute(query)
        return True


@pytest.mark.parametrize("take", ["lock_document", "try_lock_document"])
async def test_whoever_holds_a_reports_lock_may_not_stand_idle_for_long(take: str) -> None:
    s = _Session()
    await getattr(RegistryRepository(s), take)("doc")  # type: ignore[arg-type]
    limit = f"set_config('idle_in_transaction_session_timeout', '{IDLE_LIMIT}', true)"
    assert limit in " ".join(s.sent)


async def test_nor_may_a_renewal_which_holds_the_steps_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: dict[str, object] = {}

    async def connect(*_: object, **options: object) -> None:
        asked.update(options)
        raise ConnectionRefusedError

    monkeypatch.setattr(bounded.asyncpg, "connect", connect)
    transactions = BoundedTransactions("postgresql+asyncpg://u:p@nowhere/d")

    async def nothing(s) -> None:  # type: ignore[no-untyped-def]
        await s.connection()

    with pytest.raises(ConnectionRefusedError):
        await transactions.run(nothing, seconds=5)
    await transactions.close()
    assert asked["server_settings"] == {"idle_in_transaction_session_timeout": IDLE_LIMIT}
