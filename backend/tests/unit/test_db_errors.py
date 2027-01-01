import builtins

import asyncpg
import pytest
from sqlalchemy.exc import DBAPIError, TimeoutError

from fdi.infrastructure.db.errors import connection_failed


def _wrapped(orig: Exception, *, lost: bool = False) -> DBAPIError:
    return DBAPIError("COMMIT", {}, orig, connection_invalidated=lost)


@pytest.mark.parametrize("exc", [
    ConnectionRefusedError("refused"), ConnectionResetError("reset"), OSError("unreachable"),
    builtins.TimeoutError(), TimeoutError("pool"),
    asyncpg.ConnectionDoesNotExistError("closed in the middle of operation"),
    asyncpg.CannotConnectNowError("starting up"), asyncpg.TooManyConnectionsError("full"),
    asyncpg.IdleInTransactionSessionTimeoutError("stood idle"),
    _wrapped(Exception("closed"), lost=True), _wrapped(asyncpg.AdminShutdownError("bye")),
])
def test_a_connection_that_failed(exc: Exception) -> None:
    assert connection_failed(exc)


@pytest.mark.parametrize("exc", [
    ValueError("x"), asyncpg.UniqueViolationError("duplicate"), _wrapped(Exception("syntax")),
    _wrapped(asyncpg.UniqueViolationError("duplicate")),
])
def test_an_error_the_database_answered_with(exc: Exception) -> None:
    assert not connection_failed(exc)
