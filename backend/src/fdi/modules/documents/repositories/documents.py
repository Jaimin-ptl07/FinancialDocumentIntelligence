"""Document intake persistence (`DocumentRepository`): Report rows, their
versions and the corpus totals. The caller owns the transaction — commit is
theirs, not ours."""

from collections.abc import Sequence
from datetime import date, datetime
from typing import TypedDict

import sqlalchemy
from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.documents.models import Document, StageRun
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.usage import UsageRepository


class CorpusTotals(TypedDict):
    """Whole-corpus figures for `GET /analytics`. A TypedDict, not a bare
    `dict[str, object]`, so the route can read `totals["total_bytes"]` as an
    `int` without a cast and mypy still checks the key names.

    `chunk_count` does NOT live here (RT-9): the Postgres `chunk` table is
    gone, and this repository is pure-Postgres -- the route reads that
    figure from the injected `VectorStore` instead (`VectorStore.count()`)."""

    document_count: int
    doc_key_count: int
    total_bytes: int
    latest_ingested_at: datetime | None


class DocumentRepository:
    """Document intake persistence. The caller owns the transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def get(self, doc_id: str) -> Document | None:
        return await self._s.get(Document, doc_id)

    async def get_by_checksum(self, checksum: str) -> Document | None:
        return (
            await self._s.execute(select(Document).where(Document.checksum == checksum))
        ).scalars().first()

    async def next_version(self, doc_key: str) -> int:
        max_version = (
            await self._s.execute(
                select(func.max(Document.version)).where(Document.doc_key == doc_key)
            )
        ).scalar_one()
        return (max_version or 0) + 1

    async def create(
        self,
        *,
        id: str,
        checksum: str,
        filename: str,
        byte_size: int,
        content_type: str,
        doc_key: str,
        version: int,
    ) -> Document:
        doc = Document(
            id=id,
            checksum=checksum,
            filename=filename,
            byte_size=byte_size,
            content_type=content_type,
            doc_key=doc_key,
            version=version,
        )
        self._s.add(doc)
        await self._s.flush()
        return doc

    async def list_by_doc_key(self, doc_key: str) -> list[Document]:
        rows = (
            await self._s.execute(
                select(Document).where(Document.doc_key == doc_key).order_by(Document.version)
            )
        ).scalars().all()
        return list(rows)

    async def list_latest_per_doc_key(
        self, *, limit: int, offset: int
    ) -> tuple[list[Document], int]:
        """(one page of the corpus, total group count).

        One row per doc_key -- its HIGHEST version -- so a UI's document
        list shows each filing once rather than once per re-upload. Grouped
        on `coalesce(doc_key, id)`, NOT on the bare column: `doc_key` is
        nullable (early intake rows predate it), and grouping on NULL would
        collapse every such legacy row into one phantom document. Ranking is
        `version DESC NULLS LAST, created_at DESC, id` so the winner is
        deterministic even when two rows share a version.

        `total` counts GROUPS, not rows -- it is the denominator for the
        page count the UI renders, and must not move when someone uploads a
        new version of a document already in the list.
        """
        group = func.coalesce(Document.doc_key, Document.id)
        ranked = (
            select(
                Document.id.label("id"),
                func.row_number()
                .over(
                    partition_by=group,
                    order_by=(
                        Document.version.desc().nullslast(),
                        Document.created_at.desc(),
                        Document.id,
                    ),
                )
                .label("rn"),
            )
            .subquery()
        )
        latest_ids = select(ranked.c.id).where(ranked.c.rn == 1).subquery()
        total = (
            await self._s.execute(select(func.count()).select_from(latest_ids))
        ).scalar_one()
        rows = (
            await self._s.execute(
                select(Document)
                .where(Document.id.in_(select(latest_ids.c.id)))
                .order_by(Document.created_at.desc(), Document.id)
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        return list(rows), int(total)

    async def corpus_totals(self) -> CorpusTotals:
        """Whole-corpus counters for `GET /analytics`, in one round trip.

        `doc_key_count` counts distinct `coalesce(doc_key, id)` groups, NOT
        distinct `doc_key` -- exactly as `list_latest_per_doc_key` groups,
        and for the same reason: `doc_key` is nullable (early intake rows
        predate it), so `count(distinct doc_key)` would drop every legacy row
        from the total instead of counting each as its own filing, and the
        number on the analytics screen would disagree with the number of rows
        the document list renders.

        `total_bytes` coalesces `byte_size` to 0 per row, then coalesces the
        SUM itself: the inner one stops a single NULL-sized row from being
        silently skipped, the outer one turns the empty-corpus `sum() -> NULL`
        into the 0 the response contract requires. `count()` and `max()` need
        no such help -- they already return 0 and NULL.

        No `chunk_count` here (RT-9): that figure now comes from the
        injected `VectorStore`, not this pure-Postgres repository.
        """
        totals = (
            await self._s.execute(
                select(
                    func.count(),
                    func.count(distinct(func.coalesce(Document.doc_key, Document.id))),
                    func.coalesce(func.sum(func.coalesce(Document.byte_size, 0)), 0),
                    func.max(Document.created_at),
                ).select_from(Document)
            )
        ).one()
        return CorpusTotals(
            document_count=int(totals[0]),
            doc_key_count=int(totals[1]),
            total_bytes=int(totals[2]),
            latest_ingested_at=totals[3],
        )

    async def get_many(self, ids: list[str]) -> dict[str, Document]:
        """Every `Document` row whose id is in `ids`, keyed by id. Empty input ->
        no query (RT-2's vector_search calls this once per request for its
        doc_key/version filter check AND its doc_key/version citation join --
        an empty hit list must not become a wasted round trip). Unknown ids are
        simply absent from the result, not an error -- same "omit, don't raise"
        posture as resolve_chunks (fdi/modules/retrieval/services/search.py)."""
        if not ids:
            return {}
        rows = (
            await self._s.execute(select(Document).where(Document.id.in_(ids)))
        ).scalars().all()
        return {d.id: d for d in rows}

    async def delete(self, doc_id: str) -> None:
        """Remove a Report with its steps and all that refers to it. What was spent on it
        stays: its Processing run, closed as `cancelled`, with the file name and the cost,
        and the usage rows, which no longer name it (E2 spec §4.1).

        `stage_run` and the usage rows have no ON DELETE: the usage rows are detached
        first, as they refer to the steps too, and the steps deleted before the Report.

        Call it last: no step of the Report can start or end until the caller commits."""
        await self.lock_for_deletion(doc_id)
        await OcrOperationRepository(self._s).charge_before_deletion(doc_id)
        steps = StepRepository(self._s)
        run = await steps.open_run(doc_id)
        await UsageRepository(self._s).detach_from_document(doc_id)
        await self._s.execute(
            sqlalchemy.delete(StageRun).where(StageRun.doc_id == doc_id)
        )
        await self._s.execute(sqlalchemy.delete(Document).where(Document.id == doc_id))
        if run is not None:  # last, as it may lock the Batch
            await steps.close_run(run, "cancelled")
        await self._s.flush()

    async def lock_for_deletion(self, doc_id: str) -> None:
        """Until the caller's transaction ends, nobody else can write about this Report.

        The Report's lock, like every write about its steps: a step that ends meanwhile
        would else queue another between the deletes, and the last one would fail for it.
        Whoever waited for the lock finds no row, and writes none. Then the row itself,
        which holds up whoever adds a row that refers to it without that lock, such as the
        usage of an extraction. A Company whose facts change is locked after both."""
        await RegistryRepository(self._s).lock_document(doc_id)
        await self._s.execute(
            select(Document.id).where(Document.id == doc_id).with_for_update())

    async def lock_source(self, checksum: str) -> None:
        """Until the transaction ends, nobody else stores or deletes the PDF with this
        checksum. Take it before any other lock."""
        await self._s.execute(select(func.pg_advisory_xact_lock(
            func.hashtextextended(f"source_pdf:{checksum}", 0))))

    async def lock_for_update(self, doc_id: str) -> None:
        """Row-lock one Report until the caller's transaction ends. Whoever
        files a Report locks it first and then its Company, always in that
        order, so two of them never deadlock. NO KEY UPDATE: a row that only
        references the Report (a stage run, an Observation) is not held up."""
        await self._s.execute(
            select(Document.id).where(Document.id == doc_id).with_for_update(key_share=True))

    async def set_report_link(
        self,
        doc_id: str,
        *,
        company_id: str | None,
        link_status: str,
        link_method: str | None,
        keep_method: str | None = None,
    ) -> bool:
        """File the Report under `company_id` (None: under no Company) with
        its link status and method. With `keep_method`, a Report whose link
        was made by that method is left as it is and False returned -- decided
        in the UPDATE itself, so a resolution racing an Invitee's confirm
        cannot overwrite it."""
        stmt = sqlalchemy.update(Document).where(Document.id == doc_id)
        if keep_method is not None:
            stmt = stmt.where(Document.link_method.is_distinct_from(keep_method))
        result = await self._s.execute(
            stmt.values(company_id=company_id, link_status=link_status, link_method=link_method)
            .execution_options(synchronize_session=False)
        )
        await self._s.flush()
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def set_report_coverage(
        self,
        doc_id: str,
        *,
        fiscal_year: str | None,
        period_start: date | None,
        period_end: date | None,
        report_type: str | None,
        fiscal_year_method: str | None,
        keep_method: str | None = None,
    ) -> bool:
        """What the Report covers: its Fiscal year and period, report type,
        and how the Fiscal year was set. `keep_method` as `set_report_link`'s,
        against `fiscal_year_method`."""
        stmt = sqlalchemy.update(Document).where(Document.id == doc_id)
        if keep_method is not None:
            stmt = stmt.where(Document.fiscal_year_method.is_distinct_from(keep_method))
        result = await self._s.execute(
            stmt.values(
                fiscal_year=fiscal_year,
                period_start=period_start,
                period_end=period_end,
                report_type=report_type,
                fiscal_year_method=fiscal_year_method,
            ).execution_options(synchronize_session=False)
        )
        await self._s.flush()
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def latest_versions(
        self,
        *,
        doc_keys: Sequence[str] | None = None,
        fiscal_years: Sequence[str] | None = None,
    ) -> list[Document]:
        """The highest version of each Report (`coalesce(doc_key, id)` group,
        ranked as `list_latest_per_doc_key`), optionally narrowed to the given
        doc_keys and/or to Reports whose LATEST version is filed under one of
        the given Fiscal years. Both None -> every Report's latest version.

        A version held under a Company awaiting confirmation (ADR-0020) does
        not take the place of an earlier version that is filed.

        The Retrieval service's default scope (S4): a superseded upload never
        doubles up with its replacement. Ordered newest Fiscal year first,
        then newest upload, so callers inherit one stable order."""
        group = func.coalesce(Document.doc_key, Document.id)
        held = sqlalchemy.case(
            (sqlalchemy.and_(Document.link_status == "awaiting_confirmation",
                             Document.company_id.is_not(None)), 1),
            else_=0,
        )
        ranked_q = select(
            Document.id.label("id"),
            func.row_number()
            .over(
                partition_by=group,
                order_by=(
                    held,
                    Document.version.desc().nullslast(),
                    Document.created_at.desc(),
                    Document.id,
                ),
            )
            .label("rn"),
        )
        if doc_keys is not None:
            ranked_q = ranked_q.where(Document.doc_key.in_(list(doc_keys)))
        ranked = ranked_q.subquery()
        latest_ids = select(ranked.c.id).where(ranked.c.rn == 1)
        stmt = select(Document).where(Document.id.in_(latest_ids))
        if fiscal_years is not None:
            stmt = stmt.where(Document.fiscal_year.in_(list(fiscal_years)))
        stmt = stmt.order_by(
            Document.period_end.desc().nullslast(), Document.created_at.desc(), Document.id
        )
        return list((await self._s.execute(stmt)).scalars().all())

    async def filed_document_ids(self) -> list[str]:
        """Every Report version filed under a Company (`company_id` set), oldest
        first: what `fdi-facts backfill` projects."""
        return list((await self._s.execute(
            select(Document.id).where(Document.company_id.is_not(None))
            .order_by(Document.created_at, Document.id)
        )).scalars())

    async def ids_for(self, *, doc_key: str | None, version: int | None) -> list[str]:
        """Document ids matching a doc_key and/or version. Used to scope a
        Milvus filter, which keys on doc_id (a Stage has no doc_key to write).

        Both None -> every document id. Callers that mean "unscoped" must not
        call this at all; `bm25_search`/`vector_search` guard on that before
        reaching here."""
        stmt = select(Document.id)
        if doc_key is not None:
            stmt = stmt.where(Document.doc_key == doc_key)
        if version is not None:
            stmt = stmt.where(Document.version == version)
        return list((await self._s.execute(stmt)).scalars().all())
