"""The Verification agent's deterministic half (S7, design §4.6, ADR-0012).

For each figure Claim it reads what the checks need -- every cited Evidence
through S4's `inspect`, the Financial fact for the Claim's Company x Concept x
Fiscal year x basis through S5, and, for a calculated figure, the Metric S5
recomputes -- and hands them to the pure checks in `fdi.modules.agents.domain.claims`. The
model is not involved: a figure is verified by lookup.

Two guards run on every Claim, before any other check or model call (#182):
cited text addressed to an AI is set aside, and a headline total or report-wide
unit the Claim's words state is compared with the Financial facts
(`screen_qualitative` for the Claims a model would otherwise judge).

Also here: citations for an answer, built from its verified Claims' Evidence
(one shape for every answer, replacing `/ask`'s per-tool normaliser).
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation

from fdi.modules.agents.domain.claims import (
    Check,
    CheckResult,
    Claim,
    ClaimKind,
    ClaimStatus,
    EvidenceView,
    FactView,
    MetricView,
    column_fiscal_year,
    narrative_years,
    set_aside_planted,
    verify_figure,
)
from fdi.modules.agents.domain.formula import Operand, evaluate, is_formula, parse
from fdi.modules.agents.domain.headline import (
    HEADLINE_TAGS,
    figure_conflict,
    headline_statements,
    report_wide_unit,
    unit_conflict,
)
from fdi.modules.agents.domain.planted_text import addressed_to_ai
from fdi.modules.facts import FinancialFactsError, FinancialFactService
from fdi.modules.facts.domain.evidence import EvidenceKind, parse_evidence_id
from fdi.modules.facts.domain.financial_facts import previous_fiscal_year
from fdi.modules.retrieval import InspectedEvidence, RetrievalService
from fdi.observability import tracing
from fdi.shared.numbers import parse_decimal
from fdi.shared.reporting_unit import UNKNOWN, ReportingUnit, unit_from_text


def _unit_from_label(label: object) -> ReportingUnit | None:
    """A stored unit label ("INR crore", "INR") back to its unit."""
    if not isinstance(label, str) or not label:
        return None
    if label == "INR":
        return ReportingUnit("INR", Decimal(1), "INR")
    return unit_from_text(label) or (UNKNOWN if label == "unknown" else None)


def _decimal(value: object) -> Decimal | None:
    if isinstance(value, str):
        parsed = parse_decimal(value)
        if parsed is not None:
            return parsed
        try:
            return Decimal(value)
        except (InvalidOperation, ValueError):
            return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        return Decimal(str(value))
    return None


def view_of(evidence_id: str, found: InspectedEvidence | None) -> EvidenceView:
    """What verification needs of one inspected Evidence."""
    if found is None:
        return EvidenceView(evidence_id=evidence_id, exists=False)
    e, ctx = found.evidence, found.context
    report_fy = e.report.fiscal_year
    years = narrative_years(report_fy)
    value: Decimal | None = None
    unit = unit_from_text(e.content)
    if e.kind is EvidenceKind.FACT:
        fact = ctx.get("fact")
        if isinstance(fact, Mapping):
            value = _decimal(fact.get("printed")) or _decimal(fact.get("value"))
            unit = _unit_from_label(fact.get("unit")) or unit
            fy = fact.get("fiscal_year")
            years = (str(fy),) if isinstance(fy, str) else ((report_fy,) if report_fy else ())
        elif report_fy:
            years = (report_fy,)
    elif e.kind is EvidenceKind.TABLE_CELL:
        cell = ctx.get("cell")
        if isinstance(cell, Mapping):
            value = _decimal(cell.get("value"))
            header = cell.get("column_header")
            dated = column_fiscal_year(header) if isinstance(header, str) else None
            if dated is not None:
                years = (dated,)
        unit = unit_from_text(str(ctx.get("markdown") or "")) or unit
    elif e.kind in (EvidenceKind.LINE_ITEM, EvidenceKind.TABLE):
        unit = unit_from_text(str(ctx.get("table") or ctx.get("markdown") or "")) or unit
    return EvidenceView(
        evidence_id=e.evidence_id, exists=True, kind=e.kind.value,
        company_id=e.report.company_id, report_fiscal_year=report_fy, fiscal_years=years,
        basis=e.basis, unit=unit, content=e.content, value=value,
        planted=addressed_to_ai(e.content),
    )


async def evidence_views(retrieval: RetrievalService, ids: Iterable[str]
                         ) -> dict[str, EvidenceView]:
    out: dict[str, EvidenceView] = {}
    for evidence_id in ids:
        if evidence_id in out:
            continue
        found = await retrieval.inspect(evidence_id) if parse_evidence_id(evidence_id) else None
        out[evidence_id] = view_of(evidence_id, found)
    return out


async def fact_view(facts: FinancialFactService, claim: Claim) -> FactView | None:
    if not (claim.company_id and claim.concept and claim.fiscal_year):
        return None
    fact, _gap, _checks = await facts.fact(
        company_id=claim.company_id, concept=claim.concept, fiscal_year=claim.fiscal_year,
        basis=claim.basis or "consolidated")
    if fact is None or fact.selected.value is None:
        return None
    o = fact.selected
    return FactView(value=o.value, unit=o.unit, printed=o.printed)  # type: ignore[arg-type]


async def formula_view(facts: FinancialFactService, text: str) -> MetricView:
    """A computed figure's formula (`calculate_formula`), recomputed from the
    Financial facts it names -- each term carries its own Company, year and
    basis, so a total across Companies recomputes too."""
    formula = parse(text)
    if formula is None:
        return MetricView(value=None, unit="", reasons=(f"unreadable formula {text!r}",))
    operands: dict[tuple[str, str, str, str], Operand | None] = {}
    for t in formula.terms:
        if t.key not in operands:
            fact, _gap, _checks = await facts.fact(
                company_id=t.company_id, concept=t.concept, fiscal_year=t.fiscal_year,
                basis=t.basis)
            operands[t.key] = (None if fact is None or fact.value is None
                               else Operand(fact.value, fact.unit))
    result = evaluate(formula, operands)
    return MetricView(value=result.value, unit=result.unit, reasons=result.reasons)


async def metric_view(facts: FinancialFactService, claim: Claim) -> MetricView | None:
    if is_formula(claim.metric):
        return await formula_view(facts, str(claim.metric))
    if not (claim.metric and claim.company_id and claim.fiscal_year):
        return None
    try:
        (result, *_rest) = await facts.calculate(
            metric=claim.metric, company_id=claim.company_id,
            fiscal_years=[claim.fiscal_year], basis=claim.basis or "consolidated")
    except (FinancialFactsError, ValueError):
        return MetricView(value=None, unit="", reasons=(f"unknown Metric {claim.metric!r}",))
    return MetricView(value=result.value, unit=result.unit, reasons=tuple(result.reasons))


_BASES = ("consolidated", "standalone")


async def stated_conflict(facts: FinancialFactService, claim: Claim,
                          views: Sequence[EvidenceView], company_name: str = "") -> str:
    """How a headline total the Claim's own words state contradicts the
    Financial facts, or "" (#182). The year is the one the words tie the amount
    to, else the Claim's, else those its Evidence speaks for; when they leave it
    open, any of these and the year before. The basis is the one the words
    name, else either. A year, basis or Concept the words may mean but FDI holds
    no fact for leaves nothing to say."""
    if claim.company_id is None:
        return ""
    spoken = {fy for v in views for fy in v.fiscal_years}
    docs = {ref.doc_id for v in views if (ref := parse_evidence_id(v.evidence_id))}
    for stated in headline_statements(claim.text, company_name=company_name):
        if stated.year_open:
            years = {*stated.fiscal_years, *spoken}
            years |= {claim.fiscal_year} if claim.fiscal_year else set()
            years |= {p for fy in years if (p := previous_fiscal_year(fy))}
        else:
            years = set(stated.fiscal_years) or (
                {claim.fiscal_year} if claim.fiscal_year else spoken)
        # The oldest open year is only the comparative of a named one.
        needed = years - {min(years)} if stated.year_open and years else years
        if not needed:
            continue
        bases = {stated.basis} if stated.basis else {
            b for d in sorted(docs) for b in await facts.bases(d) if b in _BASES}
        held: list[FactView] = []
        known = bool(bases)
        for basis in sorted(bases, key=_BASES.index):
            found = await facts.facts(company_id=claim.company_id, concepts=stated.tags,
                                      fiscal_years=sorted(years, reverse=True), basis=basis)
            have = {(f.concept, f.fiscal_year) for f in found.facts}
            known &= all(any((t, fy) in have for t in group)
                         for group in stated.concepts for fy in needed)
            held += [FactView(o.value, o.unit, o.printed)
                     for f in found.facts for o in f.observations if o.value is not None]
        if known and (why := figure_conflict(stated, held)):
            return why
    return ""


async def stated_unit_conflict(facts: FinancialFactService, claim: Claim,
                               views: Sequence[EvidenceView]) -> str:
    """How the unit the Claim says the whole Report is in contradicts that
    Report's own Financial facts, or "" (#182)."""
    stated = report_wide_unit(claim.text)
    years = sorted({v.report_fiscal_year for v in views if v.report_fiscal_year})
    if stated is None or claim.company_id is None or not years:
        return ""
    docs = {ref.doc_id for v in views if (ref := parse_evidence_id(v.evidence_id))}
    units: list[ReportingUnit] = []
    for basis in _BASES:
        found = await facts.facts(company_id=claim.company_id, concepts=HEADLINE_TAGS,
                                  fiscal_years=years, basis=basis)
        units += [o.unit for f in found.facts for o in f.observations if o.doc_id in docs]
    return unit_conflict(stated, units)


async def screen_qualitative(facts: FinancialFactService, claims: Sequence[Claim],
                             views: Mapping[str, EvidenceView],
                             names: Mapping[str, str] | None = None) -> list[Claim]:
    """The qualitative Claims after the deterministic guards (#182): still
    pending, resting only on Evidence FDI may use, for the model to judge --
    or already decided, because no such Evidence is left or the Financial
    facts say otherwise. That a page states something is all the model can
    judge, and planted text does state it."""
    out: list[Claim] = []
    for c in claims:
        c = set_aside_planted(c, [views[i] for i in c.evidence_ids if i in views])
        if c.status is ClaimStatus.PENDING:
            cited = [views[i] for i in c.evidence_ids if i in views and views[i].exists]
            name = (names or {}).get(c.company_id or "", "")
            for check, why in ((Check.VALUE, await stated_conflict(facts, c, cited, name)),
                               (Check.UNIT, await stated_unit_conflict(facts, c, cited))):
                if why:
                    c = c.with_result(ClaimStatus.CONTRADICTED,
                                      [CheckResult(check, False, why)], f"{check.value}: {why}")
                    break
        out.append(c)
    return out


async def verify_figures(retrieval: RetrievalService, facts: FinancialFactService,
                         claims: Sequence[Claim], names: Mapping[str, str] | None = None
                         ) -> list[Claim]:
    """Every figure Claim, checked. Non-figures are returned unchanged. `names`
    are the scope's Companies' names by id, to tell whose figure a sentence gives.

    One `verify.figures` span (O2, spec §5.3): how many figures were checked,
    how each ended, and which checks failed -- the deterministic evaluator's
    verdict, next to the model calls that made the claims."""
    with tracing.span("verify.figures") as s:
        ids = {i for c in claims if c.kind is ClaimKind.FIGURE for i in c.evidence_ids}
        views = await evidence_views(retrieval, sorted(ids))
        out: list[Claim] = []
        for c in claims:
            if c.kind is not ClaimKind.FIGURE:
                out.append(c)
                continue
            c = set_aside_planted(c, [views[i] for i in c.evidence_ids if i in views])
            if c.status is not ClaimStatus.PENDING:
                out.append(c)
                continue
            cited = [views[i] for i in c.evidence_ids if i in views]
            fact = await fact_view(facts, c)
            # The Claim named no Concept FDI holds a fact for: its words may.
            conflict = "" if fact is not None or c.metric is not None else \
                await stated_conflict(facts, c, cited, (names or {}).get(c.company_id or "", ""))
            out.append(verify_figure(c, cited, fact=fact, metric=await metric_view(facts, c),
                                     conflict=conflict))
        tracing.set_attributes(s, verification_attributes(
            [c for c in out if c.kind is ClaimKind.FIGURE]))
        return out


def verification_attributes(checked: Sequence[Claim]) -> dict[str, object]:
    """A `verify.figures` span's attributes: counts by status and the names
    of the checks that failed (e.g. ["basis", "value"])."""
    by_status = Counter(c.status for c in checked)
    failed = sorted({r.check.value for c in checked for r in c.checks if r.passed is False})
    attrs: dict[str, object] = {"fdi.claims.checked": len(checked),
                                "fdi.claims.failed_checks": failed}
    for status in (ClaimStatus.VERIFIED, ClaimStatus.UNSUPPORTED, ClaimStatus.CONTRADICTED,
                   ClaimStatus.INCONCLUSIVE):
        attrs[f"fdi.claims.{status.value}"] = by_status.get(status, 0)
    return attrs


# --------------------------------------------------------------------------
# Citations
# --------------------------------------------------------------------------


def citation_of(found: InspectedEvidence, claim_numbers: Sequence[int]) -> dict[str, object]:
    """One cited Evidence: which Report (and version), page, bounding
    regions, table and cell -- what an Invitee needs to find it in the PDF."""
    e = found.evidence
    cell = found.context.get("cell")
    ref = parse_evidence_id(e.evidence_id)
    return {
        "evidence_id": e.evidence_id, "kind": e.kind.value, "claims": list(claim_numbers),
        "doc_id": e.report.doc_id, "doc_key": e.report.doc_key, "version": e.report.version,
        "company_id": e.report.company_id, "fiscal_year": e.report.fiscal_year,
        "page": e.page, "section": e.section, "basis": e.basis,
        "table_index": e.table_index,
        "row_label": cell.get("row_label") if isinstance(cell, Mapping) else None,
        "column_header": cell.get("column_header") if isinstance(cell, Mapping) else None,
        "chunk_id": f"s{ref.index}" if ref is not None and ref.kind is EvidenceKind.PASSAGE
        else None,
        "bounding_regions": [dict(r) for r in e.bounding_regions],
    }


async def citations_for(retrieval: RetrievalService, verified: Sequence[Claim]
                        ) -> list[dict[str, object]]:
    """The citations of an answer: each verified Claim's Evidence once, in
    Claim order, with the numbers of the Claims it supports."""
    numbers: dict[str, list[int]] = {}
    order: list[str] = []
    for n, c in enumerate(verified, 1):
        for i in c.evidence_ids:
            if i not in numbers:
                numbers[i] = []
                order.append(i)
            numbers[i].append(n)
    out: list[dict[str, object]] = []
    for evidence_id in order:
        found = await retrieval.inspect(evidence_id)
        if found is not None:
            out.append(citation_of(found, numbers[evidence_id]))
    return out


def ask_citation(c: Mapping[str, object]) -> dict[str, object]:
    """A citation in `/ask`'s historical shape (AskCitationView)."""
    return {
        "doc_id": c.get("doc_id"), "doc_key": c.get("doc_key"), "version": c.get("version"),
        "heading": c.get("section"), "page": c.get("page"), "chunk_id": c.get("chunk_id"),
        "table_index": c.get("table_index"), "row_label": c.get("row_label"),
        "column_header": c.get("column_header"), "node_id": None,
    }
