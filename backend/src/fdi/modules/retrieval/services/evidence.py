"""The Retrieval service's request and its Evidence package (S4): the
explicit-scope request `RetrievalService.retrieve` takes (Scope, structural
targets, paths, channels) and validates before any I/O, the package it returns
(Evidence, Report outcomes, path outcomes, the Fiscal-year grouping), and the
JSON bodies the API serves them as.

Cut out of `fdi.modules.retrieval.services.unified`; the
bodies are verbatim.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, Final, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from fdi.modules.documents.domain.semantic import SectionType
from fdi.modules.facts.domain.evidence import (
    Basis,
    Evidence,
    EvidenceKind,
    FiscalYearGroup,
    ReportMeta,
    ReportOutcome,
    RetrievalPath,
    evidence_body,
    parse_evidence_id,
)
from fdi.modules.facts.domain.fog.statements import STATEMENT_ANCHORS

# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------

_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
DocId = Annotated[str, StringConstraints(pattern=_ID_PATTERN)]
DocKey = Annotated[str, StringConstraints(min_length=1, max_length=256)]
# "FY2025-26" (an April-March year) or "FY2025" (a calendar year) -- the only
# labels the issuer stage and an Invitee's correction ever store.
FiscalYear = Annotated[str, StringConstraints(pattern=r"^FY\d{4}(-\d{2})?$")]
StatementName = Literal["balance_sheet", "profit_and_loss", "cash_flow"]
assert set(get_args(StatementName)) == set(STATEMENT_ANCHORS)

Channel = Literal["dense", "bm25"]

# The most Evidence one hybrid request returns. The pre-S4 routes took any k;
# `legacy_search` clamps to this rather than refuse.
MAX_K = 200


class Scope(BaseModel):
    """What a request may see. Every dimension narrows; none widens.

    Without `all_versions`, every Report contributes its LATEST version only
    (a superseded upload never doubles up); name a version explicitly with
    one `doc_key` + `version`, or with `doc_ids`. `bases` is exact:
    `["consolidated"]` excludes text outside every basis region, which is
    `unknown` -- ask for `["consolidated", "unknown"]` to keep it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    company_id: DocId | None = None
    doc_keys: tuple[DocKey, ...] = Field(default=(), max_length=50)
    doc_ids: tuple[DocId, ...] = Field(default=(), max_length=1000)
    version: int | None = Field(default=None, ge=1)
    fiscal_years: tuple[FiscalYear, ...] = Field(default=(), max_length=30)
    bases: tuple[Basis, ...] = ()
    section_types: tuple[SectionType, ...] = ()
    kinds: tuple[EvidenceKind, ...] = ()
    all_versions: bool = False

    @model_validator(mode="after")
    def _version_names_one_report(self) -> Scope:
        if self.version is not None and len(self.doc_keys) != 1:
            raise ValueError("`version` needs exactly one doc_key")
        return self

    @property
    def is_unscoped(self) -> bool:
        return not (self.company_id or self.doc_keys or self.doc_ids or self.fiscal_years)


# The Evidence kinds whose cited notes `RetrievalService.note_references`
# follows: a line itself, or what names a line -- a table (all its lines), a
# cell (its row's line), a fact (the line its value was read from).
NOTE_REFERENCE_KINDS: frozenset[EvidenceKind] = frozenset({
    EvidenceKind.LINE_ITEM, EvidenceKind.TABLE, EvidenceKind.TABLE_CELL, EvidenceKind.FACT})

StructuralTargetKind = Literal["statement", "note", "table", "page", "section", "references"]


class StructuralTarget(BaseModel):
    """One structural lookup, applied to every scoped Report.

    statement: `statement` (+ scope bases) -> the statement's whole table.
    note: `note_ref` and/or `title` (case-insensitive substring) -> the note.
    table / page / section: `index` (table index, 1-based page, section index).
    references: `evidence_id` of a statement or note line -> the notes it
    cites (FOG REFERENCES edges)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target: StructuralTargetKind
    statement: StatementName | None = None
    note_ref: Annotated[str, StringConstraints(pattern=r"^[^\s:]{1,64}$")] | None = None
    title: Annotated[str, StringConstraints(min_length=2, max_length=200)] | None = None
    index: int | None = Field(default=None, ge=0, le=1_000_000)
    evidence_id: Annotated[str, StringConstraints(max_length=512)] | None = None

    @model_validator(mode="after")
    def _has_what_it_needs(self) -> StructuralTarget:
        need: dict[str, bool] = {
            "statement": self.statement is not None,
            "note": self.note_ref is not None or self.title is not None,
            "table": self.index is not None,
            "page": self.index is not None and self.index >= 1,
            "section": self.index is not None,
            "references": (
                (ref := parse_evidence_id(self.evidence_id)) is not None
                and ref.kind is EvidenceKind.LINE_ITEM
            ),
        }
        if not need[self.target]:
            raise ValueError(f"structural target {self.target!r} is missing its locator")
        return self


class RetrievalRequest(BaseModel):
    """A retrieval request. `paths` empty means `auto`: hybrid for free
    text, structured for a concept, structural for targets (plus expansion
    of the top table hits), cross_document when a Company or several Fiscal
    years resolve to more than one Report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    query: Annotated[str, StringConstraints(max_length=4000)] | None = None
    concept: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")] | None = None
    scope: Scope = Field(default_factory=Scope)
    paths: tuple[RetrievalPath, ...] = ()
    targets: tuple[StructuralTarget, ...] = Field(default=(), max_length=20)
    k: int = Field(default=10, ge=1, le=MAX_K)
    expand: bool = True
    channels: tuple[Channel, ...] = ("dense", "bm25")

    @model_validator(mode="after")
    def _asks_something(self) -> RetrievalRequest:
        has_query = bool(self.query and self.query.strip())
        if not (has_query or self.concept or self.targets):
            raise ValueError("a request needs a query, a concept or structural targets")
        paths = set(self.paths)
        if RetrievalPath.HYBRID in paths and not has_query:
            raise ValueError("the hybrid path needs a query")
        if RetrievalPath.STRUCTURED in paths and not self.concept:
            raise ValueError("the structured path needs a concept")
        if RetrievalPath.STRUCTURAL in paths and not self.targets:
            raise ValueError("the structural path needs targets")
        if RetrievalPath.CROSS_DOCUMENT in paths and not (has_query or self.concept):
            raise ValueError("the cross_document path needs a query or a concept")
        if not self.channels:
            raise ValueError("at least one hybrid channel is required")
        return self


# ---------------------------------------------------------------------------
# Package
# ---------------------------------------------------------------------------

PathStatus = Literal["ok", "degraded", "skipped"]


@dataclass(frozen=True)
class PathOutcome:
    path: str
    status: PathStatus
    reason: str | None = None
    evidence_count: int = 0


TOP_PAGES: Final = 10


def top_pages(evidence: Sequence[Evidence], limit: int = TOP_PAGES) -> list[str]:
    """The first `limit` distinct `doc_key:page` (doc id when the Report has
    no key) of the Evidence, in rank order."""
    out: dict[str, None] = {}
    for e in evidence:
        if e.page is None:
            continue
        out.setdefault(f"{e.report.doc_key or e.report.doc_id}:{e.page}")
        if len(out) >= limit:
            break
    return list(out)


@dataclass(frozen=True)
class EvidencePackage:
    """What `retrieve` returns: the Evidence (structured facts, then
    structural lookups, then hybrid hits, each Evidence once), the scoped
    Reports with their status, which paths ran and how, and -- for a
    cross-document request -- the Evidence grouped by Fiscal year."""

    evidence: tuple[Evidence, ...]
    reports: tuple[ReportOutcome, ...]
    paths: tuple[PathOutcome, ...]
    by_fiscal_year: tuple[FiscalYearGroup, ...] | None = None

    def path(self, name: str) -> PathOutcome | None:
        return next((p for p in self.paths if p.path == name), None)


@dataclass(frozen=True)
class InspectedEvidence:
    """One Evidence with its full context: the whole section, the whole
    table grid with headers, the page, the note -- enough to check a claim
    against the source rather than a snippet."""

    evidence: Evidence
    context: Mapping[str, object] = field(default_factory=dict)


def _meta_body(r: ReportMeta) -> dict[str, object]:
    return {
        "doc_id": r.doc_id, "doc_key": r.doc_key, "version": r.version,
        "company_id": r.company_id, "fiscal_year": r.fiscal_year,
    }


def _outcome_body(o: ReportOutcome) -> dict[str, object]:
    return {**_meta_body(o.report), "status": o.status.value, "evidence_count": o.evidence_count}


def package_body(p: EvidencePackage) -> dict[str, object]:
    return {
        "evidence": [evidence_body(e) for e in p.evidence],
        "reports": [_outcome_body(o) for o in p.reports],
        "paths": [
            {"path": o.path, "status": o.status, "reason": o.reason,
             "evidence_count": o.evidence_count}
            for o in p.paths
        ],
        "by_fiscal_year": None if p.by_fiscal_year is None else [
            {
                "fiscal_year": g.fiscal_year,
                "reports": [_outcome_body(o) for o in g.reports],
                "evidence_ids": [e.evidence_id for e in g.evidence],
            }
            for g in p.by_fiscal_year
        ],
    }


def inspected_body(i: InspectedEvidence) -> dict[str, object]:
    return {"evidence": evidence_body(i.evidence), "context": dict(i.context)}
