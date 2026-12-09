"""Extraction runs, Extracted values and their review (S3).

`ExtractionService` answers the questions S3 promises and the S8 Extraction
agent will ask: which Fields of a schema version are missing or stale for
these Reports (`plan`), run them (`create_run` + the worker's `execute_run`),
what a run found (`run_view`, `results`), what is known for one Report
(`report_values`), and accept or correct a value (`review`).

Execution contract (`execute_run`), at-least-once like every job here:
* a Report already finished by this run is skipped on redelivery;
* reads are stored group by group by the engine, so a redelivered Report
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
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Final, Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.audit.domain.events import spreadsheet_safe
from fdi.modules.documents import DocumentRepository, RegistryRepository
from fdi.modules.extraction.domain.compare import (
    CHANGES,
    Change,
    CompareCell,
    CompareField,
    classify,
    match_fields,
)
from fdi.modules.extraction.domain.extractor import build_extraction_record
from fdi.modules.extraction.domain.plan import (
    PlannedField,
    StoredRead,
    plan_extraction,
)
from fdi.modules.extraction.domain.schema import (
    FieldDefinition,
    field_from_mapping,
    resolve_group,
    to_field_spec,
)
from fdi.modules.extraction.domain.values import compute_derived, validate_value, value_status
from fdi.modules.extraction.repository import ExtractionRepository
from fdi.modules.extraction.services.extractor import (
    EngineField,
    ExtractContext,
    ExtractorClient,
    engine_versions,
    extract_fields,
)
from fdi.modules.extraction.services.schemas import (
    SchemaService,
    VersionView,
    draft_snapshot,
    snapshot_view,
)
from fdi.modules.jobs import JobHandlerRegistry, JobRef, JobRejected
from fdi.modules.retrieval import EmbeddingClient, VectorStore
from fdi.observability import tracing
from fdi.platform.db.models import (
    ExtractionField,
    ExtractionRun,
    ExtractionRunReport,
    ExtractionSchemaVersion,
    FieldRead,
    ValueReview,
)

if TYPE_CHECKING:
    from fdi.modules.llmops import LlmRegistry, PinnedVersions

log = structlog.get_logger(__name__)

TERMINAL: Final = frozenset({"succeeded", "partial", "failed"})
NOT_EXTRACTED: Final = "not_extracted"


class RunNotFound(LookupError):
    pass


class ReportNotFound(LookupError):
    pass


class ReadNotFound(LookupError):
    pass


class RunRejected(ValueError):
    """The run cannot be accepted as asked; the message says why."""


class NothingToRetry(RuntimeError):
    pass


class DraftValue(RuntimeError):
    """The value was read only by a draft run: it is not authoritative and
    cannot be reviewed (ADR-0023)."""


# -- views -----------------------------------------------------------------


@dataclass(frozen=True)
class ReviewView:
    action: str
    value: object
    note: str
    user_id: str
    created_at: datetime


@dataclass(frozen=True)
class ValueView:
    """One Field's value in one Report, as an Invitee sees it."""

    field_id: str
    status: str
    value: object
    value_as_read: object
    confidence: float | None
    basis: str | None
    read_id: str | None
    provenance: Mapping[str, object]
    problems: tuple[str, ...]
    review: ReviewView | None
    derived_from: tuple[str, ...] = ()
    missing_inputs: tuple[str, ...] = ()
    error: str | None = None
    read_at: datetime | None = None
    stale: bool = False


@dataclass(frozen=True)
class FieldColumn:
    field_id: str
    name: str
    tag: str | None
    origin: str
    data_type: str
    unit: str | None


@dataclass(frozen=True)
class ReportRow:
    doc_id: str
    doc_key: str | None
    fiscal_year: str | None
    company_id: str | None
    values: tuple[ValueView, ...]


@dataclass(frozen=True)
class ResultTable:
    schema_id: str
    version: int | None  # None: a draft run's results
    columns: tuple[FieldColumn, ...]
    rows: tuple[ReportRow, ...]
    is_draft: bool = False


@dataclass(frozen=True)
class RunReportView:
    doc_id: str
    status: str
    counts: Mapping[str, int]
    error: str | None


@dataclass(frozen=True)
class RunSummary:
    """What a runs list shows per run (#87), over the Fields it reads (not
    derived ones): `filled` -- a value was read; `missing` -- none was
    (not in the Report, failed, or not read yet); `low_confidence` -- read
    with a confidence under the version's review threshold (or none).
    `reports_done` of `reports` have finished: the run's progress."""

    filled: int = 0
    missing: int = 0
    low_confidence: int = 0
    reports: int = 0
    reports_done: int = 0


@dataclass(frozen=True)
class RunView:
    id: str
    schema_id: str
    version: int | None  # None: a draft run
    status: str
    field_ids: tuple[str, ...] | None
    forced_field_ids: tuple[str, ...]
    counts: Mapping[str, int]
    reports: tuple[RunReportView, ...]
    retry_of: str | None
    api_job_id: str | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    is_draft: bool = False
    draft_revision: int | None = None
    draft_base_version: int | None = None
    user_id: str = ""
    started_by_email: str | None = None
    summary: RunSummary = field(default_factory=RunSummary)


@dataclass(frozen=True)
class CompareValue:
    value: object
    status: str
    confidence: float | None
    read_id: str | None


@dataclass(frozen=True)
class CompareCellView:
    doc_id: str
    change: Change
    a: CompareValue | None
    b: CompareValue | None


@dataclass(frozen=True)
class CompareFieldView:
    key: str
    name: str
    tag: str | None
    field_id_a: str | None
    field_id_b: str | None
    matched_by: str | None
    counts: Mapping[str, int]
    cells: tuple[CompareCellView, ...]


@dataclass(frozen=True)
class CompareReport:
    doc_id: str
    doc_key: str | None
    fiscal_year: str | None
    company_id: str | None


@dataclass(frozen=True)
class CompareView:
    """Two runs, Field by Field over the Reports both covered
    (`fdi.modules.extraction.domain.compare` says how Fields match and cells are
    classified)."""

    run_a: RunView
    run_b: RunView
    reports: tuple[CompareReport, ...]
    reports_only_in_a: tuple[str, ...]
    reports_only_in_b: tuple[str, ...]
    totals: Mapping[str, int]
    fields: tuple[CompareFieldView, ...]


@dataclass(frozen=True)
class RetrySpec:
    schema_id: str
    version: int | None
    doc_ids: list[str]
    field_ids: list[str]
    draft_snapshot: Mapping[str, object] | None = None


@dataclass(frozen=True)
class PlanCell:
    doc_id: str
    field_id: str
    action: str
    reason: str


@dataclass(frozen=True)
class PlanView:
    schema_id: str
    version: int | None  # None: a plan for the draft
    cells: tuple[PlanCell, ...]
    summary: Mapping[str, int] = field(default_factory=dict)
    is_draft: bool = False


@dataclass(frozen=True)
class EngineDeps:
    """What executing a run needs beyond the database."""

    store: ArtifactStore
    embedder: EmbeddingClient | None
    vector_store: VectorStore | None
    client: ExtractorClient
    # Registry R2 (spec sec 5.2): `execute_run` pins its prompt and model
    # versions from `registry` once, at start -- unless the caller already
    # holds a pin (`pinned`: an Agent run's own, so its extraction reads with
    # the versions `agent_run.versions` records). Neither: the in-code
    # prompts and the client's own model, as before the registry.
    registry: LlmRegistry | None = None
    pinned: PinnedVersions | None = None
    # Registry R4: prepended to every ledger source the run bills under
    # (`eval_` for an `llm_eval` job's work); "" bills as product spend.
    usage_source_prefix: str = ""


# -- helpers ---------------------------------------------------------------


def _engine_fields(view: VersionView, field_ids: Sequence[str]) -> list[EngineField]:
    groups = {g.key: g for g in view.groups}
    by_id = {f.field_id: f for f in view.fields}
    out: list[EngineField] = []
    for fid in field_ids:
        f = by_id[fid]
        if f.origin == "derived":
            continue
        out.append(EngineField(
            field_id=f.field_id, definition_hash=view.definition_hashes[f.field_id],
            spec=to_field_spec(f, resolve_group(f, groups)),
        ))
    return out


def _review_view(r: ValueReview | None) -> ReviewView | None:
    if r is None:
        return None
    return ReviewView(action=r.action, value=r.value, note=r.note, user_id=r.user_id,
                      created_at=r.created_at)


def _value_view(
    f: FieldDefinition,
    read: FieldRead | None,
    review: ValueReview | None,
    threshold: float,
    *,
    stale: bool = False,
) -> ValueView:
    if read is None:
        return ValueView(field_id=f.field_id, status=NOT_EXTRACTED, value=None,
                         value_as_read=None, confidence=None, basis=None, read_id=None,
                         provenance={}, problems=(), review=None)
    effective: object = read.value
    if review is not None and review.action == "corrected":
        effective = review.value
    elif review is not None and review.action == "rejected":
        effective = None  # the read is wrong and nothing replaces it
    problems = tuple(validate_value(read.value, f))
    status = value_status(
        read_status=read.status, review_action=review.action if review else None,
        problems=problems, confidence=read.confidence, threshold=threshold,
        required=f.required,
    )
    return ValueView(
        field_id=f.field_id, status=status, value=effective, value_as_read=read.value,
        confidence=read.confidence, basis=read.basis, read_id=read.id,
        provenance=dict(read.provenance or {}), problems=problems,
        review=_review_view(review), error=read.error, read_at=read.created_at, stale=stale,
    )


def _with_derived(
    fields: Sequence[FieldDefinition], values: Mapping[str, ValueView]
) -> dict[str, ValueView]:
    """`values` plus every derived Field, computed from the EFFECTIVE values
    of its inputs (`failed`/`not_extracted` inputs count as absent)."""
    by_tag: dict[str, object] = {}
    for f in fields:
        v = values.get(f.field_id)
        if f.tag and f.origin != "derived" and v is not None and v.status not in (
            "failed", NOT_EXTRACTED, "rejected",
        ):
            by_tag[f.tag] = v.value
    out = dict(values)
    for fid, derived in compute_derived(fields, by_tag).items():
        out[fid] = ValueView(
            field_id=fid, status="derived" if derived.value is not None else "not_found",
            value=derived.value, value_as_read=None, confidence=None, basis=None,
            read_id=None, provenance={}, problems=(), review=None,
            derived_from=derived.inputs, missing_inputs=derived.missing,
        )
    return out


def _column(f: FieldDefinition) -> FieldColumn:
    return FieldColumn(field_id=f.field_id, name=f.name, tag=f.tag, origin=f.origin,
                       data_type=f.data_type, unit=f.unit)


def _scalar(value: object) -> object:
    """A cell for CSV: the current period of a {current, prior} pair."""
    if isinstance(value, Mapping):
        return value.get("current")
    return value


def _export_cell(value: object) -> object:
    """A value as an export cell: numbers stay numbers, anything else is
    text guarded against spreadsheet formula injection."""
    v = _scalar(value)
    if v is None:
        return ""
    if isinstance(v, bool):
        return spreadsheet_safe(str(v).lower())
    if isinstance(v, int | float):
        return v
    if isinstance(v, Mapping | list):
        import json

        return spreadsheet_safe(json.dumps(v, ensure_ascii=False, sort_keys=True, default=str))
    return spreadsheet_safe(str(v))


def _run_definition_at(run: ExtractionRun) -> datetime:
    return run.created_at


async def run_definition(session: AsyncSession, run: ExtractionRun) -> VersionView:
    """The Fields a run reads: its published version, or the draft snapshot
    a draft run froze when it started."""
    if run.is_draft:
        assert run.draft_snapshot is not None  # the CHECK guarantees it
        return snapshot_view(run.schema_id, run.draft_snapshot, _run_definition_at(run))
    assert run.schema_version_id is not None
    return await SchemaService(session, None).version_by_id(run.schema_version_id)


def _summarise(
    items: Sequence[tuple[str, str, str, str, str | None, float | None]],
    threshold: float,
) -> tuple[int, int, int]:
    filled = missing = low = 0
    for _run, _doc, action, _outcome, read_status, confidence in items:
        if action == "derive":
            continue
        if read_status == "extracted":
            filled += 1
            if confidence is None or confidence < threshold:
                low += 1
        else:
            missing += 1
    return filled, missing, low


def _compare_value(v: ValueView) -> CompareValue:
    """A read compares by the value AS READ (a review is the Invitee's, not
    the schema's); a derived Field by its computed value."""
    return CompareValue(
        value=v.value_as_read if v.read_id else v.value,
        status=v.status, confidence=v.confidence, read_id=v.read_id,
    )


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
        return PlanView(
            schema_id=schema_id, version=None if use_draft else view.summary.version,
            cells=tuple(PlanCell(i.doc_id, i.field_id, i.action, i.reason) for i in plan.items),
            summary=summary, is_draft=use_draft,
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
        return RetrySpec(version.schema_id, version.version, doc_ids, field_ids)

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
            index = await registry.latest_run(doc_id, "index")
            if index is None or index.status != "done":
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
            filled, missing, low = _summarise(items.get(run.id, []), threshold)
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
        by_cell = {(i.doc_id, i.field_id): i for i in items}
        rows: list[ReportRow] = []
        for report in await self._repo.run_reports(run.id):
            values: dict[str, ValueView] = {}
            for f in fields:
                if f.origin == "derived":
                    continue
                item = by_cell.get((report.doc_id, f.field_id))
                read = reads.get(item.read_id) if item and item.read_id else None
                values[f.field_id] = _value_view(
                    f, read, reviews.get(read.id) if read else None, view.review_threshold
                )
            rows.append(await self._row(report.doc_id, fields, values))
        return ResultTable(schema_id=view.schema_id,
                           version=None if run.is_draft else view.summary.version,
                           columns=tuple(_column(f) for f in fields), rows=tuple(rows),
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
                ca, cb = (_compare_value(va) if va else None), (
                    _compare_value(vb) if vb else None)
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
        values: dict[str, ValueView] = {}
        for f in extracted:
            read = best.get(f.field_id)
            stale = bool(read and engine and (
                read.prompt_version != engine.prompt_version
                or read.retrieval_version != engine.retrieval_version
                or read.model != engine.model
            ))
            values[f.field_id] = _value_view(
                f, read, reviews.get(read.id) if read else None, view.review_threshold,
                stale=stale,
            )
        row = await self._row(doc_id, list(view.fields), values)
        return ResultTable(schema_id=view.schema_id, version=view.summary.version,
                           columns=tuple(_column(f) for f in view.fields), rows=(row,))

    async def _row(
        self, doc_id: str, fields: Sequence[FieldDefinition], values: Mapping[str, ValueView]
    ) -> ReportRow:
        doc = await DocumentRepository(self._s).get(doc_id)
        full = _with_derived(fields, values)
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
                *(_export_cell(by_id[c.field_id].value) if c.field_id in by_id else ""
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
        review = await self._repo.add_review(
            read_id=read_id, action=action,
            value=value if action == "corrected" else None, note=note, user_id=self._user,
        )
        if f is None:
            f = FieldDefinition(field_id=read.field_id, name=read.field_id,
                                data_type="text", instructions="")
        return _value_view(f, read, review, threshold)

    async def read_history(self, read_id: str) -> list[ReviewView]:
        if await self._repo.get_read(read_id) is None:
            raise ReadNotFound(f"extracted value {read_id} not found")
        return [v for r in await self._repo.reviews_of(read_id)
                if (v := _review_view(r)) is not None]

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


# -- execution (the worker) ------------------------------------------------------


async def execute_run(
    run_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    deps: EngineDeps,
    api_job_id: str | None = None,
    correlation_id: str | None = None,
) -> dict[str, object]:
    """Run `run_id` to a terminal status and return its summary (the job's
    result). See the module docstring for the redelivery contract.

    One `extraction.run` span (LLM observability O4, spec §5.6): a trace root
    when the worker runs it -- `extraction.run` in Langfuse, its session the
    run -- and a child of the tool call when an agent's `run_extraction`
    does. Its `extract.field` model calls hang under it."""
    user_id: str | None = None
    draft: bool | None = None
    async with session_factory() as s:
        found = await ExtractionRepository(s).get_run(run_id)
        if found is not None:
            user_id, draft = found.user_id, bool(found.is_draft)
        await s.rollback()
    if deps.pinned is None and deps.registry is not None:
        deps = replace(deps, pinned=await deps.registry.pin())  # once per run
    with (tracing.bind(extraction_run_id=run_id, correlation_id=correlation_id,
                       user_id=user_id),
          tracing.span("extraction.run", {"fdi.draft": draft}) as span):
        summary = await _execute_run(run_id, session_factory=session_factory, deps=deps,
                                     api_job_id=api_job_id, correlation_id=correlation_id)
        tracing.set_attributes(span, {"fdi.status": str(summary.get("status") or "")})
        return summary


async def _execute_run(
    run_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    deps: EngineDeps,
    api_job_id: str | None,
    correlation_id: str | None,
) -> dict[str, object]:
    async with session_factory() as s:
        repo = ExtractionRepository(s)
        run = await repo.get_run(run_id)
        if run is None:
            raise RunNotFound(f"extraction run {run_id} not found")
        if run.status in TERMINAL:
            return {"run_id": run_id, "status": run.status, "counts": dict(run.counts)}
        view = await run_definition(s, run)
        selected = list(run.field_ids or [f.field_id for f in view.fields])
        forced = set(run.forced_field_ids)
        reports = [(r.doc_id, r.status) for r in await repo.run_reports(run_id)]
        run_user = run.user_id
        await repo.set_run_status(run_id, status="running", started=run.started_at is None)
        await s.commit()

    engine_fields = _engine_fields(view, selected)
    derived_ids = [f.field_id for f in view.fields
                   if f.field_id in set(selected) and f.origin == "derived"]
    totals: dict[str, int] = {}
    report_statuses: list[str] = []
    for doc_id, status in reports:
        if status in TERMINAL:
            report_statuses.append(status)
            continue
        try:
            status, counts, error = await _execute_report(
                run_id, doc_id, session_factory=session_factory, deps=deps,
                fields=engine_fields, derived_ids=derived_ids, forced=forced,
                api_job_id=api_job_id, correlation_id=correlation_id, user_id=run_user,
            )
        except Exception as exc:  # noqa: BLE001 - one Report must not sink the run
            log.exception("extraction_run.report_crashed", run_id=run_id, doc_id=doc_id)
            status, counts, error = "failed", {}, f"{type(exc).__name__}: {exc}"
        async with session_factory() as s:
            await ExtractionRepository(s).set_report_status(
                run_id, doc_id, status=status, counts=counts, error=error
            )
            await s.commit()
        report_statuses.append(status)
        for k, v in counts.items():
            totals[k] = totals.get(k, 0) + v

    async with session_factory() as s:
        repo = ExtractionRepository(s)
        if not report_statuses or all(st == "failed" for st in report_statuses):
            final = "failed"
        elif all(st == "succeeded" for st in report_statuses):
            final = "succeeded"
        else:
            final = "partial"
        # Totals over EVERY Report, including ones a previous delivery finished.
        all_totals: dict[str, int] = {}
        for r in await repo.run_reports(run_id):
            for k, v in r.counts.items():
                all_totals[k] = all_totals.get(k, 0) + v
        await repo.set_run_status(run_id, status=final, counts=all_totals, finished=True)
        await s.commit()
    log.info("extraction_run.finished", run_id=run_id, status=final, counts=all_totals)
    return {"run_id": run_id, "status": final, "counts": all_totals}


async def _execute_report(
    run_id: str,
    doc_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    deps: EngineDeps,
    fields: Sequence[EngineField],
    derived_ids: Sequence[str],
    forced: set[str],
    api_job_id: str | None,
    correlation_id: str | None,
    user_id: str | None = None,
) -> tuple[str, dict[str, int], str | None]:
    async with session_factory() as s:
        repo = ExtractionRepository(s)
        await repo.set_report_status(run_id, doc_id, status="running", counts={})
        await s.commit()
        doc = await DocumentRepository(s).get(doc_id)
        if doc is None or doc.doc_key is None or doc.version is None:
            return "failed", {}, "the report no longer exists"
        # Forced Fields this run already re-read (a lost delivery) are not
        # forced again: the redelivery must not pay twice.
        already = {
            r.field_id for r in await repo.live_reads([doc_id], sorted(forced))
            if r.run_id == run_id
        }
        ctx = ExtractContext(
            session=s, store=deps.store, embedder=deps.embedder,
            vector_store=deps.vector_store, doc_id=doc_id, doc_key=doc.doc_key,
            version=doc.version, correlation_id=correlation_id, api_job_id=api_job_id,
            user_id=user_id, pinned=deps.pinned,
            usage_source_prefix=deps.usage_source_prefix,
        )
        results = await extract_fields(
            ctx=ctx, fields=fields, client=deps.client, forced=forced - already,
            run_id=run_id,
        ) if fields else []
        outcomes: dict[str, tuple[str, str | None]] = {}
        items: list[dict[str, object]] = []
        counts: dict[str, int] = {}
        for r in results:
            # A read this very run stored (a lost delivery) is its own work.
            reused = r.action == "reuse" and r.read.run_id != run_id
            outcome = "reused" if reused else r.read.status
            outcomes[r.field_id] = (outcome, r.read.id)
            items.append({"run_id": run_id, "doc_id": doc_id, "field_id": r.field_id,
                          "action": r.action if outcome == "reused" else "extract",
                          "reason": r.reason, "outcome": "pending", "read_id": None})
            counts[outcome] = counts.get(outcome, 0) + 1
        for fid in derived_ids:
            items.append({"run_id": run_id, "doc_id": doc_id, "field_id": fid,
                          "action": "derive", "reason": "derived", "outcome": "derived",
                          "read_id": None})
            counts["derived"] = counts.get("derived", 0) + 1
        await repo.add_items(items)
        await repo.set_item_outcomes(run_id, doc_id, outcomes)
        await s.commit()
    attempted = [o for o, _ in outcomes.values() if o != "reused"]
    failed = counts.get("failed", 0)
    if failed and failed == len(attempted) and not counts.get("reused"):
        return "failed", counts, f"{failed} Field(s) could not be read"
    if failed:
        return "partial", counts, f"{failed} Field(s) could not be read"
    return "succeeded", counts, None


# --------------------------------------------------------------------------
# The `extraction` API job (S3; R3.2: registered with the generic job runner).
# --------------------------------------------------------------------------

# The job runner's logger: this handler's lines read as they did when it
# lived in the runner.
_job_log = structlog.get_logger("fdi.modules.jobs.service")


class ExtractionJobServices(Protocol):
    """The slice of a job's services an `extraction` job reads."""

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]: ...
    @property
    def store(self) -> ArtifactStore: ...
    @property
    def embedder(self) -> EmbeddingClient | None: ...
    @property
    def vector_store(self) -> VectorStore | None: ...
    @property
    def extractor_client(self) -> ExtractorClient | None: ...
    # Registry R2: an Extraction run pins its prompt and model versions from
    # it at start; None reads with the in-code prompts and the client's model.
    @property
    def llm_registry(self) -> LlmRegistry | None: ...


async def _extraction(params: dict[str, object], services: ExtractionJobServices,
                      ref: JobRef) -> object:
    """An Extraction run (S3): `params` carries only its id -- what to read
    is on the run row, recorded when it was accepted."""
    run_id = str(params["run_id"])
    if services.extractor_client is None:
        error = "extraction is not configured: missing extractor_client"
        async with services.session_factory() as s:
            await ExtractionRepository(s).set_run_status(
                run_id, status="failed", error=error, finished=True
            )
            await s.commit()
        raise JobRejected(error)
    try:
        return await execute_run(
            run_id, session_factory=services.session_factory,
            deps=EngineDeps(
                store=services.store, embedder=services.embedder,
                vector_store=services.vector_store, client=services.extractor_client,
                registry=services.llm_registry,
            ),
            api_job_id=ref.job_id, correlation_id=ref.correlation_id,
        )
    except RunNotFound as exc:
        raise JobRejected(str(exc)) from exc
    except Exception as exc:
        # The job is about to be marked failed (terminal), so no redelivery
        # will ever finish this run: fail it too, so it can be retried.
        try:
            async with services.session_factory() as s:
                await ExtractionRepository(s).set_run_status(
                    run_id, status="failed", error=f"{type(exc).__name__}: {exc}",
                    finished=True,
                )
                await s.commit()
        except Exception as record_exc:  # noqa: BLE001 -- must not mask the cause
            _job_log.error("extraction_run.mark_failed_failed", run_id=run_id,
                           error=repr(record_exc))
        raise


def register_job_handlers(registry: JobHandlerRegistry) -> None:
    registry.register("extraction", _extraction)
