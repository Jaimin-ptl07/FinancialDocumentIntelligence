"""Telling what the database, or the way to it, did from a fault in what it was asked."""

import errno
import socket

import sqlalchemy.exc

# SQLSTATE classes and codes: connection exceptions, the server shutting down or
# starting up, no connection slot left, and a transaction ended for standing idle.
_CONNECTION_STATES = ("08", "57P", "53300", "25P03")


def connection_failed(exc: BaseException) -> bool:
    """The connection was refused, dropped or too slow to answer. If a commit was in
    progress, nobody knows whether it happened.

    The driver's own errors count too: SQLAlchemy does not wrap one raised while
    connecting."""
    if isinstance(exc, OSError | sqlalchemy.exc.TimeoutError):  # includes TimeoutError
        return True
    if isinstance(exc, sqlalchemy.exc.DBAPIError):
        return exc.connection_invalidated or connection_failed(exc.orig or Exception())
    return str(getattr(exc, "sqlstate", None) or "").startswith(_CONNECTION_STATES)


# Serialization failures and deadlocks (class 40), no memory, disk or connection left
# (class 53), a lock that did not come free in time, and a row that another transaction
# added first. The same work, started again, finds what was in its way gone.
_PASSING_STATES = ("40", "53", "55P03", "23505")


_NO_ROUTE = (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN, errno.ENETDOWN)


def unreachable(exc: BaseException) -> bool:
    """The other side could not be reached, whichever it is. Not every `OSError`: a file
    that is missing is one too."""
    if isinstance(exc, ConnectionError | TimeoutError | socket.gaierror):
        return True
    return isinstance(exc, OSError) and (
        exc.errno in _NO_ROUTE
        # asyncio, when a name has several addresses and none of them answered.
        or str(exc).startswith("Multiple exceptions: "))


def may_pass(exc: BaseException) -> bool:
    """A database error that says nothing against the work itself: the connection failed,
    or another transaction was in the way."""
    if isinstance(exc, sqlalchemy.exc.DBAPIError):
        return connection_failed(exc) or may_pass(exc.orig or Exception())
    if isinstance(exc, sqlalchemy.exc.TimeoutError):
        return True
    state = str(getattr(exc, "sqlstate", None) or "")
    return state.startswith(_PASSING_STATES) or bool(state) and connection_failed(exc)
