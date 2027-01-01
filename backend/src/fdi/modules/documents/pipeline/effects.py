"""Effect steps: stages whose work is a change in Postgres, such as filing a Report under
its Company or storing its Financial facts (E2 spec §4.2). Their artifact is only a
receipt. What sets them apart:

- They always run. Another step may have changed what they write since the same inputs
  were last used, so a stored receipt is never taken for the work.
- They cost nothing. So one that is asked for starts at once, on the inputs there are, and
  runs again when those are made again. It never has an input made again itself.
- A repeat is harmless. The change commits before the step is recorded as done, and a
  worker may be lost between the two.

The other stages may not depend on one: a Report processed before it existed has none."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.pipeline.stage import StageContext

LeaseCheck = Callable[[AsyncSession], Awaitable[None]]


async def _no_lease(s: AsyncSession) -> None: ...


@dataclass(frozen=True)
class EffectAccess:
    """What an effect step is given besides its inputs.

    `check_lease` raises `LeaseLost` unless the step is still this worker's. Call it in the
    transaction that writes, once that holds the Report's lock: whoever takes a step away
    from its worker, or starts the next attempt, needs the same lock, so until the commit
    no newer result can appear that this one would overwrite."""

    session_factory: async_sessionmaker[AsyncSession]
    store: ArtifactStore
    check_lease: LeaseCheck = _no_lease

    def as_services(self) -> dict[str, object]:
        return {"session_factory": self.session_factory, "store": self.store,
                "check_lease": self.check_lease}


def effect_access(ctx: StageContext) -> EffectAccess:
    services = ctx.services
    return EffectAccess(
        cast("async_sessionmaker[AsyncSession]", services["session_factory"]),
        cast(ArtifactStore, services["store"]),
        cast(LeaseCheck, services.get("check_lease", _no_lease)))


def is_effect(stage: object) -> bool:
    return bool(getattr(stage, "effect", False))


def reuses_result(stage: object) -> bool:
    """Whether a stored result of the same inputs stands for the work. Not if that is a
    change in another store or table, which a run with other inputs may have replaced."""
    return bool(getattr(stage, "reuses_result", True))


def stage_gaps(stage: object, body: object) -> Mapping[str, object] | None:
    """What `body` says is missing although the step is done, for a stage that can tell."""
    find = getattr(stage, "gaps", None)
    return cast("Mapping[str, object] | None", find(body)) if callable(find) else None
