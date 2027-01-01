"""The Report-erase hook types (R3.4): what another module registers to take
part in erasing a Report, and the registry of them. A leaf module -- it names
no other part of companies -- so a module registering a hook (retrieval's
vector delete, facts' rebuild) loads only this, not the company registry.
The process's registry (`ERASE_HOOKS`, `register_erase_hook`) and the erase
itself (`erase_report`, `after_erase`) are `fdi.modules.companies.services.filings`'.

Not in `domain/`: the context carries the caller's `AsyncSession` and
`ArtifactStore`, which the domain-purity contract keeps out of `domain`."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore


@dataclass(frozen=True)
class EraseContext:
    """What an erase hook is given: the caller's session and artifact store,
    the erased Report and its Company (None when it had none), and the
    request's clients keyed by name (`"vector_store"`; a value may be None
    when that backend is unconfigured)."""

    session: AsyncSession
    store: ArtifactStore
    doc_id: str
    company_id: str | None
    services: Mapping[str, object]


@dataclass(frozen=True)
class ReportEraseHook:
    """Another module's part of erasing a Report. `purge` runs inside the
    caller's transaction, before the Postgres row is deleted, and may only
    remove what is free to make again, as the deletion can still fail;
    `lock` then takes the locks that deleting the module's rows needs, once
    the Report's own is held; `after_commit` runs once the caller has
    committed the deletion."""

    name: str
    purge: Callable[[EraseContext], Awaitable[None]] | None = None
    lock: Callable[[EraseContext], Awaitable[None]] | None = None
    after_commit: Callable[[EraseContext], Awaitable[None]] | None = None


class ReportEraseHooks:
    """The erase hooks, run in registration order."""

    def __init__(self) -> None:
        self._hooks: dict[str, ReportEraseHook] = {}

    def register(self, hook: ReportEraseHook) -> None:
        if hook.name in self._hooks:
            raise ValueError(f"erase hook {hook.name!r} is already registered")
        self._hooks[hook.name] = hook

    def hooks(self) -> tuple[ReportEraseHook, ...]:
        return tuple(self._hooks.values())
