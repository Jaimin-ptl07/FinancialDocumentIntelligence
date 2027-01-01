"""R3.4: erasing a Report fans out through hooks other modules register at
boot, so companies (filings) names neither retrieval nor facts. The order: MinIO is
asked whether it answers, then each hook's purge (the vector delete) in registration
order, then the Report's lock, each hook's lock and the Postgres row -- and, once the
caller has committed, the files, and each hook's after-commit step (late vectors, the
facts rebuild). What cost money to make is not deleted before the commit."""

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

    async def has_any(self, prefix: str) -> bool:
        self.log.append(f"look {prefix}")
        return True

    async def delete_prefix(self, prefix: str) -> None:
        self.log.append(f"prefix {prefix}")


class _Session:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def commit(self) -> None:
        self.log.append("commit")

    async def rollback(self) -> None:
        self.log.append("rollback")


def _hook(name: str, log: list[str], *, purge: bool = True,
          after: bool = True) -> ReportEraseHook:
    async def on_purge(ctx: EraseContext) -> None:
        log.append(f"{name}:purge {ctx.doc_id} {ctx.company_id}")

    async def on_after(ctx: EraseContext) -> None:
        log.append(f"{name}:after {ctx.doc_id} {ctx.company_id}")

    async def on_lock(ctx: EraseContext) -> None:
        log.append(f"{name}:lock {ctx.doc_id} {ctx.company_id}")

    return ReportEraseHook(name=name, purge=on_purge if purge else None,
                           lock=on_lock if after else None,
                           after_commit=on_after if after else None)


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def delete(self: object, doc_id: str) -> None:
        calls.append(f"row {doc_id}")

    async def lock(self: object, doc_id: str) -> None:
        calls.append(f"lock {doc_id}")

    async def delete_source(s: object, store: object, checksum: str) -> None:
        calls.append(f"source {checksum}")

    monkeypatch.setattr(filings.DocumentRepository, "delete", delete)
    monkeypatch.setattr(filings.DocumentRepository, "lock_for_deletion", lock)
    monkeypatch.setattr(filings, "delete_source", delete_source)
    return calls


async def test_erase_runs_hooks_in_registration_order(log: list[str]) -> None:
    hooks = ReportEraseHooks()
    hooks.register(_hook("b", log, after=False))
    hooks.register(_hook("a", log, purge=False))
    hooks.register(_hook("c", log))
    session = cast(AsyncSession, _Session(log))
    store = cast(ArtifactStore, _Store(log))
    doc = Document(id="d1", company_id="c1")

    await erase_report(session, doc=doc, store=store, services={}, hooks=hooks)
    await session.commit()
    await after_erase(session, doc_id="d1", store=store, company_id="c1", checksum="abc",
                      services={}, hooks=hooks)

    assert log == [
        "look artifacts/d1/",
        "b:purge d1 c1", "c:purge d1 c1",
        "lock d1", "a:lock d1 c1", "c:lock d1 c1",
        "row d1",
        "commit",
        "prefix artifacts/d1/", "prefix extractions/d1/", "source abc", "commit",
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
                          checksum=None, services={}, hooks=ReportEraseHooks())
    assert log == []


async def test_files_that_cannot_be_deleted_do_not_fail_a_deletion_that_is_done(
    log: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_: object) -> None:
        raise ConnectionRefusedError("no MinIO")

    monkeypatch.setattr(filings, "delete_source", down)
    hooks = ReportEraseHooks()
    hooks.register(_hook("a", log))
    await after_erase(cast(AsyncSession, _Session(log)), doc_id="d1",
                      store=cast(ArtifactStore, _Store(log)), company_id="c1", checksum="abc",
                      services={}, hooks=hooks)
    assert log == ["prefix artifacts/d1/", "prefix extractions/d1/", "rollback",
                   "a:after d1 c1"]


async def test_a_deletion_is_refused_while_minio_is_away(log: list[str]) -> None:
    """Before any effect: the files could not be deleted after the commit."""
    class _Down(_Store):
        async def has_any(self, prefix: str) -> bool:
            raise ConnectionRefusedError("no MinIO")

    hooks = ReportEraseHooks()
    hooks.register(_hook("a", log))
    with pytest.raises(ConnectionRefusedError):
        await erase_report(cast(AsyncSession, object()), doc=Document(id="d1", company_id="c1"),
                           store=cast(ArtifactStore, _Down(log)), services={}, hooks=hooks)
    assert log == []


async def test_a_raising_purge_hook_aborts_before_the_row_is_deleted(
    log: list[str],
) -> None:
    """A hook's purge runs inside the caller's transaction: when it raises, the
    erase stops there -- no later hook purges and the Postgres row is never
    deleted, so the caller's rollback leaves the Report as it was. Its stored results
    are all there: to make them again would pay for OCR."""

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
    assert log == ["look artifacts/d1/", "boom:purge d1"]


def test_registry_rejects_a_duplicate_hook_name() -> None:
    hooks = ReportEraseHooks()
    hooks.register(ReportEraseHook(name="vectors"))
    with pytest.raises(ValueError, match="'vectors'"):
        hooks.register(ReportEraseHook(name="vectors"))


def test_boot_registers_vector_then_facts_hooks() -> None:
    import fdi.workers.composition  # noqa: F401 -- boot: registers the hooks
    from fdi.modules.facts.service import lock_before_erase, rebuild_after_erase
    from fdi.modules.retrieval.services.erase import delete_late_vectors, delete_vectors

    registered = filings.ERASE_HOOKS.hooks()
    assert [h.name for h in registered] == ["vectors", "financial_facts"]
    vectors, facts = registered
    assert (vectors.purge, vectors.lock, vectors.after_commit) == (
        delete_vectors, None, delete_late_vectors)
    assert (facts.purge, facts.lock, facts.after_commit) == (
        None, lock_before_erase, rebuild_after_erase)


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


async def test_late_vectors_that_cannot_be_deleted_do_not_fail_the_deletion() -> None:
    from fdi.modules.retrieval.services.erase import delete_late_vectors, delete_vectors

    class _Down:
        def delete_document(self, doc_id: str) -> None:
            raise ConnectionRefusedError("no Milvus")

    ctx = EraseContext(session=cast(AsyncSession, object()), store=cast(ArtifactStore, object()),
                       doc_id="d1", company_id="c1", services={"vector_store": _Down()})
    with pytest.raises(ConnectionRefusedError):
        await delete_vectors(ctx)
    await delete_late_vectors(ctx)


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
