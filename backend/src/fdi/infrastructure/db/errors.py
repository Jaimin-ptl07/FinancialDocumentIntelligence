"""Telling a database that could not be reached from one that answered with an error."""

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
