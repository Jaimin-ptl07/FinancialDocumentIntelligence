"""Extraction runs, Extracted values and their review (S3).

`ExtractionService` answers the questions S3 promises and the S8 Extraction
agent will ask: which Fields of a schema version are missing or stale for
these Reports (`plan`), run them (`create_run` + the worker's `execute_run`),
what a run found (`run_view`, `results`), what is known for one Report
(`report_values`), and accept or correct a value (`review`).

Execution contract (`execute_run`), at-least-once like every job here:
* a Report already finished by this run is skipped on redelivery;
* reads are stored call by call by the engine, so a redelivered Report
  reuses everything the lost attempt paid for -- including its forced
  re-reads, which are not forced a second time;
* every planned Field x Report gets one `extraction_run_item` with the
  plan's reason and the outcome, idempotent on (run, Report, Field);
* a Report's failure is recorded on the Report and the run moves on; the
  run ends `succeeded`, `partial` (something failed) or `failed` (nothing
  could be read).

Values are judged when shown (`fdi.modules.extraction.domain.values`), never stored:
review status from the version's rules and threshold, derived Fields from
the effective (accepted/corrected) values of their inputs.

Draft runs (#87, ADR-0023) run a schema's draft as a dry run against a
frozen snapshot of it. They read and cache exactly like a published run,
but their reads are never authoritative: `report_values` (the Report view
and the agent tools) and the Financial facts projection skip a read only a
draft run has used, and reviewing one is refused (`DraftValue`). A
published run that later reuses such a read adopts it.

Split along its sections, bodies verbatim: the views of runs and
Extracted values and the helpers that build them are in
`fdi.modules.extraction.services.views`; running a run (`execute_run`) and the
`extraction` API job are in `fdi.modules.extraction.services.execution`; this
module keeps `ExtractionService`.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit.domain.events import spreadsheet_safe
from fdi.modules.documents import DocumentRepository, RegistryRepository
from fdi.modules.extraction.domain.batches import call_bounds, call_limits_of
from fdi.modules.extraction.domain.compare import (
    CHANGES,
    CompareCell,
    CompareField,
    classify,
    match_fields,
)
from fdi.modules.extraction.domain.extractor import build_extraction_record
from fdi.modules.extraction.domain.plan import PlannedField, StoredRead, plan_extraction
from fdi.modules.extraction.domain.schema.definitions import FieldDefinition
from fdi.modules.extraction.domain.schema.parsing import field_from_mapping
from fdi.modules.extraction.domain.values import validate_value
from fdi.modules.extraction.models import (
    ExtractionField,
    ExtractionRun,
    ExtractionRunReport,
    ExtractionSchemaVersion,
    FieldRead,
)
from fdi.modules.extraction.repository import ExtractionRepository
from fdi.modules.extraction.services.extractor.orchestrator import engine_versions
from fdi.modules.extraction.services.extractor.prompting import ExtractorClient
from fdi.modules.extraction.services.schema_values import VersionView, draft_snapshot, snapshot_view
from fdi.modules.extraction.services.schemas import SchemaService
from fdi.modules.extraction.services.views import (
    TERMINAL,
    CompareCellView,
    CompareFieldView,
    CompareReport,
    CompareView,
    DraftValue,
    NothingToRetry,
    PlanCell,
    PlanView,
    ReadNotFound,
    ReportNotFound,
    ReportRow,
    ResultTable,
    RetrySpec,
    ReviewView,
    RunNotFound,
    RunRejected,
    RunReportView,
    RunSummary,
    RunView,
    ValueView,
    column,
    compare_value,
    export_cell,
    review_view,
    run_definition,
    summarise,
    to_engine_fields,
    value_view,
    with_derived,
    with_tax_check,
)

if TYPE_CHECKING:
    from fdi.modules.llmops import PinnedVersions


# -- the service -------------------------------------------------------------


class ExtractionService:
    """Every method acts as `user_id`. Runs are visible only to the Invitee
    who started them (like jobs); Extracted values belong to Public filings
    and are visible to every Invitee (#16)."""

    def __init__(self, session: AsyncSession, user_id: str, *, max_reports: int = 10) -> None:
        self._s = session
        self._user = user_id
        self._repo = ExtractionRepository(session)
        self._schemas = SchemaService(session, user_id)
        self._max_reports = max_reports

    # -- planning and starting runs ------------------------------------------

    async def plan(
        self,
        *,
        schema_id: str,
        version: int | None,
        report_ids: Sequence[str],
        field_ids: Sequence[str] | None,
        forced_field_ids: Sequence[str] = (),
        client: ExtractorClient | None = None,
        use_draft: bool = False,
        pinned: PinnedVersions | None = None,
    ) -> PlanView:
        """Which Field x Report pairs a run would read now, and why. Nothing
        is read or stored. The engine version is `client`'s (with `pinned`,
        the run's pinned prompt and model: registry R2), so the answer
        matches what a run started now would do. `use_draft` plans the
        schema's current draft (a dry run)."""
        if use_draft:
            view = snapshot_view(schema_id, await self._draft_snapshot(
                schema_id, version, forced_field_ids), datetime.now().astimezone())
        else:
            view = await self._schemas.version(schema_id, version)
        reports = await self._check_reports(report_ids)
        selected = self._select(view, field_ids, forced_field_ids)
        if client is None:
            raise RunRejected("planning needs the extractor to be configured")
        engine = engine_versions(client, pinned)
        reads = await self._repo.live_reads(reports, selected)
        by_id = {f.field_id: f for f in view.fields}
        plan = plan_extraction(
            fields=[PlannedField(fid, view.definition_hashes[fid], by_id[fid].origin)
                    for fid in selected],
            doc_ids=reports,
            reads=[StoredRead(r.id, r.doc_id, r.field_id, r.definition_hash,
                              r.prompt_version, r.retrieval_version, r.model, r.status)
                   for r in reads],
            engine=engine, forced=forced_field_ids,
        )
        summary: dict[str, int] = {}
        for item in plan.items:
            summary[item.reason] = summary.get(item.reason, 0) + 1
        to_read: dict[str, list[str]] = {}
        for item in plan.to_extract():
            to_read.setdefault(item.doc_id, []).append(item.field_id)
        limits = call_limits_of(client)
        bounds = [call_bounds([f.spec for f in to_engine_fields(view, ids)], limits)
                  for ids in to_read.values()]
        return PlanView(
            schema_id=schema_id, version=None if use_draft else view.summary.version,
            cells=tuple(PlanCell(i.doc_id, i.field_id, i.action, i.reason) for i in plan.items),
            summary=summary, is_draft=use_draft,
            model_calls=sum(b[0] for b in bounds), max_model_calls=sum(b[1] for b in bounds),
        )

    async def _draft_snapshot(
        self, schema_id: str, version: int | None, forced_field_ids: Sequence[str]
    ) -> dict[str, object]:
        """The caller's draft of `schema_id`, frozen. Only the schema's owner
        runs its draft; a draft run never forces a re-read, since that would
        retire a read published runs stand behind."""
        if version is not None:
            raise RunRejected("a draft run names no version; send version or use_draft")
        summary = await self._schemas.get(schema_id)
        if not summary.owned_by_me:
            raise RunRejected(
                "only the schema's owner can run its draft; run a published version, "
                "or fork the schema"
            )
        if forced_field_ids:
            raise RunRejected("a draft run cannot force re-reads")
        return draft_snapshot(await self._schemas.draft(schema_id))

    async def create_run(
        self,
        *,
        schema_id: str,
        version: int | None,
        report_ids: Sequence[str],
        field_ids: Sequence[str] | None,
        forced_field_ids: Sequence[str] = (),
        retry_of: str | None = None,
        use_draft: bool = False,
        snapshot: Mapping[str, object] | None = None,
    ) -> str:
        """Record a queued run and return its id. The caller queues the job
        and commits; nothing is read here. `use_draft` runs the schema's
        current draft, frozen now; `snapshot` reruns a draft run's own
        frozen draft (its retry)."""
        if use_draft and snapshot is None:
            snapshot = await self._draft_snapshot(schema_id, version, forced_field_ids)
        elif snapshot is not None and forced_field_ids:
            raise RunRejected("a draft run cannot force re-reads")
        reports = await self._check_reports(report_ids)
        run_id = str(uuid.uuid4())
        selected_ids = None if field_ids is None else list(dict.fromkeys(field_ids))
        if snapshot is not None:
            await self._schemas.get(schema_id)  # 404 for an unknown schema
            view = snapshot_view(schema_id, snapshot, datetime.now().astimezone())
            self._select(view, field_ids, forced_field_ids)
            await self._repo.create_run(
                run_id=run_id, schema_id=schema_id, schema_version_id=None,
                user_id=self._user, doc_ids=reports, field_ids=selected_ids,
                forced_field_ids=[], retry_of=retry_of, draft_snapshot=snapshot,
            )
            return run_id
        view = await self._schemas.version(schema_id, version)
        self._select(view, field_ids, forced_field_ids)
        version_row = await self._repo.get_version(schema_id, view.summary.version)
        assert version_row is not None  # just resolved above
        await self._repo.create_run(
            run_id=run_id, schema_id=schema_id, schema_version_id=version_row.id,
            user_id=self._user, doc_ids=reports, field_ids=selected_ids,
            forced_field_ids=list(dict.fromkeys(forced_field_ids)), retry_of=retry_of,
        )
        return run_id

    async def attach_job(self, run_id: str, api_job_id: str) -> None:
        await self._repo.attach_job(run_id, api_job_id)

    async def mark_unqueued(self, run_id: str, error: str) -> None:
        await self._repo.set_run_status(run_id, status="failed", error=error, finished=True)

    async def retry_spec(self, run_id: str) -> RetrySpec:
        """The schema, version (or a draft run's snapshot), Reports and
        Fields of a new run covering only what `run_id` failed to read.
        Raises `NothingToRetry`."""
        run = await self._own_run(run_id)
        if run.status not in TERMINAL:
            raise RunRejected(f"run {run_id} is still {run.status}; retry it once it ends")
        items = await self._repo.run_items(run_id)
        failed = [i for i in items if i.outcome == "failed"]
        reports = await self._repo.run_reports(run_id)
        # A Report with no items never got planned (it failed, or the run
        # crashed before reaching it): retry every Field of it.
        planned = {i.doc_id for i in items}
        failed_reports = [r.doc_id for r in reports
                          if r.status != "succeeded" and r.doc_id not in planned]
        if not failed and not failed_reports:
            raise NothingToRetry(f"run {run_id} has no failed Fields to retry")
        doc_ids = list(dict.fromkeys([i.doc_id for i in failed] + failed_reports))
        if failed_reports:  # a Report that never got planned: retry all its Fields
            view = await run_definition(self._s, run)
            field_ids = list(run.field_ids or [f.field_id for f in view.fields])
        else:
            field_ids = list(dict.fromkeys(i.field_id for i in failed))
        if run.is_draft:
            assert run.draft_snapshot is not None
            return RetrySpec(run.schema_id, None, doc_ids, field_ids, run.draft_snapshot)
        assert run.schema_version_id is not None
        version = await self._repo.version_by_id(run.schema_version_id)
        assert version is not None
        # Forced again only where it failed in every Report retried: forcing
        # covers the whole new run, and a value re-read since is not paid for
        # (nor its review retired) a second time.
        failed_cells = {(i.doc_id, i.field_id) for i in failed}
        forced = tuple(f for f in field_ids if f in set(run.forced_field_ids)
                       and all((d, f) in failed_cells for d in doc_ids))
        return RetrySpec(version.schema_id, version.version, doc_ids, field_ids,
                         forced_field_ids=forced)

    def _select(
        self, view: VersionView, field_ids: Sequence[str] | None, forced: Sequence[str]
    ) -> list[str]:
        known = {f.field_id for f in view.fields}
        if field_ids is not None:
            unknown = [f for f in field_ids if f not in known]
            if unknown:
                raise RunRejected(f"version {view.summary.version} has no Field(s) {unknown[:5]}")
            selected = list(dict.fromkeys(field_ids))
        else:
            selected = [f.field_id for f in view.fields]
        if not selected:
            raise RunRejected("the run selects no Field")
        stray = [f for f in forced if f not in set(selected)]
        if stray:
            raise RunRejected(f"forced Field(s) {stray[:5]} are not in the run")
        return selected

    async def _check_reports(self, report_ids: Sequence[str]) -> list[str]:
        ids = list(dict.fromkeys(report_ids))
        if not ids:
            raise RunRejected("the run names no Report")
        if len(ids) > self._max_reports:
            raise RunRejected(f"a run covers at most {self._max_reports} Reports")
        docs = DocumentRepository(self._s)
        registry = RegistryRepository(self._s)
        for doc_id in ids:
            if await docs.get(doc_id) is None:
                raise ReportNotFound(f"report {doc_id} not found")
            # It stays searchable while it is processed again.
            if await registry.latest_completed_run(doc_id, "index") is None:
                raise RunRejected(
                    f"report {doc_id} has not finished indexing; retrieval would find nothing"
                )
        return ids

    # -- reading runs ---------------------------------------------------------

    async def _own_run(self, run_id: str) -> ExtractionRun:
        run = await self._repo.get_run(run_id)
        if run is None or run.user_id != self._user:
            raise RunNotFound(f"extraction run {run_id} not found")
        return run

    async def run_view(self, run_id: str) -> RunView:
        run = await self._own_run(run_id)
        (view,) = await self._run_views([run])
        return view

    async def list_runs(
        self, *, limit: int, offset: int, schema_id: str | None = None,
        version: int | None = None, is_draft: bool | None = None,
    ) -> list[RunView]:
        """The caller's runs, newest first, each with its summary counts;
        optionally one schema's, one version's, or only (non-)draft runs."""
        return await self._run_views(await self._repo.list_runs(
            self._user, limit=limit, offset=offset, schema_id=schema_id, version=version,
            is_draft=is_draft,
        ))

    async def _run_views(self, runs: Sequence[ExtractionRun]) -> list[RunView]:
        """Views of `runs` in a fixed number of queries, whatever their count."""
        if not runs:
            return []
        ids = [r.id for r in runs]
        versions = await self._repo.versions_by_ids(
            r.schema_version_id for r in runs if r.schema_version_id)
        reports: dict[str, list[ExtractionRunReport]] = {}
        for rep in await self._repo.reports_of_runs(ids):
            reports.setdefault(rep.run_id, []).append(rep)
        items: dict[str, list[tuple[str, str, str, str, str | None, float | None]]] = {}
        for item in await self._repo.item_reads(ids):
            items.setdefault(item[0], []).append(item)
        emails = await self._repo.emails_of(r.user_id for r in runs)
        out: list[RunView] = []
        for run in runs:
            snapshot = run.draft_snapshot or {}
            if run.is_draft:
                version_no = None
                raw = snapshot.get("review_threshold")
                threshold = float(raw) if isinstance(raw, int | float) else 0.0
            else:
                v = versions.get(run.schema_version_id or "")
                assert v is not None
                version_no, threshold = v.version, v.review_threshold
            run_reports = reports.get(run.id, [])
            filled, missing, low = summarise(items.get(run.id, []), threshold)
            revision = snapshot.get("revision")
            base = snapshot.get("base_version")
            out.append(RunView(
                id=run.id, schema_id=run.schema_id, version=version_no,
                status=run.status,
                field_ids=None if run.field_ids is None else tuple(run.field_ids),
                forced_field_ids=tuple(run.forced_field_ids), counts=dict(run.counts),
                reports=tuple(RunReportView(r.doc_id, r.status, dict(r.counts), r.error)
                              for r in run_reports),
                retry_of=run.retry_of, api_job_id=run.api_job_id, error=run.error,
                created_at=run.created_at, started_at=run.started_at,
                finished_at=run.finished_at, is_draft=run.is_draft,
                draft_revision=revision if isinstance(revision, int) else None,
                draft_base_version=base if isinstance(base, int) else None,
                user_id=run.user_id, started_by_email=emails.get(run.user_id),
                summary=RunSummary(
                    filled=filled, missing=missing, low_confidence=low,
                    reports=len(run_reports),
                    reports_done=sum(1 for r in run_reports if r.status in TERMINAL),
                ),
            ))
        return out

    async def results(self, run_id: str) -> ResultTable:
        """Reports x Fields for one run: each cell is the read the run used
        (with its current review), derived Fields computed per Report."""
        run = await self._own_run(run_id)
        view = await run_definition(self._s, run)
        selected = set(run.field_ids or [f.field_id for f in view.fields])
        fields = [f for f in view.fields if f.field_id in selected]
        items = await self._repo.run_items(run.id)
        reads = await self._repo.reads_by_ids(i.read_id for i in items if i.read_id)
        reviews = await self._repo.latest_reviews(reads)
        corrections = await self._repo.latest_corrections(reads)
        by_cell = {(i.doc_id, i.field_id): i for i in items}
        rows: list[ReportRow] = []
        for report in await self._repo.run_reports(run.id):
            values: dict[str, ValueView] = {}
            for f in fields:
                if f.origin == "derived":
                    continue
                item = by_cell.get((report.doc_id, f.field_id))
                read = reads.get(item.read_id) if item and item.read_id else None
                values[f.field_id] = value_view(
                    f, read, reviews.get(read.id) if read else None, view.review_threshold,
                    correction=corrections.get(read.id) if read else None,
                )
            rows.append(await self._row(report.doc_id, fields, values))
        return ResultTable(schema_id=view.schema_id,
                           version=None if run.is_draft else view.summary.version,
                           columns=tuple(column(f) for f in fields), rows=tuple(rows),
                           is_draft=run.is_draft)

    async def compare(self, run_a: str, run_b: str) -> CompareView:
        """Run A against run B, Field by Field over the Reports both covered.
        Both must be the caller's. See `fdi.modules.extraction.domain.compare`."""
        if run_a == run_b:
            raise RunRejected("compare two different runs")
        view_a, view_b = await self._run_views(
            [await self._own_run(run_a), await self._own_run(run_b)])
        table_a, table_b = await self.results(run_a), await self.results(run_b)
        rows_a = {r.doc_id: r for r in table_a.rows}
        rows_b = {r.doc_id: r for r in table_b.rows}
        common = [r for r in table_b.rows if r.doc_id in rows_a]
        cells_a = {(r.doc_id, v.field_id): v for r in table_a.rows for v in r.values}
        cells_b = {(r.doc_id, v.field_id): v for r in table_b.rows for v in r.values}
        pairs = match_fields(
            [CompareField(c.field_id, c.name, c.tag) for c in table_a.columns],
            [CompareField(c.field_id, c.name, c.tag) for c in table_b.columns],
        )
        totals: dict[str, int] = dict.fromkeys(CHANGES, 0)
        fields: list[CompareFieldView] = []
        for pair in pairs:
            named = pair.b or pair.a
            assert named is not None
            counts: dict[str, int] = dict.fromkeys(CHANGES, 0)
            cells: list[CompareCellView] = []
            for row in common:
                va = cells_a.get((row.doc_id, pair.a.field_id)) if pair.a else None
                vb = cells_b.get((row.doc_id, pair.b.field_id)) if pair.b else None
                ca, cb = (compare_value(va) if va else None), (
                    compare_value(vb) if vb else None)
                change = classify(
                    CompareCell(ca.value, ca.status) if ca else None,
                    CompareCell(cb.value, cb.status) if cb else None,
                )
                counts[change] += 1
                cells.append(CompareCellView(row.doc_id, change, ca, cb))
            for k, n in counts.items():
                totals[k] += n
            fields.append(CompareFieldView(
                key=named.field_id, name=named.name, tag=named.tag,
                field_id_a=pair.a.field_id if pair.a else None,
                field_id_b=pair.b.field_id if pair.b else None,
                matched_by=pair.matched_by, counts=dict(counts), cells=tuple(cells),
            ))
        return CompareView(
            run_a=view_a, run_b=view_b,
            reports=tuple(CompareReport(r.doc_id, r.doc_key, r.fiscal_year, r.company_id)
                          for r in common),
            reports_only_in_a=tuple(d for d in rows_a if d not in rows_b),
            reports_only_in_b=tuple(d for d in rows_b if d not in rows_a),
            totals=dict(totals), fields=tuple(fields),
        )

    async def report_values(
        self, doc_id: str, *, schema_id: str, version: int | None,
        client: ExtractorClient | None = None, pinned: PinnedVersions | None = None,
    ) -> ResultTable:
        """What is known for one Report under one schema version: per Field
        its latest live read made with the CURRENT definition (`stale` when
        the engine has moved on since), else `not_extracted`. The engine is
        `client`'s -- with `pinned`, the pinned `extract_unit` prompt and
        `extract.field` model (registry R5), as a run started now reads."""
        view = await self._schemas.version(schema_id, version)
        if await DocumentRepository(self._s).get(doc_id) is None:
            raise ReportNotFound(f"report {doc_id} not found")
        engine = engine_versions(client, pinned) if client is not None else None
        extracted = [f for f in view.fields if f.origin != "derived"]
        # Authoritative reads only: a value only a draft run read is a dry
        # run's, never what FDI shows for the Report (ADR-0023).
        reads = await self._repo.live_reads([doc_id], [f.field_id for f in extracted],
                                            authoritative_only=True)
        best: dict[str, FieldRead] = {}
        for r in reads:  # newest first
            if r.definition_hash != view.definition_hashes.get(r.field_id):
                continue
            current = best.get(r.field_id)
            if current is None or (current.status == "failed" and r.status != "failed"):
                best[r.field_id] = r
        reviews = await self._repo.latest_reviews(r.id for r in best.values())
        corrections = await self._repo.latest_corrections(r.id for r in best.values())
        values: dict[str, ValueView] = {}
        for f in extracted:
            read = best.get(f.field_id)
            stale = bool(read and engine and (
                read.prompt_version != engine.prompt_version
                or read.retrieval_version != engine.retrieval_version
                or read.model != engine.model
            ))
            values[f.field_id] = value_view(
                f, read, reviews.get(read.id) if read else None, view.review_threshold,
                stale=stale, correction=corrections.get(read.id) if read else None,
            )
        row = await self._row(doc_id, list(view.fields), values)
        return ResultTable(schema_id=view.schema_id, version=view.summary.version,
                           columns=tuple(column(f) for f in view.fields), rows=(row,))

    async def _row(
        self, doc_id: str, fields: Sequence[FieldDefinition], values: Mapping[str, ValueView]
    ) -> ReportRow:
        doc = await DocumentRepository(self._s).get(doc_id)
        full = with_derived(fields, with_tax_check(fields, values))
        return ReportRow(
            doc_id=doc_id, doc_key=doc.doc_key if doc else None,
            fiscal_year=doc.fiscal_year if doc else None,
            company_id=doc.company_id if doc else None,
            values=tuple(full[f.field_id] for f in fields if f.field_id in full),
        )

    # -- exports ----------------------------------------------------------------

    @staticmethod
    def export_rows(table: ResultTable) -> list[list[object]]:
        """Reports x Fields as rows, header first: one row per Report, one
        column per Field (the effective value; the current period of a
        two-period value). Numbers stay numbers; every text cell -- names
        and doc keys included -- is guarded against formula injection."""
        rows: list[list[object]] = [["report_id", "doc_key", "fiscal_year", *(
            spreadsheet_safe(f"{c.name} [{c.tag}]" if c.tag else c.name)
            for c in table.columns
        )]]
        for row in table.rows:
            by_id = {v.field_id: v for v in row.values}
            rows.append([
                spreadsheet_safe(row.doc_id), spreadsheet_safe(row.doc_key or ""),
                spreadsheet_safe(row.fiscal_year or ""),
                *(export_cell(by_id[c.field_id].value) if c.field_id in by_id else ""
                  for c in table.columns),
            ])
        return rows

    @staticmethod
    def to_csv(table: ResultTable) -> str:
        """`export_rows` as CSV."""
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerows(ExtractionService.export_rows(table))
        return buf.getvalue()

    @staticmethod
    def to_xlsx(table: ResultTable) -> bytes:
        """`export_rows` as one XLSX sheet. Text cells are written as
        strings (never formulas), numbers as numbers."""
        import xlsxwriter

        buf = io.BytesIO()
        book = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_formulas": False,
                                         "strings_to_urls": False,
                                         "strings_to_numbers": False})
        sheet = book.add_worksheet("Results" if not table.is_draft else "Draft results")
        bold = book.add_format({"bold": True})
        for r, row in enumerate(ExtractionService.export_rows(table)):
            for c, cell in enumerate(row):
                if isinstance(cell, int | float) and not isinstance(cell, bool):
                    sheet.write_number(r, c, cell)
                else:
                    sheet.write_string(r, c, str(cell), bold if r == 0 else None)
        book.close()
        return buf.getvalue()

    async def extraction_record(self, run_id: str, doc_id: str) -> dict[str, object]:
        """One Report of a run in the extraction-record shape
        `score_pipeline.py --extraction` reads, so pre/post comparisons stay
        apples to apples (derived Fields included, effective values)."""
        table = await self.results(run_id)
        row = next((r for r in table.rows if r.doc_id == doc_id), None)
        if row is None:
            raise ReportNotFound(f"run {run_id} did not cover report {doc_id}")
        cols = {c.field_id: c for c in table.columns}
        records = []
        for v in row.values:
            c = cols[v.field_id]
            source = dict(v.provenance)
            records.append({
                "field_name": c.name, "tag": c.tag or "", "origin": c.origin,
                "value": v.value, "status": v.status,
                "source": {"page": source.get("page"), "snippet": source.get("snippet"),
                           "evidence_ids": source.get("evidence_ids", []),
                           "bounding_regions": source.get("bounding_regions",
                                                          {"current": [], "prior": []})},
                "confidence": v.confidence if v.confidence is not None else 0.0,
            })
        doc = await DocumentRepository(self._s).get(doc_id)
        record = build_extraction_record(
            doc_id=doc_id, doc_key=(doc.doc_key if doc else "") or "",
            version=(doc.version if doc else 0) or 0, results=records,
        )
        basis = next((v.basis for v in row.values if v.basis), None)
        if basis is not None:
            record["basis"] = basis
        return record

    # -- review -----------------------------------------------------------------

    async def review(
        self, read_id: str, *, action: str, value: object = None, note: str = ""
    ) -> ValueView:
        """Accept a value, correct it, or reject it (the read is wrong and
        there is no value to put in its place: the Field reads as having no
        value). The value as read is never touched; the review is recorded
        beside it with who and when."""
        read, f, threshold = await self.check_review(read_id, action=action, value=value)
        review = await self._repo.add_review(
            read_id=read_id, action=action,
            value=value if action == "corrected" else None, note=note, user_id=self._user,
        )
        return value_view(f or _unknown_field(read), read, review, threshold)

    async def reviewed_value(self, read_id: str) -> ValueView:
        """One Extracted value as it stands, with a correction that waits."""
        read = await self._repo.get_read(read_id)
        if read is None:
            raise ReadNotFound(f"extracted value {read_id} not found")
        f, threshold = await self._definition_of(read)
        return value_view(
            f or _unknown_field(read), read,
            (await self._repo.latest_reviews([read_id])).get(read_id), threshold,
            correction=(await self._repo.latest_corrections([read_id])).get(read_id),
        )

    async def check_review(
        self, read_id: str, *, action: str, value: object
    ) -> tuple[FieldRead, FieldDefinition | None, float]:
        """Raise unless this review could be recorded now."""
        read = await self._repo.get_read(read_id)
        if read is None:
            raise ReadNotFound(f"extracted value {read_id} not found")
        if not await self._repo.is_authoritative(read_id):
            raise DraftValue(
                "this value was read only by a draft run, which is a dry run: publish the "
                "schema and run the published version to review its values"
            )
        if action not in ("accepted", "corrected", "rejected"):
            raise RunRejected("action must be 'accepted', 'corrected' or 'rejected'")
        if action == "accepted" and read.status == "failed":
            raise RunRejected("a failed read has no value to accept; correct it instead")
        f, threshold = await self._definition_of(read)
        if action == "corrected":
            if value is None:
                raise RunRejected("a correction needs a value")
            if f is not None:
                problems = validate_value(value, f)
                if problems:
                    raise RunRejected("; ".join(problems))
        return read, f, threshold

    async def read_history(self, read_id: str) -> list[ReviewView]:
        if await self._repo.get_read(read_id) is None:
            raise ReadNotFound(f"extracted value {read_id} not found")
        return [v for r in await self._repo.reviews_of(read_id)
                if (v := review_view(r)) is not None]

    async def _definition_of(self, read: FieldRead) -> tuple[FieldDefinition | None, float]:
        """The Field definition a read was made with (any version carrying
        that exact definition), and that version's review threshold."""
        row = (
            await self._s.execute(
                select(ExtractionField, ExtractionSchemaVersion.review_threshold)
                .join(ExtractionSchemaVersion,
                      ExtractionSchemaVersion.id == ExtractionField.version_id)
                .where(ExtractionField.field_id == read.field_id,
                       ExtractionField.definition_hash == read.definition_hash)
                .order_by(ExtractionSchemaVersion.published_at.desc())
                .limit(1)
            )
        ).first()
        if row is None:
            return None, 0.0
        field_row, threshold = row
        return field_from_mapping(field_row.definition, field_id=field_row.field_id), threshold


def _unknown_field(read: FieldRead) -> FieldDefinition:
    return FieldDefinition(field_id=read.field_id, name=read.field_id,
                           data_type="text", instructions="")
