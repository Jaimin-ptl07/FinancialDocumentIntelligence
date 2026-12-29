"""What an Extraction run and its Extracted values look like to an Invitee: the
run statuses, the errors the service raises, the views (runs, values, results,
comparisons, plans) and the helpers that build them -- values are judged when
shown (`fdi.modules.extraction.domain.values`), never stored. Cut out of
`fdi.modules.extraction.services.runs`; bodies verbatim."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Final

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.audit.domain.events import spreadsheet_safe
from fdi.modules.extraction.domain.batches import formula_paths
from fdi.modules.extraction.domain.compare import Change
from fdi.modules.extraction.domain.schema.definitions import NUMERIC_DATA_TYPES, FieldDefinition
from fdi.modules.extraction.domain.schema.hashing import resolve_group, to_field_spec
from fdi.modules.extraction.domain.value_checks import (
    CURRENT_TAX,
    current_tax_problem,
    quotation_problems,
)
from fdi.modules.extraction.domain.values import compute_derived, validate_value, value_status
from fdi.modules.extraction.models import ExtractionRun, FieldRead, ValueCorrection, ValueReview
from fdi.modules.extraction.services.extractor.orchestrator import EngineField
from fdi.modules.extraction.services.extractor.prompting import ExtractorClient
from fdi.modules.extraction.services.schema_values import VersionView, snapshot_view
from fdi.modules.extraction.services.schemas import SchemaService
from fdi.modules.retrieval import EmbeddingClient, VectorStore

if TYPE_CHECKING:
    from fdi.modules.llmops import LlmRegistry, PinnedVersions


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
class CorrectionView:
    """A correction that is not in effect: Atlas has not allowed it yet
    (`waiting`), or it was refused (ADR-0029)."""

    id: str
    value: object
    note: str
    user_id: str
    status: str
    reason: str | None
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
    correction: CorrectionView | None = None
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
    # Forced Fields whose re-read failed: their earlier value is still the
    # live one, so a retry that did not force them would only show it again.
    forced_field_ids: tuple[str, ...] = ()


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
    # Model calls: when every reply is complete, and the most follow-ups allow.
    model_calls: int = 0
    max_model_calls: int = 0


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
    # Raises `LeaseLost` once another worker has taken this work over: checked
    # before every model call and before a status is written.
    still_ours: Callable[[], None] = lambda: None


# -- helpers ---------------------------------------------------------------


def to_engine_fields(view: VersionView, field_ids: Sequence[str]) -> list[EngineField]:
    groups = {g.key: g for g in view.groups}
    by_id = {f.field_id: f for f in view.fields}
    paths = formula_paths(view.fields)
    out: list[EngineField] = []
    for fid in field_ids:
        f = by_id[fid]
        if f.origin == "derived":
            continue
        out.append(EngineField(
            field_id=f.field_id, definition_hash=view.definition_hashes[f.field_id],
            spec=replace(to_field_spec(f, resolve_group(f, groups)),
                         formula_path=paths[fid]),
        ))
    return out


def review_view(r: ValueReview | None) -> ReviewView | None:
    if r is None:
        return None
    return ReviewView(action=r.action, value=r.value, note=r.note, user_id=r.user_id,
                      created_at=r.created_at)


def correction_view(
    c: ValueCorrection | None, review: ValueReview | None
) -> CorrectionView | None:
    """None once it is in effect, or a later review has replaced a refused one."""
    if c is None or c.status == "applied":
        return None
    if c.status == "refused" and review is not None and review.created_at > c.created_at:
        return None
    return CorrectionView(id=c.id, value=c.value, note=c.note, user_id=c.user_id,
                          status=c.status, reason=c.reason, created_at=c.created_at)


def value_view(
    f: FieldDefinition,
    read: FieldRead | None,
    review: ValueReview | None,
    threshold: float,
    *,
    stale: bool = False,
    correction: ValueCorrection | None = None,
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
    provenance = dict(read.provenance or {})
    problems = tuple(validate_value(read.value, f))
    if f.data_type in NUMERIC_DATA_TYPES:
        problems += tuple(quotation_problems(read.value, provenance.get("snippet")))
    status = value_status(
        read_status=read.status, review_action=review.action if review else None,
        problems=problems, confidence=read.confidence, threshold=threshold,
        required=f.required,
    )
    return ValueView(
        field_id=f.field_id, status=status, value=effective, value_as_read=read.value,
        confidence=read.confidence, basis=read.basis, read_id=read.id,
        provenance=provenance, problems=problems,
        review=review_view(review), error=read.error, read_at=read.created_at, stale=stale,
        correction=correction_view(correction, review),
    )


def _effective_by_tag(
    fields: Sequence[FieldDefinition], values: Mapping[str, ValueView]
) -> dict[str, object]:
    """The effective value per tag of the Fields that were read
    (`failed`/`not_extracted`/`rejected` ones count as absent)."""
    by_tag: dict[str, object] = {}
    for f in fields:
        v = values.get(f.field_id)
        if f.tag and f.origin != "derived" and v is not None and v.status not in (
            "failed", NOT_EXTRACTED, "rejected",
        ):
            by_tag[f.tag] = v.value
    return by_tag


def with_tax_check(
    fields: Sequence[FieldDefinition], values: Mapping[str, ValueView]
) -> dict[str, ValueView]:
    """`values` of one Report, its current tax in need of review when the
    other tax lines contradict it. One an Invitee has reviewed is left alone."""
    out = dict(values)
    problem = current_tax_problem(_effective_by_tag(fields, values))
    for f in fields:
        v = values.get(f.field_id)
        if problem and f.tag == CURRENT_TAX and v is not None and v.status in (
            "extracted", "needs_review",
        ):
            out[f.field_id] = replace(v, status="needs_review", problems=(*v.problems, problem))
    return out


def with_derived(
    fields: Sequence[FieldDefinition], values: Mapping[str, ValueView]
) -> dict[str, ValueView]:
    """`values` plus every derived Field, computed from the EFFECTIVE values
    of its inputs."""
    by_tag = _effective_by_tag(fields, values)
    out = dict(values)
    for fid, derived in compute_derived(fields, by_tag).items():
        out[fid] = ValueView(
            field_id=fid, status="derived" if derived.value is not None else "not_found",
            value=derived.value, value_as_read=None, confidence=None, basis=None,
            read_id=None, provenance={}, problems=(), review=None,
            derived_from=derived.inputs, missing_inputs=derived.missing,
        )
    return out


def column(f: FieldDefinition) -> FieldColumn:
    return FieldColumn(field_id=f.field_id, name=f.name, tag=f.tag, origin=f.origin,
                       data_type=f.data_type, unit=f.unit)


def _scalar(value: object) -> object:
    """A cell for CSV: the current period of a {current, prior} pair."""
    if isinstance(value, Mapping):
        return value.get("current")
    return value


def export_cell(value: object) -> object:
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


def summarise(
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


def compare_value(v: ValueView) -> CompareValue:
    """A read compares by the value AS READ (a review is the Invitee's, not
    the schema's); a derived Field by its computed value."""
    return CompareValue(
        value=v.value_as_read if v.read_id else v.value,
        status=v.status, confidence=v.confidence, read_id=v.read_id,
    )
