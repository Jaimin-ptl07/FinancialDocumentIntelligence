"""Engine/session factories, and the request-scoped session dependency.

NEVER build an engine at module import. fork() copies the object graph but not
the threads driving it, so an inherited pool hands two interpreters the same
socket and corrupts silently. Celery tasks build an engine inside their
asyncio.run() coroutine and dispose it in `finally`; FastAPI builds one in
lifespan. Both own it for exactly as long as their event loop lives.

`SessionDep` / `SessionFactoryDep` open requests off the factory lifespan
put on `app.state` (moved here from `fdi.api.deps`, ruling R3.7: every
module's routers need them, so they sit below the modules).
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def make_engine(url: str, *, echo: bool = False) -> AsyncEngine:
    return create_async_engine(url, echo=echo, pool_pre_ping=True)


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory = request.app.state.session_factory
    async with factory() as session:
        yield session


def get_session_factory(request: Request) -> "async_sessionmaker[AsyncSession]":
    """The same factory `get_session` opens requests off of, exposed directly.

    `run_evaluation` needs a `session_factory` rather than a single session
    because it opens its own `async with session_factory()` block to scope
    the eval-run's commit -- a route-scoped `SessionDep` would tie that
    transaction to the request's lifetime instead.
    """
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    return factory


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SessionFactoryDep = Annotated["async_sessionmaker[AsyncSession]", Depends(get_session_factory)]
