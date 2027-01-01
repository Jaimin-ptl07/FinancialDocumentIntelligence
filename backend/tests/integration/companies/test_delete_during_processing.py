"""A Report is deleted while it is processed (E2 spec §4.1, §6.3, §10 F20): only its
Processing run is left, closed, with its cost and its file name, and what was spent stays
in the totals. On Postgres and MinIO, with the erase hooks the app registers."""

import asyncio
import threading
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa

import fdi.workers.composition  # noqa: F401 -- registers the erase hooks
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.modules.companies.services.filings import after_erase, erase_report
from fdi.modules.documents import (
    DocumentRepository,
    RegistryRepository,
    StageContext,
    delete_source,
    document_key,
    intake_document,
)
from fdi.modules.documents.models import (
    Document,
    OcrOperation,
    PaidAnswer,
    ProcessingRun,
    StageRun,
)
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.paid import PaidAnswerRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.facts import FinancialFactService
from fdi.modules.facts.models import FinancialFactRow
from fdi.modules.retrieval.infrastructure.postgres_graph import PostgresGraphStore
from fdi.modules.retrieval.models import GraphNodeRow
from fdi.modules.retrieval.ports.vector import FakeVectorStore
from fdi.modules.retrieval.stages.index import IndexStage
from fdi.modules.usage import UsagePrices, UsageRepository
from fdi.modules.usage.models import LlmUsageEvent, OcrUsageEvent
from fdi.shared.llm.pricing import LlmCallUsage
from tests.integration.documents.test_leased_steps import META, Report, Stage
from tests.integration.documents.test_ocr_operations import ESTIMATE, Scanned
from tests.integration.documents.test_step_retries import _nothing_left_open  # noqa: F401
from tests.integration.financial_fixtures import SCHEMA, ReportSpec, Row, seed_company
from tests.unit.documents.test_ocr_operations import Killed, raising

pytestmark = pytest.mark.integration

PRICES = UsagePrices(2.5, 10.0)
CALL = LlmCallUsage(model="m", input_tokens=7, output_tokens=3, duration_ms=1)


class Made(Stage):
    """A stage that makes `body`."""

    def __init__(self, name: str, body: object, *deps: str) -> None:
        super().__init__(name, *deps)
        self.body = body

    async def run(self, ctx: StageContext) -> object:
        await super().run(ctx)
        return self.body


class Index(IndexStage):
    """The real stage. `before` runs as it starts."""

    before: Callable[[], Awaitable[None]] | None = None

    async def run(self, ctx: StageContext) -> object:
        if self.before is not None:
            await self.before()
        return await super().run(ctx)


class Vectors(FakeVectorStore):
    """`before_upsert` runs first whenever entries are written."""

    before_upsert: Callable[[], None] | None = None

    def upsert(self, items: list[Mapping[str, object]]) -> dict[str, object]:
        if self.before_upsert is not None:
            self.before_upsert()
        return super().upsert(items)


class LateStore:
    """The real store, but `before_put` runs first whenever a result is stored."""

    def __init__(self, store: Any, before_put: Callable[[], Awaitable[None]]) -> None:
        self._store, self._before_put = store, before_put
        self.put: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)

    async def put_json(self, key: str, body: object) -> Any:
        await self._before_put()
        self.put.append(key)
        return await self._store.put_json(key, body)


class Searchable(Report):
    """embedding, chunks, basis -> index, which is the real stage. Uploaded."""

    def __init__(self, session_factory: Any, store: Any, database_url: str) -> None:
        super().__init__(session_factory, store, database_url)
        self.pdf = b"%PDF-1.4 " + uuid.uuid4().bytes
        self.vectors = Vectors()
        self.index = Index()
        self.stages = {s.name: s for s in (
            Made("chunks", {"chunks": [{"chunk_id": "s0", "text": "text of the Report"}]}),
            Made("embedding", {"chunks": [
                {"chunk_id": "s0", "heading": None, "vector": [1.0, 0.0]}]}, "chunks"),
            Made("basis", {"schema_version": 1, "regions": [], "default_basis": "unknown"},
                 "chunks"))}
        self.registry = StageRegistry()
        for stage in (*self.stages.values(), self.index):
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())
        self.checksum = ""

    async def upload(self) -> Document:
        return await intake_document(
            pdf=self.pdf, filename="report.pdf", doc_key=f"k-{uuid.uuid4()}",
            content_type="application/pdf", session_factory=self.sf, store=self.store)

    async def create(self) -> "Searchable":
        document = await self.upload()
        assert document.checksum is not None
        self.id, self.checksum = document.id, document.checksum
        return self

    async def deliver(self, stage: str, *, store: Any = None, **_: Any) -> tuple[str, ...]:
        step = (await self.steps(stage))[-1]
        return await asyncio.wait_for(run_step(
            step.id, session_factory=self.sf, store=store or self.store,
            registry=self.registry, resolver=self.resolver,
            services={"vector_store": self.vectors}, database_url=self.database_url,
            lease_seconds=120), timeout=90)

    async def up_to(self, stage: str) -> ProcessingRun:
        """Every step before `stage` is done, and INR 3 of charges are counted."""
        await self.request("chunks")
        for name in ("chunks", "embedding", "basis", "index"):
            if name == stage:
                break
            await self.deliver(name)
        run = await self.run()
        async with self.sf() as s:
            await StepRepository(s).add_cost(run.id, Decimal(3))
            await s.commit()
        return await self.run()

    async def has_pdf(self) -> bool:
        return bool(await self.store.exists(document_key(self.checksum)))


@pytest.fixture
async def report(session_factory, store, postgres_url) -> Searchable:
    return await Searchable(session_factory, store, postgres_url).create()


async def erase(report: Any, *, before_commit: Callable[[], Awaitable[None]] | None = None,
                after_commit: Callable[[], Awaitable[None]] | None = None) -> None:
    """As both routes do."""
    await erase_with(report.sf, report, before_commit=before_commit, after_commit=after_commit)


def erase_from_elsewhere(report: Searchable) -> None:
    """`erase` in the middle of a call that is not async: on a thread, with a loop and
    connections of its own, as another process has."""
    failed: list[BaseException] = []

    async def deletion() -> None:
        engine = make_engine(report.database_url)
        try:
            await erase_with(make_session_factory(engine), report)
        finally:
            await engine.dispose()

    def run() -> None:
        try:
            asyncio.run(asyncio.wait_for(deletion(), 60))
        except BaseException as exc:  # noqa: BLE001 -- raised again in the caller's thread
            failed.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if failed:
        raise failed[0]


async def erase_with(
    session_factory: Any, report: Any, *,
    before_commit: Callable[[], Awaitable[None]] | None = None,
    after_commit: Callable[[], Awaitable[None]] | None = None,
) -> None:
    services: Mapping[str, object] = {"vector_store": getattr(report, "vectors", None)}
    async with session_factory() as s:
        doc = await DocumentRepository(s).get(report.id)
        assert doc is not None
        company_id, checksum = doc.company_id, doc.checksum
        await erase_report(s, doc=doc, store=report.store, services=services)
        if before_commit is not None:
            await before_commit()
        await s.commit()
        if after_commit is not None:
            await after_commit()
        await after_erase(s, doc_id=report.id, store=report.store, company_id=company_id,
                          checksum=checksum, services=services)


async def assert_only_the_run_is_left(report: Searchable, run: ProcessingRun) -> None:
    async with report.sf() as s:
        for model, column in ((Document, Document.id), (StageRun, StageRun.doc_id),
                              (PaidAnswer, PaidAnswer.doc_id),
                              (OcrOperation, OcrOperation.doc_id),
                              (ProcessingRun, ProcessingRun.doc_id)):
            left = await s.scalar(
                sa.select(sa.func.count()).select_from(model).where(column == report.id))
            assert left == 0, model.__tablename__
        kept = await s.get(ProcessingRun, run.id)
    assert kept is not None
    assert (kept.outcome, kept.filename, kept.cost_inr) == (
        "cancelled", "report.pdf", run.cost_inr)
    assert kept.finished_at is not None and kept.cost_inr >= 3
    assert await report.stored() == []
    assert report.vectors.count() == 0
    assert not await report.has_pdf()


async def waiting_for_a_lock(session_factory: Any, query: str) -> None:
    """Until a query with this text waits for a lock."""
    async with asyncio.timeout(30):
        while True:
            async with session_factory() as s:
                if await s.scalar(sa.text(
                        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                        "AND datname = current_database() AND pid <> pg_backend_pid() "
                        "AND query LIKE '%' || CAST(:query AS text) || '%'"), {"query": query}):
                    return
            await asyncio.sleep(0.05)


# --- a step is running ----------------------------------------------------------------------


@pytest.mark.parametrize("fails", [False, True])
async def test_deleting_during_a_step_leaves_only_the_run(
    report: Searchable, fails: bool
) -> None:
    run = await report.up_to("embedding")
    async with report.sf() as s:
        await PaidAnswerRepository(s).add(
            str(uuid.uuid4()), doc_id=report.id, stage="semantic", request_hash="h",
            answer={"section_type": "NOTES"})
        await s.commit()

    async def deleted_meanwhile() -> None:
        await erase(report)
        if fails:
            raise ConnectionRefusedError("and it fails too")

    report.stages["embedding"].during = deleted_meanwhile
    assert await report.deliver("embedding") == ()
    assert report.stages["embedding"].calls == 1
    await assert_only_the_run_is_left(report, run)


async def test_a_result_stored_after_the_deletion_is_removed(report: Searchable) -> None:
    run = await report.up_to("embedding")
    late = LateStore(report.store, lambda: erase(report))
    assert await report.deliver("embedding", store=late) == ()
    assert len(late.put) == 1, "the result was stored after the deletion"
    await assert_only_the_run_is_left(report, run)


async def test_entries_written_after_the_deletion_are_removed(report: Searchable) -> None:
    """The stage has read its inputs and checked its lease: the deletion comes between
    that and the write."""
    run = await report.up_to("index")
    held_before: list[int] = []

    def deleted_meanwhile() -> None:
        erase_from_elsewhere(report)
        held_before.append(report.vectors.count())

    report.vectors.before_upsert = deleted_meanwhile
    assert await report.deliver("index") == ()
    assert held_before == [0] and report.vectors.calls == 1, (
        "the entries were written after the deletion")
    await assert_only_the_run_is_left(report, run)


async def test_what_is_stored_before_the_deletion_commits_is_removed(
    report: Searchable
) -> None:
    """Its step finished just before the deletion took the lock, and removes nothing."""
    run = await report.up_to("index")

    async def just_in_time() -> None:
        await report.store.put_json(f"artifacts/{report.id}/index/v4/x.json", {})
        report.vectors.upsert([
            {"id": f"{report.id}:s0", "vector": [1.0], "metadata": {"doc_id": report.id}}])

    await erase(report, before_commit=just_in_time)
    await assert_only_the_run_is_left(report, run)


async def test_a_deletion_that_cannot_be_done_loses_nothing_paid_for(
    report: Searchable
) -> None:
    """Milvus is away, MinIO is away, or the commit fails: the Report stays, with every
    stored result and its PDF."""
    run = await report.up_to("index")
    stored = await report.stored()
    assert len(stored) == 3

    async def still_there() -> None:
        assert await report.stored() == stored and await report.has_pdf()
        async with report.sf() as s:
            assert await DocumentRepository(s).get(report.id) is not None
        assert (await report.run()).finished_at is None

    def down(*_: object, **__: object) -> Any:
        raise ConnectionRefusedError("away")

    async def fails() -> None:
        raise RuntimeError("the commit fails")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(report.vectors, "delete_document", down)
        with pytest.raises(ConnectionRefusedError):
            await erase(report)
    await still_there()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(report.store._client, "list_objects", down)
        with pytest.raises(ConnectionRefusedError):
            await erase(report)
    await still_there()
    with pytest.raises(RuntimeError, match="the commit fails"):
        await erase(report, before_commit=fails)
    await still_there()

    await report.store.put_json(f"extractions/{report.id}/v2/x.json", {})
    await erase(report)
    await assert_only_the_run_is_left(report, run)
    assert not await report.store.has_any(f"extractions/{report.id}/")


async def test_a_lost_lease_alone_removes_nothing(report: Searchable) -> None:
    """The step is another worker's. The Report, its files and its entries stay."""
    await report.up_to("index")
    await report.deliver("index")
    stored = await report.stored()
    await report.request("index")

    async def lose_it() -> None:
        await report.set_step("index", lease_token="another worker")

    report.index.before = lose_it
    assert await report.deliver("index") == ()
    assert await report.stored() == stored and report.vectors.count() == 1
    assert await report.has_pdf()


# --- search after a new split ------------------------------------------------------------


async def test_search_follows_the_chunks_back_and_forth(report: Searchable) -> None:
    """The third split is the first again: its receipt is stored, but its entries were
    removed with the second."""
    await report.up_to("")

    def split(*chunks: str) -> None:
        for name, rest in (("chunks", {"text": "t"}), ("embedding", {
                "heading": None, "vector": [1.0, 0.0]})):
            stage = report.stages[name]
            assert isinstance(stage, Made)
            stage.body = {"chunks": [{"chunk_id": c, **rest} for c in chunks]}

    def found() -> set[object]:
        return {hit["id"] for hit in report.vectors.search([1.0, 0.0], k=9)}

    assert found() == {f"{report.id}:s0"}
    for version, chunks in ((2, ("s1", "s2")), (3, ("s0",))):
        split(*chunks)
        for name in ("chunks", "embedding"):
            report.stages[name].version = version  # type: ignore[misc]
        await report.request("chunks")
        await report.drain()
        assert found() == {f"{report.id}:{c}" for c in chunks}


# --- the PDF --------------------------------------------------------------------------------


async def test_the_same_pdf_uploaded_again_loses_nothing(report: Searchable) -> None:
    """Uploaded between the commit and the clean-up of the first Report."""
    first, uploaded = report.id, []

    async def again() -> None:
        document = await report.upload()
        uploaded.append(document.id)
        await report.store.put_json(f"artifacts/{document.id}/a/v1/x.json", {})
        report.vectors.upsert([{"id": f"{document.id}:s0", "vector": [1.0],
                                "metadata": {"doc_id": document.id}}])

    await erase(report, after_commit=again)
    assert uploaded != [first]
    assert await report.has_pdf() and report.vectors.count() == 1
    assert await report.store.exists(f"artifacts/{uploaded[0]}/a/v1/x.json")


async def test_an_upload_waits_while_the_same_pdf_is_deleted(report: Searchable) -> None:
    async with report.sf() as s:
        await DocumentRepository(s).delete(report.id)
        await s.commit()
    async with report.sf() as deleting:
        await delete_source(deleting, report.store, report.checksum)
        assert not await report.has_pdf()
        upload = asyncio.create_task(report.upload())
        await waiting_for_a_lock(report.sf, "pg_advisory_xact_lock")
        await deleting.commit()
    document = await asyncio.wait_for(upload, 30)
    assert document.checksum == report.checksum
    assert await report.has_pdf()


async def test_two_uploads_of_one_pdf_at_once_are_one_report(report: Searchable) -> None:
    report.pdf = b"%PDF-1.4 " + uuid.uuid4().bytes
    uploads = await asyncio.gather(*(report.upload() for _ in range(4)))
    assert len({document.id for document in uploads}) == 1


# --- what was spent -------------------------------------------------------------------------


async def test_the_totals_do_not_shrink(report: Searchable) -> None:
    """A Report in the cost views, by document no more once it is deleted."""
    await report.up_to("embedding")
    [step] = await report.steps("chunks")
    ocr_id, llm_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with report.sf() as s:
        await RegistryRepository(s).record_ocr_usage(
            ocr_id, doc_id=report.id, stage_run_id=step.id, correlation_id="corr",
            page_count=5, azure_model="prebuilt-layout", duration_ms=1)
        await UsageRepository(s).record_llm_usage(
            llm_id, doc_id=report.id, stage_run_id=None, source="extract_document",
            correlation_id="corr", model="m", input_tokens=7, output_tokens=3, duration_ms=1)
        await s.commit()

    async def views() -> tuple[dict[str, Any], dict[str, tuple[int, int]]]:
        async with report.sf() as s:
            costs = RegistryRepository(s)
            totals = await costs.corpus_cost_totals(prices=PRICES)
            by_source = await costs.corpus_cost_by_source(prices=PRICES)
        return dict(totals), {
            r["source"]: (r["page_count"], r["input_tokens"]) for r in by_source}

    totals, by_source = await views()
    await erase(report)
    after, by_source_after = await views()
    assert after == pytest.approx(totals) and by_source_after == by_source
    async with report.sf() as s:
        ocr = await s.get(OcrUsageEvent, ocr_id)
        llm = await s.get(LlmUsageEvent, llm_id)
        by_document = await RegistryRepository(s).corpus_cost_by_document(prices=PRICES)
    assert ocr is not None and llm is not None
    assert (ocr.doc_id, ocr.stage_run_id, llm.doc_id) == (None, None, None)
    assert (ocr.page_count, ocr.correlation_id, llm.input_tokens) == (5, "corr", 7)
    assert {report.id, None, "None"}.isdisjoint(r["doc_id"] for r in by_document)


async def test_what_the_stages_cost_stays_theirs(report: Searchable) -> None:
    """`chunks` of this test reports its call as one of `semantic`, which it is recorded
    under once the step is gone."""
    async def of(stage: str) -> int:
        async with report.sf() as s:
            totals = await RegistryRepository(s).stage_cost_totals(prices=PRICES)
        return totals[stage]["llm_input_tokens"] if stage in totals else 0

    chunks, semantic = await of("chunks"), await of("semantic")
    await report.up_to("embedding")
    assert (await of("chunks"), await of("semantic")) == (chunks + 1, semantic)
    await erase(report)
    assert (await of("chunks"), await of("semantic")) == (chunks, semantic + 1)


async def test_a_pdf_azure_may_still_read_is_charged_before_it_is_forgotten(
    session_factory, store, postgres_url
) -> None:
    report = await Scanned(session_factory, store, postgres_url).create()
    await report.request("ocr")
    report.azure.on_collect = raising(Killed())
    await report.killed()
    run, [operation] = await report.run(), await report.operations()
    assert (operation.state, run.cost_inr) == ("accepted", 0)

    await erase(report)

    assert await report.operations() == []
    async with report.sf() as s:
        kept = await s.get(ProcessingRun, run.id)
        charge = await s.get(OcrUsageEvent, operation.id)
    assert kept is not None and charge is not None
    assert (kept.outcome, kept.filename, kept.cost_inr) == ("cancelled", "r.pdf", ESTIMATE)
    assert (charge.doc_id, charge.page_count, charge.uncertain) == (None, ESTIMATE, True)


# --- other writers ----------------------------------------------------------------------------


async def record_call(report: Any, s: Any) -> str:
    """As an extraction does, which is no step and does not take the Report's lock."""
    event_id = str(uuid.uuid4())
    await RegistryRepository(s).record_llm_call(
        event_id, usage=CALL, meta=META, source="extract_document", doc_id=report.id)
    return event_id


async def test_a_call_recorded_during_the_deletion_is_kept_without_the_report(
    report: Searchable
) -> None:
    async def record() -> str:
        async with report.sf() as s:
            event_id = await record_call(report, s)
            await s.commit()
            return event_id

    async with report.sf() as deleting:
        await DocumentRepository(deleting).delete(report.id)
        recording = asyncio.create_task(record())
        await waiting_for_a_lock(report.sf, "FOR KEY SHARE")
        await deleting.commit()
    event_id = await asyncio.wait_for(recording, 30)
    async with report.sf() as s:
        event = await s.get(LlmUsageEvent, event_id)
    assert event is not None and (event.doc_id, event.input_tokens) == (None, 7)


async def test_the_deletion_waits_for_a_call_that_is_being_recorded(
    report: Searchable
) -> None:
    async with report.sf() as recording:
        event_id = await record_call(report, recording)
        await recording.flush()
        deletion = asyncio.create_task(erase(report))
        await waiting_for_a_lock(report.sf, "FOR UPDATE")
        await recording.commit()
    await asyncio.wait_for(deletion, 30)
    async with report.sf() as s:
        event = await s.get(LlmUsageEvent, event_id)
        assert await DocumentRepository(s).get(report.id) is None
    assert event is not None and event.doc_id is None


class Filed:
    """What `erase` needs of a Report."""

    def __init__(self, session_factory: Any, store: Any, doc_id: str) -> None:
        self.sf, self.store, self.id = session_factory, store, doc_id


async def test_the_deletion_and_another_reports_projection_do_not_deadlock(
    session_factory, store
) -> None:
    """The facts of a Company name the Observations of all its Reports. Here they are
    derived again by a transaction that has the Company and has deleted them, when the
    deletion of one of its Reports begins."""
    def spec(key: str, year: int, revenue: str) -> ReportSpec:
        return ReportSpec(key, f"FY{year - 1}-{year % 100}", date(year, 3, 31), rows=[
            Row("Revenue from operations", "RFOGRS", revenue)])

    async with session_factory() as s:
        await FinancialFactService(session=s, store=store).seed_concepts(SCHEMA)
        await s.commit()
        seeded = await seed_company(s, store, {
            "a": spec("acme-2026", 2026, "2,67,021"), "b": spec("acme-2025", 2025, "2,55,324")})
    for doc_id in seeded.docs.values():
        async with session_factory() as s:
            await FinancialFactService(
                session=s, store=store, formulas_schema=SCHEMA).project(doc_id)
    ours = FinancialFactRow.company_id == seeded.company_id

    async def years() -> set[str]:
        async with session_factory() as s:
            return set(await s.scalars(sa.select(FinancialFactRow.fiscal_year).where(
                ours, FinancialFactRow.concept == "RFOGRS")))

    assert await years() == {"FY2025-26", "FY2024-25"}
    async with session_factory() as projecting:
        service = FinancialFactService(session=projecting, store=store, formulas_schema=SCHEMA)
        await service.lock_companies([seeded.company_id])
        await projecting.execute(sa.delete(FinancialFactRow).where(ours))
        deletion = asyncio.create_task(
            erase(Filed(session_factory, store, seeded.docs["a"])))
        await waiting_for_a_lock(session_factory, "company")
        # Derives them from the Observations of both Reports, and commits.
        await asyncio.wait_for(service.rebuild_company(seeded.company_id), 30)
    await asyncio.wait_for(deletion, 30)
    assert await years() == {"FY2024-25"}


async def test_the_deletion_and_a_load_of_the_graph_do_not_deadlock(
    report: Searchable
) -> None:
    graph = PostgresGraphStore(report.sf)
    nodes: list[Mapping[str, object]] = [
        {"id": f"{report.id}:document", "doc_id": report.id, "type": "document", "label": "R"}]
    await graph.load(nodes, [])
    async with report.sf() as deleting:
        documents = DocumentRepository(deleting)
        await documents.lock_for_deletion(report.id)
        load = asyncio.create_task(graph.load(nodes, []))
        await waiting_for_a_lock(report.sf, "FOR KEY SHARE")
        await asyncio.wait_for(documents.delete(report.id), 30)
        await deleting.commit()
    with pytest.raises(sa.exc.IntegrityError):  # its step finds no row to end
        await asyncio.wait_for(load, 30)
    async with report.sf() as s:
        assert await s.scalar(sa.select(sa.func.count()).select_from(GraphNodeRow)
                              .where(GraphNodeRow.doc_id == report.id)) == 0
