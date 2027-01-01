"""The Financial fact service (S5, ADR-0006): one interface over Financial
facts, their Observations and the Calculation engine.

Two jobs:

* **project a Report** -- read its graph, reasoning and OCR artifacts and its
  Invitees' reviewed Extracted values, turn them into Observations and
  validation results (`fdi.modules.facts.domain.projection`, pure), store them, and
  re-derive its Company's Financial facts (`fdi.modules.facts.domain.financial_facts`, pure).
  Called by the `facts` step, which follows the reasoning and the filing and is
  asked for again when a Report's Company or Fiscal year changes, and by
  `fdi-facts backfill`. Projecting unchanged
  inputs again is a no-op, and projecting a Report twice never duplicates a
  row: Observation ids are derived from their identity.
* **answer** -- facts with their Observations, validation results and gaps
  for Company x Concepts x Fiscal years x basis; the history of a Company; a
  Metric; and comparisons, through the deterministic Calculation engine.

Only the projection writes these tables. A Company's facts are re-derived in
the same transaction that changes its Observations, under a row lock on the
Company, so two Reports of one Company projected at once cannot interleave.

That transaction also holds the Report's lock, so what an Invitee corrects while a
projection is being made is seen before it is written. Steps, requests and corrections
take the Report's lock first and may then wait for a Company, so here, where the Companies
come first, the Report's is only tried: a transaction that never waits for it cannot
deadlock on it. Deleting a Report takes it too, once its files and search entries are gone,
and then the Companies whose facts go with it.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final, cast

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.companies import CompanyRepository, EraseContext, ReportEraseHook, ReportEraseHooks
from fdi.modules.documents import LeaseCheck, RegistryRepository
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.facts.domain.calculation import (
    CATALOGUE,
    Metric,
    MetricResult,
    Verdict,
    calculate,
    comparability,
)
from fdi.modules.facts.domain.concept_search import search_concepts
from fdi.modules.facts.domain.financial_facts import (
    Column,
    Concept,
    FinancialFact,
    GapReason,
    Observation,
    PeriodKind,
    Source,
    Validation,
    concepts_from_schema,
    gap_reason,
    previous_fiscal_year,
    select_facts,
)
from fdi.modules.facts.domain.fog.compose import read_formulas
from fdi.modules.facts.domain.projection import (
    PROJECTION_VERSION,
    ExtractedValue,
    Projection,
    ReportIdentity,
    ValidationResult,
    project_report,
)
from fdi.modules.facts.domain.projection_inputs import PROJECTION_STAGES, projection_runs
from fdi.modules.facts.models import (
    ConceptRow,
    FinancialFactRow,
    FinancialObservationRow,
    FinancialProjection,
    FinancialValidationRow,
)
from fdi.modules.facts.repository import reviewed_extracted_values
from fdi.shared.hashing import sha256_hex
from fdi.shared.reporting_unit import ReportingUnit
from fdi.shared.serialization import canonical_json_bytes

log = structlog.get_logger(__name__)

# Why a Report's figures are not used until an Invitee settles it: it contradicts its
# Company's CIN (UX2, #83), another Report holds its Fiscal year (ADR-0020), or nobody
# could tell whose it is.
AWAITING_CONFIRMATION: Final = "awaiting confirmation"

# Before a projection that could not be written is tried again.
WRITE_RETRY_SECONDS: Final = 0.2

_ID_NAMESPACE: Final = uuid.UUID("5d0e6f43-6a3b-4c0f-9a1e-3f0b9c8e5a21")


def _stable_id(*parts: object) -> str:
    return str(uuid.uuid5(_ID_NAMESPACE, "|".join(str(p) for p in parts)))


def observation_id(o: Observation) -> str:
    return _stable_id("obs", *o.identity)


def next_fiscal_year(label: str) -> str | None:
    """The Fiscal year after `label` (FY2024-25 -> FY2025-26), the inverse of
    `previous_fiscal_year`. None for an unrecognised label."""
    if label.startswith("FY") and len(label) == 9 and label[6] == "-":
        try:
            start = int(label[2:6]) + 1
        except ValueError:
            return None
        return f"FY{start}-{(start + 1) % 100:02d}"
    if label.startswith("FY") and len(label) == 6 and label[2:].isdigit():
        return f"FY{int(label[2:]) + 1}"
    return None


# -- row <-> core -------------------------------------------------------------


def _to_row(o: Observation) -> FinancialObservationRow:
    return FinancialObservationRow(
        id=observation_id(o), doc_id=o.doc_id, company_id=o.company_id, basis=o.basis,
        concept=o.concept, fiscal_year=o.fiscal_year, report_column=o.column.value,
        source=o.source.value, doc_key=o.doc_key, version=o.version,
        report_fiscal_year=o.report_fiscal_year, value=o.value, printed=o.printed,
        currency=o.unit.currency, scale=o.unit.scale, unit=o.unit.label,
        unit_printed=o.unit.printed, unit_source=o.unit.source, normalised=o.normalised,
        period_kind=o.period_kind.value, period_end=o.period_end, label=o.label,
        line_item=o.line_item, page=o.page, table_index=o.table_index,
        evidence_id=o.evidence_id, validation=o.validation.value, confidence=o.confidence,
        inputs=list(o.inputs), extracted_value_id=o.extracted_value_id,
    )


def _from_row(r: FinancialObservationRow) -> Observation:
    return Observation(
        doc_id=r.doc_id, doc_key=r.doc_key, version=r.version,
        report_fiscal_year=r.report_fiscal_year, company_id=r.company_id, basis=r.basis,
        concept=r.concept, fiscal_year=r.fiscal_year, column=Column(r.report_column),
        source=Source(r.source),
        # NUMERIC comes back as Decimal with the stored exponent: "2681.75"
        # stays two places, which is what rounding tolerance reads.
        value=r.value, printed=r.printed,
        unit=ReportingUnit(r.currency, Decimal(r.scale), r.unit, r.unit_printed,
                           r.unit_source),
        period_kind=PeriodKind(r.period_kind), period_end=r.period_end, label=r.label,
        line_item=r.line_item, page=r.page, table_index=r.table_index,
        evidence_id=r.evidence_id, validation=Validation(r.validation),
        confidence=r.confidence, inputs=tuple(r.inputs or ()),
        extracted_value_id=r.extracted_value_id,
    )


def _validation_row(v: ValidationResult) -> FinancialValidationRow:
    return FinancialValidationRow(
        id=_stable_id("val", v.doc_id, v.basis, v.rule_id), doc_id=v.doc_id,
        basis=v.basis, rule_id=v.rule_id, kind=v.kind, severity=v.severity,
        passed=v.passed, tags=list(v.tags), expected=v.expected, actual=v.actual,
        delta=v.delta, tolerance=v.tolerance,
    )


def _fact_row(f: FinancialFact) -> FinancialFactRow:
    return FinancialFactRow(
        id=_stable_id("fact", *f.key), company_id=f.company_id, concept=f.concept,
        fiscal_year=f.fiscal_year, basis=f.basis, status=f.status.value,
        selected_observation_id=observation_id(f.selected), value=f.value,
        normalised=f.normalised, unit=f.unit.label, restated=f.restated,
        restatement_original_id=(
            observation_id(f.restatement.original) if f.restatement else None),
        disagreement_original_id=(
            observation_id(f.disagreement.original) if f.disagreement else None),
        derived_observation_id=observation_id(f.derived) if f.derived else None,
        observation_ids=[observation_id(o) for o in f.observations],
    )


# -- results ------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectionOutcome:
    doc_id: str
    status: str                 # "projected" | "unchanged" | "skipped"
    reason: str = ""
    observations: int = 0
    companies: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Inputs:
    """What one projection of a Report is made from, read at one moment. `key` covers all
    of it; `projected` is what the last projection left."""

    report: ReportIdentity
    runs: Mapping[str, CompletedRun | None]
    concepts: Mapping[str, Concept]
    extracted: Sequence[ExtractedValue]
    skip_reason: str
    key: str
    projected: FinancialProjection | None
    projected_company: str | None


@dataclass(frozen=True)
class Gap:
    concept: str
    fiscal_year: str
    basis: str
    reason: GapReason


@dataclass(frozen=True)
class FactsResult:
    company_id: str
    basis: str
    facts: tuple[FinancialFact, ...]
    gaps: tuple[Gap, ...]
    validations: Mapping[str, tuple[FinancialValidationRow, ...]] = field(
        default_factory=dict)   # keyed by observation id


class FinancialFactsError(ValueError):
    """A request the service cannot serve (unknown Metric, unknown Company)."""


class ArtifactUnreadable(RuntimeError):
    """A Report's stored result could not be read. Its facts stay as they are."""


@dataclass
class _Corpus:
    """One Company x basis worth of Observations, read once."""

    observations: list[Observation]
    facts: list[FinancialFact]

    def by_key(self) -> dict[tuple[str, str], FinancialFact]:
        return {(f.concept, f.fiscal_year): f for f in self.facts}


class FinancialFactService:
    """Build one per unit of work: it shares the caller's session.

    `formulas_schema` is the taxonomy document the graph stages reason with
    (`load_schema`); its derivations decide what the projection composes."""

    def __init__(
        self, *, session: AsyncSession, store: ArtifactStore,
        formulas_schema: Mapping[str, object] | None = None,
    ) -> None:
        self._s = session
        self._store = store
        self._formulas_schema: Mapping[str, object] = formulas_schema or {}
        self._formulas = read_formulas(self._formulas_schema)

    # -- Concepts ---------------------------------------------------------------

    async def seed_concepts(self, schema: Mapping[str, object]) -> int:
        """Insert every Concept of a standard schema document that is not yet
        stored. Existing Concepts are left alone: a tag's meaning is never
        rewritten under facts that use it. Returns how many were added.

        The first projections of an empty database seed at once. The primary key
        decides between them, not a read before the insert, and they insert in one
        order, so that neither waits for a tag the other waits with."""
        concepts = concepts_from_schema(schema)
        version = str(schema.get("version", "")) if isinstance(schema, Mapping) else ""
        if not concepts:
            return 0
        added = await self._s.execute(
            pg_insert(ConceptRow)
            .values([{"tag": c.tag, "name": c.name, "statement": c.statement,
                      "period_kind": c.period_kind.value, "source_version": version}
                     for _, c in sorted(concepts.items())])
            .on_conflict_do_nothing(index_elements=["tag"])
            .returning(ConceptRow.tag))
        return len(added.scalars().all())

    async def concepts(self) -> dict[str, Concept]:
        rows = (await self._s.execute(sa.select(ConceptRow))).scalars()
        return {
            r.tag: Concept(r.tag, r.name, r.statement, PeriodKind(r.period_kind)) for r in rows
        }

    async def find_concepts(self, query: str, *, limit: int = 8) -> list[Concept]:
        """The Concepts `query` most likely names, best first: an analyst's
        words ("total income", "basic EPS") or a tag that does not exist."""
        return search_concepts(query, await self.concepts(), limit=limit)

    # -- projection ---------------------------------------------------------------

    async def project(
        self, doc_id: str, *, force: bool = False, check_lease: LeaseCheck | None = None,
    ) -> ProjectionOutcome:
        """Project one Report version and re-derive its Company's facts, in one
        transaction committed here. An unprocessed or unlinked Report is recorded as
        `skipped` with why; one whose artifacts cannot be read raises
        `ArtifactUnreadable` and changes nothing.

        `check_lease` is asked just before the first write, under the Report's lock."""
        made: tuple[str, Projection | None] | None = None
        while True:
            inputs = await self._inputs(doc_id)
            previous = inputs.projected
            if not force and previous is not None and previous.projection_key == inputs.key:
                return ProjectionOutcome(doc_id, "unchanged", previous.reason,
                                         previous.observation_count)
            if made is None or made[0] != inputs.key:
                made = inputs.key, await self._make(inputs)
            outcome = await self._write(inputs, made[1], check_lease)
            if outcome is not None:
                return outcome
            await self._s.rollback()
            await asyncio.sleep(WRITE_RETRY_SECONDS)

    async def _inputs(self, doc_id: str) -> _Inputs:
        # documents' public repository: the same `session.get(Document, doc_id)`
        # (R10.1/R11.1 -- facts names no documents ORM class).
        registry = RegistryRepository(self._s)
        doc = await registry.get_document(doc_id, fresh=True)
        if doc is None:
            raise FinancialFactsError(f"no such document {doc_id}")
        previous = await self._s.get(FinancialProjection, doc_id, populate_existing=True)
        runs = projection_runs(await registry.completed_history(doc_id))
        concepts = await self.concepts()

        skip_reason = ""
        if doc.link_status == "awaiting_confirmation":
            skip_reason = AWAITING_CONFIRMATION
        elif doc.company_id is None:
            skip_reason = "not filed under a Company"
        elif not doc.fiscal_year:
            skip_reason = "no Fiscal year"
        elif missing := sorted(stage for stage, run in runs.items() if run is None):
            skip_reason = "not processed: " + ", ".join(missing)
        elif not concepts:
            skip_reason = "no Concepts seeded"

        extracted = await self._extracted_values(doc_id) if not skip_reason else []
        # The artifacts' output hashes are in it, so a stage that made something else
        # re-projects and nothing else does.
        key = sha256_hex(canonical_json_bytes({
            "v": PROJECTION_VERSION,
            "runs": {s: (r.output_hash if r is not None else None) for s, r in runs.items()},
            "doc": [doc.company_id, doc.fiscal_year, doc.doc_key, doc.version,
                    doc.period_end.isoformat() if doc.period_end else None],
            "concepts": sorted(concepts),
            "formulas": sha256_hex(canonical_json_bytes(self._formulas_schema)),
            "extracted": [[e.id, e.tag, e.action, e.basis, e.value] for e in extracted],
            "skip": skip_reason,
        }))
        report = ReportIdentity(
            doc_id=doc.id, doc_key=doc.doc_key, version=doc.version,
            # Either may be missing only while there is a `skip_reason`.
            company_id=cast(str, doc.company_id), fiscal_year=cast(str, doc.fiscal_year),
            period_end=doc.period_end)
        return _Inputs(
            report=report, runs=runs, concepts=concepts, extracted=extracted,
            skip_reason=skip_reason, key=key, projected=previous,
            projected_company=previous.company_id if previous is not None else None)

    async def _make(self, inputs: _Inputs) -> Projection | None:
        if inputs.skip_reason:
            return None
        artifacts: dict[str, Mapping[str, object]] = {}
        for stage in PROJECTION_STAGES:
            run = cast(CompletedRun, inputs.runs[stage])
            try:
                body = await self._store.get_json(run.artifact_key)
            except Exception as exc:
                raise ArtifactUnreadable(
                    f"the {stage} result of {inputs.report.doc_id}: {exc!r}") from exc
            if not isinstance(body, Mapping):
                raise ArtifactUnreadable(
                    f"the {stage} result of {inputs.report.doc_id} is not an object")
            artifacts[stage] = body
        # CPU-bound over a multi-megabyte OCR body: off the event loop.
        return await asyncio.to_thread(
            project_report, inputs.report, fog=artifacts["fog_objects"],
            mapping=artifacts["fog_mapping"], reasoning=artifacts["fog_reason"],
            ocr=artifacts["ocr"], concepts=inputs.concepts, formulas=self._formulas,
            extracted=inputs.extracted,
        )

    async def _write(
        self, inputs: _Inputs, projection: Projection | None, check_lease: LeaseCheck | None,
    ) -> ProjectionOutcome | None:
        """Store `projection` and commit. None, with nothing written, when the Report is
        locked just now or is no longer what `inputs` says."""
        doc_id, company_id = inputs.report.doc_id, inputs.report.company_id
        companies = sorted({c for c in (inputs.projected_company, company_id) if c})
        await self.lock_companies(companies)
        if not await RegistryRepository(self._s).try_lock_document(doc_id):
            return None
        if check_lease is not None:
            await check_lease(self._s)
        now = await self._inputs(doc_id)
        if (now.key, now.projected_company) != (inputs.key, inputs.projected_company):
            return None

        await self._s.execute(
            sa.delete(FinancialObservationRow).where(FinancialObservationRow.doc_id == doc_id))
        await self._s.execute(
            sa.delete(FinancialValidationRow).where(FinancialValidationRow.doc_id == doc_id))
        count = 0
        if projection is not None:
            self._s.add_all(_to_row(o) for o in projection.observations)
            self._s.add_all(_validation_row(v) for v in projection.validations)
            count = len(projection.observations)
        await self._s.flush()
        status = "skipped" if projection is None else "projected"
        values: dict[str, object] = {
            "company_id": company_id, "fiscal_year": inputs.report.fiscal_year,
            "projection_key": inputs.key, "status": status, "reason": inputs.skip_reason,
            "observation_count": count,
            "diagnostics": dict(projection.diagnostics) if projection is not None else {},
            "projected_at": sa.func.now(),
        }
        if now.projected is None:
            self._s.add(FinancialProjection(doc_id=doc_id, **values))
        else:
            for name, value in values.items():
                setattr(now.projected, name, value)
        await self._s.flush()
        for touched in companies:
            await self._rebuild_facts(touched)
        await self._s.commit()
        log.info("facts.projected", doc_id=doc_id, status=status, reason=inputs.skip_reason,
                 observations=count, companies=companies)
        return ProjectionOutcome(doc_id, status, inputs.skip_reason, count, tuple(companies))

    async def rebuild_company(self, company_id: str) -> int:
        """Re-derive one Company's facts from its stored Observations (after a
        Report of it was deleted, say). Commits. Returns the fact count."""
        await self.lock_companies([company_id])
        n = await self._rebuild_facts(company_id)
        await self._s.commit()
        return n

    async def lock_companies(self, company_ids: Sequence[str]) -> None:
        """Serialise projections that touch the same Company: re-deriving its
        facts reads every Observation it has, so two must not interleave.
        Locked in id order, so two transactions never deadlock. A process frozen while
        it holds one would stop every other of that Company: hence the limit first."""
        await RegistryRepository(self._s).limit_idling()
        companies = CompanyRepository(self._s)
        for company_id in sorted(company_ids):
            await companies.lock_for_update(company_id)

    async def _rebuild_facts(self, company_id: str) -> int:
        rows = (await self._s.execute(
            sa.select(FinancialObservationRow)
            .where(FinancialObservationRow.company_id == company_id,
                   FinancialObservationRow.doc_id.not_in(await self._replaced(company_id)))
        )).scalars().all()
        facts = select_facts(_from_row(r) for r in rows)
        await self._s.execute(
            sa.delete(FinancialFactRow).where(FinancialFactRow.company_id == company_id))
        self._s.add_all(_fact_row(f) for f in facts)
        await self._s.flush()
        return len(facts)

    async def _replaced(self, company_id: str) -> list[str]:
        """The Reports whose Observations take no part any more: an Invitee
        confirmed that another Report replaces them (ADR-0020), and that one
        is projected. A superseded VERSION is `select_fact`'s own rule."""
        projected = (await self._s.execute(
            sa.select(FinancialObservationRow.doc_id)
            .where(FinancialObservationRow.company_id == company_id).distinct()
        )).scalars().all()
        return sorted(await CompanyRepository(self._s).replaced_documents(
            company_id, among=projected))

    async def _extracted_values(self, doc_id: str) -> list[ExtractedValue]:
        """Each Field's latest review on this Report version, where the Field
        names a Concept (facts' repository: an Option-1 read of extraction's
        tables, R3.5)."""
        return await reviewed_extracted_values(self._s, doc_id)

    # -- answering ----------------------------------------------------------------

    async def _corpus(
        self, company_id: str, basis: str, concepts: Iterable[str] | None = None,
        fiscal_years: Iterable[str] | None = None,
    ) -> _Corpus:
        q = sa.select(FinancialObservationRow).where(
            FinancialObservationRow.company_id == company_id,
            FinancialObservationRow.basis == basis,
            FinancialObservationRow.doc_id.not_in(await self._replaced(company_id)),
        )
        if concepts is not None:
            q = q.where(FinancialObservationRow.concept.in_(sorted(set(concepts))))
        if fiscal_years is not None:
            q = q.where(FinancialObservationRow.fiscal_year.in_(sorted(set(fiscal_years))))
        observations = [_from_row(r) for r in (await self._s.execute(q)).scalars()]
        return _Corpus(observations, select_facts(observations))

    async def facts(
        self, *, company_id: str, concepts: Sequence[str], fiscal_years: Sequence[str],
        basis: str,
    ) -> FactsResult:
        """The facts for each requested Concept x Fiscal year, with every
        Observation behind them, and a gap -- with its reason -- for each one
        FDI has no value for."""
        corpus = await self._corpus(company_id, basis, concepts, fiscal_years)
        found = corpus.by_key()
        facts = tuple(found[(c, fy)] for fy in fiscal_years for c in concepts if (c, fy) in found)
        missing = [(c, fy) for fy in fiscal_years for c in concepts if (c, fy) not in found]
        gaps = await self._gaps(company_id, basis, missing)
        validations = await self._validations(facts)
        return FactsResult(company_id, basis, facts, tuple(gaps), validations)

    async def history(
        self, *, company_id: str, concepts: Sequence[str], basis: str,
        fiscal_years: Sequence[str] | None = None,
    ) -> FactsResult:
        """A Company's multi-year table for `concepts`: every Fiscal year any
        of its Reports covers (or just `fiscal_years`), oldest first."""
        if fiscal_years is None:
            years = sorted({
                fy for (fy,) in (await self._s.execute(
                    sa.select(FinancialFactRow.fiscal_year).distinct().where(
                        FinancialFactRow.company_id == company_id,
                        FinancialFactRow.basis == basis,
                    ))).all()
            })
        else:
            years = sorted(set(fiscal_years))
        return await self.facts(
            company_id=company_id, concepts=concepts, fiscal_years=years, basis=basis)

    async def fact(
        self, *, company_id: str, concept: str, fiscal_year: str, basis: str,
    ) -> tuple[FinancialFact | None, Gap | None, tuple[FinancialValidationRow, ...]]:
        result = await self.facts(company_id=company_id, concepts=[concept],
                                  fiscal_years=[fiscal_year], basis=basis)
        if result.facts:
            f = result.facts[0]
            return f, None, result.validations.get(observation_id(f.selected), ())
        return None, (result.gaps[0] if result.gaps else None), ()

    async def _validations(
        self, facts: Sequence[FinancialFact],
    ) -> dict[str, tuple[FinancialValidationRow, ...]]:
        """The checks that involve each fact's selected Observation, on its own
        Report version and basis."""
        wanted = {(f.selected.doc_id, f.selected.basis) for f in facts}
        if not wanted:
            return {}
        rows = (await self._s.execute(
            sa.select(FinancialValidationRow).where(
                FinancialValidationRow.doc_id.in_(sorted({d for d, _ in wanted})))
        )).scalars().all()
        by_doc: dict[tuple[str, str], list[FinancialValidationRow]] = {}
        for r in rows:
            by_doc.setdefault((r.doc_id, r.basis), []).append(r)
        out: dict[str, tuple[FinancialValidationRow, ...]] = {}
        for f in facts:
            s = f.selected
            out[observation_id(s)] = tuple(
                r for r in by_doc.get((s.doc_id, s.basis), []) if s.concept in (r.tags or [])
            )
        return out

    async def _gaps(
        self, company_id: str, basis: str, missing: Sequence[tuple[str, str]],
    ) -> list[Gap]:
        if not missing:
            return []
        docs = await CompanyRepository(self._s).latest_documents(company_id)
        projections = {
            p.doc_id: p for p in (await self._s.execute(
                sa.select(FinancialProjection).where(
                    FinancialProjection.doc_id.in_([d.id for d in docs])))
            ).scalars()
        } if docs else {}
        out: list[Gap] = []
        for concept, fy in missing:
            # A Fiscal year is printed by its own Report and, as the
            # comparative column, by the next one.
            covering = [d for d in docs if d.fiscal_year in {fy, next_fiscal_year(fy)}]
            processed = [p for d in covering if (p := projections.get(d.id)) is not None
                         and p.status == "projected"]
            own = {d.id for d in covering if d.fiscal_year == fy}

            def listed(p: FinancialProjection, key: str, concept: str = concept) -> bool:
                diagnostics = (p.diagnostics or {}).get(basis) or {}
                return concept in cast(Mapping[str, list[str]], diagnostics).get(key, [])

            out.append(Gap(concept, fy, basis, gap_reason(
                report_exists=bool(covering), processed=bool(processed),
                missed=any(listed(p, "not_answered") for p in processed),
                # Proven on the year's own column, so only by its own Report.
                not_reported=any(listed(p, "not_reported") for p in processed
                                 if p.doc_id in own))))
        return out

    async def observation_for_evidence(
        self, doc_id: str, basis: str, concept: str,
    ) -> Observation | None:
        """The current-column Observation a `{doc}:fact:{basis}:{tag}` Evidence
        id resolves to -- printed first, then composed (S4's structured path)."""
        rows = (await self._s.execute(
            sa.select(FinancialObservationRow).where(
                FinancialObservationRow.doc_id == doc_id,
                FinancialObservationRow.basis == basis,
                FinancialObservationRow.concept == concept,
                FinancialObservationRow.report_column == Column.CURRENT.value,
                FinancialObservationRow.source.in_(
                    [Source.GRAPH_FACE.value, Source.GRAPH_NOTE.value,
                     Source.GRAPH_COMPOSED.value]),
            )
        )).scalars().all()
        ranked = sorted(
            (_from_row(r) for r in rows),
            key=lambda o: (o.source is not Source.GRAPH_FACE,
                           o.source is not Source.GRAPH_NOTE, o.source.value),
        )
        return ranked[0] if ranked else None

    async def report_values(self, doc_id: str) -> dict[str, dict[str, dict[str, str | None]]]:
        """basis -> tag -> {current, prior}: the values one Report version
        prints, as the fact service stores them (printed Observations only,
        exact decimals as strings). What `score_pipeline.py --facts` scores,
        so the service's score can be set against the artifact's."""
        rows = (await self._s.execute(
            sa.select(FinancialObservationRow).where(
                FinancialObservationRow.doc_id == doc_id,
                FinancialObservationRow.source.in_(
                    [Source.GRAPH_FACE.value, Source.GRAPH_NOTE.value]),
                FinancialObservationRow.value.is_not(None),
            ).order_by(FinancialObservationRow.basis, FinancialObservationRow.concept)
        )).scalars().all()
        out: dict[str, dict[str, dict[str, str | None]]] = {}
        for r in rows:
            cell = out.setdefault(r.basis, {}).setdefault(
                r.concept, {"current": None, "prior": None})
            key = "current" if r.report_column == Column.CURRENT.value else "prior"
            cell[key] = format(r.value, "f") if r.value is not None else None
        return {b: {t: v for t, v in tags.items() if v["current"] is not None}
                for b, tags in out.items()}

    async def bases(self, doc_id: str) -> list[str]:
        """The bases a projected Report version has Observations on."""
        rows = await self._s.execute(
            sa.select(FinancialObservationRow.basis).distinct()
            .where(FinancialObservationRow.doc_id == doc_id))
        return sorted(b for (b,) in rows.all())

    async def projected(self, doc_id: str) -> bool:
        p = await self._s.get(FinancialProjection, doc_id)
        return p is not None and p.status == "projected"

    # -- the Calculation engine ------------------------------------------------------

    @staticmethod
    def metric(name: str) -> Metric:
        metric = CATALOGUE.get(name)
        if metric is None:
            raise FinancialFactsError(f"unknown metric {name!r}")
        return metric

    async def _metric_facts(
        self, metric: Metric, company_id: str, basis: str, fiscal_years: Sequence[str],
    ) -> dict[tuple[str, str], FinancialFact]:
        concepts = {c for i in metric.inputs for c in i.concepts}
        years = set(fiscal_years)
        for fy in fiscal_years:
            y: str | None = fy
            for _ in range(max((-i.offset for i in metric.inputs), default=0)):
                y = previous_fiscal_year(y)
                if y is not None:
                    years.add(y)
        return (await self._corpus(company_id, basis, concepts, years)).by_key()

    async def calculate(
        self, *, metric: str, company_id: str, fiscal_years: Sequence[str], basis: str,
    ) -> list[MetricResult]:
        m = self.metric(metric)
        facts = await self._metric_facts(m, company_id, basis, fiscal_years)
        return calculate(m, company_id=company_id, fiscal_years=fiscal_years, basis=basis,
                         facts=facts)

    async def compare_periods(
        self, *, metric: str, company_id: str, fiscal_years: Sequence[str], basis: str,
    ) -> tuple[list[MetricResult], list[Verdict]]:
        """A Metric across a Company's Fiscal years, oldest first, with the
        comparability verdict for each consecutive pair."""
        years = sorted(set(fiscal_years))
        results = await self.calculate(metric=metric, company_id=company_id,
                                       fiscal_years=years, basis=basis)
        verdicts = [comparability(a, b) for a, b in zip(results, results[1:], strict=False)]
        return results, verdicts

    async def compare_companies(
        self, *, metric: str, company_ids: Sequence[str], fiscal_year: str, basis: str,
    ) -> tuple[list[MetricResult], list[Verdict]]:
        """One Metric for several Companies in one Fiscal year, with each
        Company's comparability verdict against the first."""
        results: list[MetricResult] = []
        for company_id in company_ids:
            results.extend(await self.calculate(
                metric=metric, company_id=company_id, fiscal_years=[fiscal_year], basis=basis))
        verdicts = [comparability(results[0], r, same_period=True) for r in results[1:]]
        return results, verdicts


def read_json_document(path: str) -> Mapping[str, object]:
    with open(path, encoding="utf-8") as fh:
        body = json.load(fh)
    return body if isinstance(body, Mapping) else {}


async def project_document(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    store: ArtifactStore,
    doc_id: str,
    formulas_schema: Mapping[str, object],
    standard_schema_path: str,
    force: bool = False,
    check_lease: LeaseCheck | None = None,
) -> ProjectionOutcome:
    """Project one Report version in its own session, seeding the Concepts
    from the standard schema document first if none are stored yet. The one
    entry point the worker and `fdi-facts` share.

    An empty `formulas_schema` is what `load_schema` returns for a taxonomy it could not
    read. It raises `ArtifactUnreadable`: without the formulas, every composed sum would
    be dropped from the stored facts, and the outcome would still say `projected`."""
    if not formulas_schema:
        raise ArtifactUnreadable("the taxonomy document could not be read")
    async with session_factory() as session:
        service = FinancialFactService(
            session=session, store=store, formulas_schema=formulas_schema)
        if not await service.concepts():
            standard = await asyncio.to_thread(read_json_document, standard_schema_path)
            added = await service.seed_concepts(standard)
            await session.commit()
            log.info("facts.concepts_seeded", added=added, path=standard_schema_path)
        return await service.project(doc_id, force=force, check_lease=check_lease)


# -- erasing a Report (R3.4) -----------------------------------------------------


async def lock_before_erase(ctx: EraseContext) -> None:
    """Before an erased Report's rows are deleted, with its lock held: lock the Companies
    whose Financial facts go with its Observations. Another Report's projection, which
    re-derives the same facts, would else deadlock with the deletion: it has the facts and
    waits for an Observation they name, and the deletion the other way round."""
    companies = set(await ctx.session.scalars(
        sa.select(FinancialObservationRow.company_id)
        .where(FinancialObservationRow.doc_id == ctx.doc_id).distinct()))
    if ctx.company_id is not None:
        companies.add(ctx.company_id)
    await FinancialFactService(session=ctx.session, store=ctx.store).lock_companies(
        sorted(companies))


async def rebuild_after_erase(ctx: EraseContext) -> None:
    """After an erased Report's deletion committed: its Observations went
    with it (ON DELETE CASCADE), so its Company's Financial facts are
    re-derived from what remains (S5) -- a fact it had won falls back to the
    next Report's figure."""
    if ctx.company_id is not None:
        await FinancialFactService(session=ctx.session, store=ctx.store).rebuild_company(
            ctx.company_id)


def register_erase_hooks(hooks: ReportEraseHooks) -> None:
    hooks.register(ReportEraseHook(
        name="financial_facts", lock=lock_before_erase, after_commit=rebuild_after_erase))
