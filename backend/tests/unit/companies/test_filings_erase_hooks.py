"""R3.4: erasing a Report fans out through hooks other modules register at
boot, so companies (filings) names neither retrieval nor facts. The effects
keep today's order: the two artifact prefixes, then each hook's purge (the
vector delete) in registration order, then the Postgres row -- and, once the
caller has committed, each hook's after-commit step (the facts rebuild)."""

from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.companies import EraseContext, ReportEraseHook, ReportEraseHooks
from fdi.modules.companies.services import filings
from fdi.modules.companies.services.filings import after_erase, erase_report
from fdi.modules.documents.models import Document


class _Store:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def delete_prefix(self, prefix: str) -> None:
        self.log.append(f"prefix {prefix}")


def _hook(name: str, log: list[str], *, purge: bool = True,
          after: bool = True) -> ReportEraseHook:
    async def on_purge(ctx: EraseContext) -> None:
        log.append(f"{name}:purge {ctx.doc_id} {ctx.company_id}")

    async def on_after(ctx: EraseContext) -> None:
        log.append(f"{name}:after {ctx.doc_id} {ctx.company_id}")

    return ReportEraseHook(name=name, purge=on_purge if purge else None,
                           after_commit=on_after if after else None)


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def delete(self: object, doc_id: str) -> None:
        calls.append(f"row {doc_id}")

    monkeypatch.setattr(filings.DocumentRepository, "delete", delete)
    return calls


async def test_erase_runs_hooks_in_registration_order(log: list[str]) -> None:
    hooks = ReportEraseHooks()
    hooks.register(_hook("b", log, after=False))
    hooks.register(_hook("a", log, purge=False))
    hooks.register(_hook("c", log))
    session = cast(AsyncSession, object())
    store = cast(ArtifactStore, _Store(log))
    doc = Document(id="d1", company_id="c1")

    await erase_report(session, doc=doc, store=store, services={}, hooks=hooks)
    log.append("commit")
    await after_erase(session, doc_id="d1", store=store, company_id="c1",
                      services={}, hooks=hooks)

    assert log == [
        "prefix artifacts/d1/", "prefix extractions/d1/",
        "b:purge d1 c1", "c:purge d1 c1",
        "row d1",
        "commit",
        "a:after d1 c1", "c:after d1 c1",
    ]


async def test_erase_refuses_before_any_effect_when_no_hook_is_registered(
    log: list[str],
) -> None:
    """Today both effects always run; an empty registry (a process that never
    imported the composition root) must fail loudly, not erase half."""
    session = cast(AsyncSession, object())
    store = cast(ArtifactStore, _Store(log))
    with pytest.raises(RuntimeError, match="fdi.workers.composition"):
        await erase_report(session, doc=Document(id="d1"), store=store, services={},
                           hooks=ReportEraseHooks())
    with pytest.raises(RuntimeError, match="fdi.workers.composition"):
        await after_erase(session, doc_id="d1", store=store, company_id=None,
                          services={}, hooks=ReportEraseHooks())
    assert log == []


async def test_a_raising_purge_hook_aborts_before_the_row_is_deleted(
    log: list[str],
) -> None:
    """A hook's purge runs inside the caller's transaction: when it raises, the
    erase stops there -- no later hook purges and the Postgres row is never
    deleted, so the caller's rollback leaves the Report as it was."""

    async def boom(ctx: EraseContext) -> None:
        log.append(f"boom:purge {ctx.doc_id}")
        raise RuntimeError("vector delete failed")

    hooks = ReportEraseHooks()
    hooks.register(ReportEraseHook(name="boom", purge=boom))
    hooks.register(_hook("later", log))
    session = cast(AsyncSession, object())
    store = cast(ArtifactStore, _Store(log))

    with pytest.raises(RuntimeError, match="vector delete failed"):
        await erase_report(session, doc=Document(id="d1", company_id="c1"), store=store,
                           services={}, hooks=hooks)
    assert log == ["prefix artifacts/d1/", "prefix extractions/d1/", "boom:purge d1"]
    assert "row d1" not in log


def test_registry_rejects_a_duplicate_hook_name() -> None:
    hooks = ReportEraseHooks()
    hooks.register(ReportEraseHook(name="vectors"))
    with pytest.raises(ValueError, match="'vectors'"):
        hooks.register(ReportEraseHook(name="vectors"))


def test_boot_registers_vector_then_facts_hooks() -> None:
    import fdi.workers.composition  # noqa: F401 -- boot: registers the hooks
    from fdi.modules.facts.service import rebuild_after_erase
    from fdi.modules.retrieval.services.erase import delete_vectors

    registered = filings.ERASE_HOOKS.hooks()
    assert [h.name for h in registered] == ["vectors", "financial_facts"]
    vectors, facts = registered
    assert (vectors.purge, vectors.after_commit) == (delete_vectors, None)
    assert (facts.purge, facts.after_commit) == (None, rebuild_after_erase)


class _Vectors:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete_document(self, doc_id: str) -> None:
        self.deleted.append(doc_id)


async def test_the_vector_hook_deletes_the_reports_vectors_when_configured() -> None:
    from fdi.modules.retrieval.services.erase import delete_vectors

    vectors = _Vectors()
    session = cast(AsyncSession, object())
    store = cast(ArtifactStore, object())
    await delete_vectors(EraseContext(session=session, store=store, doc_id="d1",
                                      company_id="c1", services={"vector_store": vectors}))
    await delete_vectors(EraseContext(session=session, store=store, doc_id="d2",
                                      company_id="c1", services={"vector_store": None}))
    await delete_vectors(EraseContext(session=session, store=store, doc_id="d3",
                                      company_id="c1", services={}))
    assert vectors.deleted == ["d1"]


async def test_the_facts_hook_rebuilds_the_company_only_when_there_is_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fdi.modules.facts import service as financial_facts

    rebuilt: list[tuple[object, object, str]] = []

    async def rebuild_company(self: financial_facts.FinancialFactService,
                              company_id: str) -> int:
        rebuilt.append((self._s, self._store, company_id))
        return 0

    monkeypatch.setattr(financial_facts.FinancialFactService, "rebuild_company",
                        rebuild_company)
    session = cast(AsyncSession, object())
    store = cast(ArtifactStore, object())
    await financial_facts.rebuild_after_erase(EraseContext(
        session=session, store=store, doc_id="d1", company_id=None, services={}))
    await financial_facts.rebuild_after_erase(EraseContext(
        session=session, store=store, doc_id="d1", company_id="c1", services={}))
    assert rebuilt == [(session, store, "c1")]
