"""Research reports: their structured body, the rule every one must pass,
and their Markdown / HTML renderings (S8, design §4.7, ADR-0013). Pure.

A Research report is written from ONE Research session's verified Findings
and nothing else. Its body is structured -- sections of paragraphs, tables
built by FDI (never by the model) from verified figures, the numbered Claims
it cites with their Evidence locations, and a labelled list of what did not
verify -- so the rule can be checked before it is saved:

    every figure the report prints is the value of a verified Claim the
    paragraph (or table) cites, and every paragraph cites at least one.

`validate_body` returns the breaches; a body with any is never saved (the
writer retries once, then falls back to `deterministic_body`, which passes by
construction).
"""

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Final

from fdi.modules.agents.domain.answer_policy import unverified_figures
from fdi.modules.agents.domain.claims import (
    Claim,
    ClaimKind,
    ClaimStatus,
    claim_from_body,
    figures_in,
)

MAX_SECTIONS: Final = 12
MAX_PARAGRAPHS: Final = 12
MAX_PARAGRAPH_CHARS: Final = 3_000
MAX_HEADING_CHARS: Final = 200
_MARKERS: Final = re.compile(r"\[(\d{1,3})\]")


class ReportKind(StrEnum):
    FINANCIAL_ANALYSIS = "financial_analysis"
    MULTI_YEAR_COMPARISON = "multi_year_comparison"
    MANAGEMENT_DISCUSSION = "management_discussion_summary"
    RISK_SUMMARY = "risk_summary"
    CUSTOM = "custom"


KIND_LABELS: Final[Mapping[ReportKind, str]] = {
    ReportKind.FINANCIAL_ANALYSIS: "Financial analysis",
    ReportKind.MULTI_YEAR_COMPARISON: "Multi-year comparison",
    ReportKind.MANAGEMENT_DISCUSSION: "Management-discussion summary",
    ReportKind.RISK_SUMMARY: "Risk summary",
    ReportKind.CUSTOM: "Custom report",
}

# What each kind asks of the writer (the model sees this; FDI checks it).
KIND_GUIDANCE: Final[Mapping[ReportKind, str]] = {
    ReportKind.FINANCIAL_ANALYSIS: (
        "Sections: Overview; Revenue and profitability; Balance sheet and liquidity "
        "(when the Findings cover it); Key observations."),
    ReportKind.MULTI_YEAR_COMPARISON: (
        "Sections: Overview; one section per measure compared across the Fiscal years; "
        "Comparability notes (anything not comparable, and why)."),
    ReportKind.MANAGEMENT_DISCUSSION: (
        "Summarise what management's discussion in the Reports says, section by theme. "
        "Only explanations the Findings verified."),
    ReportKind.RISK_SUMMARY: (
        "Summarise the risks the Reports state, grouped by theme. Only what the Findings "
        "verified."),
    ReportKind.CUSTOM: "Follow the Invitee's instructions within the rules.",
}


@dataclass(frozen=True)
class Citation:
    """Where one piece of Evidence was found (from its snapshot)."""

    evidence_id: str
    doc_id: str | None = None
    doc_key: str | None = None
    fiscal_year: str | None = None
    page: int | None = None
    section: str | None = None
    row_label: str | None = None
    column_header: str | None = None

    def label(self) -> str:
        parts = [self.doc_key or self.doc_id or self.evidence_id]
        if self.fiscal_year:
            parts.append(self.fiscal_year)
        if self.page is not None:
            parts.append(f"page {self.page}")
        if self.section:
            parts.append(self.section)
        if self.row_label:
            parts.append(f"line \"{self.row_label}\"")
        if self.column_header:
            parts.append(f"column \"{self.column_header}\"")
        return ", ".join(parts)


@dataclass(frozen=True)
class CitedClaim:
    """A verified Claim as a report numbers it: [n]."""

    n: int
    claim: Mapping[str, object]
    finding: str
    citations: tuple[Citation, ...] = ()

    @property
    def text(self) -> str:
        return str(self.claim.get("text") or "")


@dataclass(frozen=True)
class Paragraph:
    text: str
    claims: tuple[int, ...]


@dataclass(frozen=True)
class Table:
    title: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    claims: tuple[int, ...]


@dataclass(frozen=True)
class Section:
    heading: str
    paragraphs: tuple[Paragraph, ...] = ()
    tables: tuple[Table, ...] = ()


@dataclass(frozen=True)
class ReportBody:
    title: str
    kind: ReportKind
    sections: tuple[Section, ...]
    claims: tuple[CitedClaim, ...]
    not_verified: tuple[Mapping[str, object], ...] = field(default_factory=tuple)


# --------------------------------------------------------------------------
# Inputs: the session's verified Claims, numbered, with where they came from
# --------------------------------------------------------------------------


def number_claims(findings: Sequence[Mapping[str, object]],
                  snapshots: Mapping[str, Citation]) -> tuple[list[CitedClaim],
                                                              list[dict[str, object]]]:
    """(verified Claims numbered 1..n in Finding order, each once; everything
    else as the labelled not-verified list). `snapshots` maps an Evidence id
    to where it was found."""
    numbered: list[CitedClaim] = []
    not_verified: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()
    for f in findings:
        title = str(f.get("title") or "")
        raw = f.get("claims")
        for body in raw if isinstance(raw, list) else []:
            if not isinstance(body, Mapping):
                continue
            key = (body.get("text"), body.get("value"), body.get("fiscal_year"),
                   body.get("basis"))
            if key in seen:
                continue
            seen.add(key)
            if body.get("status") == ClaimStatus.VERIFIED.value:
                ids = body.get("evidence_ids")
                cites = tuple(snapshots.get(str(i)) or Citation(evidence_id=str(i))
                              for i in (ids if isinstance(ids, list) else []))
                numbered.append(CitedClaim(len(numbered) + 1, dict(body), title, cites))
            else:
                status = body.get("status")
                not_verified.append({
                    "text": str(body.get("text") or ""),
                    "status": "inconclusive" if status in (None, "pending") else str(status),
                    "reason": str(body.get("reason") or "not checked"),
                })
    return numbered, not_verified


def _claim(c: CitedClaim) -> Claim | None:
    return claim_from_body(c.claim)


def _measure(c: CitedClaim) -> str:
    return str(c.claim.get("metric") or c.claim.get("concept") or "")


def _cell(c: CitedClaim) -> str:
    value = str(c.claim.get("value") or "")
    unit = str(c.claim.get("unit") or "")
    if unit in ("percent", "%"):
        return f"{value}%"
    return f"{value} {unit}".strip()


def figure_tables(claims: Sequence[CitedClaim]) -> list[Table]:
    """Verified figures pivoted by measure (Concept or Metric) x Fiscal year,
    one table per basis -- built by FDI from Claims, so every number in it is
    a verified Claim's value."""
    figures = [c for c in claims if c.claim.get("kind") == ClaimKind.FIGURE.value
               and c.claim.get("value") and _measure(c) and c.claim.get("fiscal_year")]
    by_basis: dict[str, list[CitedClaim]] = {}
    for c in figures:
        by_basis.setdefault(str(c.claim.get("basis") or "as stated"), []).append(c)
    tables: list[Table] = []
    for basis, items in by_basis.items():
        years = sorted({str(c.claim["fiscal_year"]) for c in items})
        measures = list(dict.fromkeys(_measure(c) for c in items))
        rows: list[tuple[str, ...]] = []
        refs: list[int] = []
        for m in measures:
            cells: list[str] = []
            for y in years:
                hit = next((c for c in items if _measure(c) == m
                            and c.claim.get("fiscal_year") == y), None)
                if hit is None:
                    cells.append("-")
                else:
                    cells.append(f"{_cell(hit)} [{hit.n}]")
                    refs.append(hit.n)
            rows.append((m, *cells))
        if rows:
            tables.append(Table(title=f"Verified figures ({basis})",
                                columns=("Measure", *years), rows=tuple(rows),
                                claims=tuple(dict.fromkeys(refs))))
    return tables


# --------------------------------------------------------------------------
# Bodies
# --------------------------------------------------------------------------


def deterministic_body(kind: ReportKind, title: str, claims: Sequence[CitedClaim],
                       not_verified: Sequence[Mapping[str, object]] = ()) -> ReportBody:
    """A body FDI writes itself from the numbered Claims: grouped by Finding,
    one paragraph per Claim, plus the figure tables. Passes `validate_body`
    by construction; used when no model may write, or the model broke the rule."""
    sections: list[Section] = []
    by_finding: dict[str, list[CitedClaim]] = {}
    for c in claims:
        by_finding.setdefault(c.finding or "Findings", []).append(c)
    for finding, items in by_finding.items():
        sections.append(Section(heading=finding[:MAX_HEADING_CHARS], paragraphs=tuple(
            Paragraph(f"{c.text} [{c.n}]", (c.n,)) for c in items)))
    tables = figure_tables(claims)
    if tables:
        sections.append(Section(heading="Figures", tables=tuple(tables)))
    if not sections:
        sections.append(Section(heading="Findings"))
    return ReportBody(title=title, kind=kind, sections=tuple(sections), claims=tuple(claims),
                      not_verified=tuple(dict(n) for n in not_verified))


def body_from_model(raw: Mapping[str, object] | None, *, kind: ReportKind, title: str,
                    claims: Sequence[CitedClaim],
                    not_verified: Sequence[Mapping[str, object]] = ()) -> ReportBody | None:
    """The model's proposed body ({"title", "sections": [{"heading",
    "paragraphs": [{"text", "claims": [n]}]}]}) with FDI's own figure tables
    appended. None when there is no usable section. A paragraph without a
    `claims` list cites the [n] markers in its text."""
    if raw is None:
        return None
    sections_raw = raw.get("sections")
    if not isinstance(sections_raw, list):
        return None
    sections: list[Section] = []
    for s in sections_raw[:MAX_SECTIONS]:
        if not isinstance(s, Mapping):
            continue
        heading = " ".join(str(s.get("heading") or "").split())[:MAX_HEADING_CHARS]
        paras: list[Paragraph] = []
        raw_paras = s.get("paragraphs")
        for p in (raw_paras if isinstance(raw_paras, list) else [])[:MAX_PARAGRAPHS]:
            if isinstance(p, str):
                p = {"text": p}
            if not isinstance(p, Mapping):
                continue
            text = str(p.get("text") or "").strip()[:MAX_PARAGRAPH_CHARS]
            if not text:
                continue
            refs = p.get("claims")
            numbers = tuple(int(r) for r in refs if isinstance(r, int)
                            and not isinstance(r, bool)) if isinstance(refs, list) else ()
            if not numbers:
                numbers = tuple(int(m) for m in _MARKERS.findall(text))
            paras.append(Paragraph(text, tuple(dict.fromkeys(numbers))))
        if heading and paras:
            sections.append(Section(heading=heading, paragraphs=tuple(paras)))
    if not sections:
        return None
    tables = figure_tables(claims)
    if tables:
        sections.append(Section(heading="Figures", tables=tuple(tables)))
    proposed = " ".join(str(raw.get("title") or "").split())[:MAX_HEADING_CHARS]
    return ReportBody(title=proposed or title, kind=kind, sections=tuple(sections),
                      claims=tuple(claims), not_verified=tuple(dict(n) for n in not_verified))


def _cited(claims: Sequence[CitedClaim], numbers: Sequence[int]) -> list[Claim]:
    by_n = {c.n: c for c in claims}
    return [cl for n in numbers if n in by_n and (cl := _claim(by_n[n])) is not None]


def validate_body(body: ReportBody) -> list[str]:
    """Every breach of the rule, as readable problems; empty when the body may
    be saved. Figures are matched at the precision printed ("18.2%" matches a
    verified 18.2203), against the Claims the paragraph or table cites."""
    problems: list[str] = []
    n_max = len(body.claims)
    every = _cited(body.claims, [c.n for c in body.claims])
    for f in unverified_figures(body.title, every):
        problems.append(f"the title states {format(f, 'f')}, which no verified Claim does")
    for s in body.sections:
        for f in unverified_figures(s.heading, every):
            problems.append(f"heading \"{s.heading}\" states {format(f, 'f')}, which no "
                            "verified Claim does")
        for i, p in enumerate(s.paragraphs, 1):
            where = f"\"{s.heading}\" paragraph {i}"
            if not p.claims:
                problems.append(f"{where} cites no verified Claim")
                continue
            unknown = [n for n in p.claims if not 1 <= n <= n_max]
            if unknown:
                problems.append(f"{where} cites Claim(s) {unknown} that do not exist")
            for f in unverified_figures(p.text, _cited(body.claims, p.claims)):
                problems.append(f"{where} states {format(f, 'f')}, which no Claim it cites "
                                "verifies")
        for t in s.tables:
            cited = _cited(body.claims, t.claims)
            for row in t.rows:
                for cell in row[1:]:
                    clean = _MARKERS.sub(" ", cell)
                    if figures_in(clean) and unverified_figures(clean, cited):
                        problems.append(f"table \"{t.title}\" prints {cell!r}, which no "
                                        "Claim it cites verifies")
    return problems


# --------------------------------------------------------------------------
# Serialisation
# --------------------------------------------------------------------------


def body_to_dict(body: ReportBody) -> dict[str, object]:
    return {
        "title": body.title, "kind": body.kind.value,
        "sections": [{
            "heading": s.heading,
            "paragraphs": [{"text": p.text, "claims": list(p.claims)} for p in s.paragraphs],
            "tables": [{"title": t.title, "columns": list(t.columns),
                        "rows": [list(r) for r in t.rows], "claims": list(t.claims)}
                       for t in s.tables],
        } for s in body.sections],
        "claims": [{"n": c.n, "finding": c.finding, "claim": dict(c.claim),
                    "citations": [asdict(x) for x in c.citations]} for c in body.claims],
        "not_verified": [dict(n) for n in body.not_verified],
    }


def _opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _opt(value: object) -> str | None:
    return str(value) if isinstance(value, str) and value else None


def body_from_dict(raw: Mapping[str, object]) -> ReportBody:
    def citations(items: object) -> tuple[Citation, ...]:
        out: list[Citation] = []
        for x in items if isinstance(items, list) else []:
            if isinstance(x, Mapping) and x.get("evidence_id"):
                out.append(Citation(
                    evidence_id=str(x["evidence_id"]), doc_id=_opt(x.get("doc_id")),
                    doc_key=_opt(x.get("doc_key")), fiscal_year=_opt(x.get("fiscal_year")),
                    page=_opt_int(x.get("page")), section=_opt(x.get("section")),
                    row_label=_opt(x.get("row_label")),
                    column_header=_opt(x.get("column_header"))))
        return tuple(out)

    def ints(items: object) -> tuple[int, ...]:
        return tuple(i for i in (items if isinstance(items, list) else [])
                     if isinstance(i, int) and not isinstance(i, bool))

    sections: list[Section] = []
    for s in raw.get("sections") or []:  # type: ignore[attr-defined]
        if not isinstance(s, Mapping):
            continue
        paras = s.get("paragraphs")
        tables = s.get("tables")
        sections.append(Section(
            heading=str(s.get("heading") or ""),
            paragraphs=tuple(Paragraph(str(p.get("text") or ""), ints(p.get("claims")))
                             for p in (paras if isinstance(paras, list) else [])
                             if isinstance(p, Mapping)),
            tables=tuple(Table(str(t.get("title") or ""),
                               tuple(str(c) for c in t.get("columns") or []),
                               tuple(tuple(str(c) for c in r) for r in t.get("rows") or []),
                               ints(t.get("claims")))
                         for t in (tables if isinstance(tables, list) else [])
                         if isinstance(t, Mapping)),
        ))
    claims_raw = raw.get("claims")
    claims = tuple(CitedClaim(int(c["n"]), dict(c.get("claim") or {}),
                              str(c.get("finding") or ""), citations(c.get("citations")))
                   for c in (claims_raw if isinstance(claims_raw, list) else [])
                   if isinstance(c, Mapping) and isinstance(c.get("n"), int))
    nv = raw.get("not_verified")
    return ReportBody(
        title=str(raw.get("title") or ""), kind=ReportKind(str(raw.get("kind"))),
        sections=tuple(sections), claims=claims,
        not_verified=tuple(dict(n) for n in (nv if isinstance(nv, list) else [])
                           if isinstance(n, Mapping)),
    )


# --------------------------------------------------------------------------
# Renderings
# --------------------------------------------------------------------------

_NOT_VERIFIED_HEADING: Final = "Not verified"
_NOT_VERIFIED_NOTE: Final = (
    "The statements below were investigated but did not verify against the Reports. "
    "They are listed for completeness and are not conclusions of this report.")


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(body: ReportBody, *, generated_from: str | None = None) -> str:
    lines = [f"# {body.title}", ""]
    meta = f"_{KIND_LABELS[body.kind]}"
    if generated_from:
        meta += f" -- from Research session {generated_from}"
    lines += [meta + "_", ""]
    for s in body.sections:
        lines += [f"## {s.heading}", ""]
        for p in s.paragraphs:
            lines += [p.text, ""]
        for t in s.tables:
            lines += [f"**{t.title}**", "",
                      "| " + " | ".join(_md_cell(c) for c in t.columns) + " |",
                      "|" + "---|" * len(t.columns)]
            lines += ["| " + " | ".join(_md_cell(c) for c in r) + " |" for r in t.rows]
            lines.append("")
    if body.not_verified:
        lines += [f"## {_NOT_VERIFIED_HEADING}", "", f"_{_NOT_VERIFIED_NOTE}_", ""]
        lines += [f"- {n.get('text')} -- {n.get('status')}: {n.get('reason')}"
                  for n in body.not_verified]
        lines.append("")
    if body.claims:
        lines += ["## Sources", ""]
        for c in body.claims:
            where = "; ".join(x.label() for x in c.citations) or "Evidence not located"
            lines.append(f"{c.n}. {c.text} -- {where}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _h(text: object) -> str:
    return html.escape(str(text), quote=True)


def _linked(text: str) -> str:
    """Escaped text whose [n] markers link to the source list."""
    return _MARKERS.sub(lambda m: f'<a href="#src-{m.group(1)}">[{m.group(1)}]</a>', _h(text))


def render_html(body: ReportBody, *, generated_from: str | None = None) -> str:
    out = ["<!doctype html>", '<html lang="en"><head><meta charset="utf-8">',
           f"<title>{_h(body.title)}</title>",
           "<style>body{font-family:system-ui,sans-serif;max-width:52rem;margin:2rem auto;"
           "padding:0 1rem;line-height:1.5}table{border-collapse:collapse;margin:1rem 0}"
           "th,td{border:1px solid #999;padding:.25rem .5rem;text-align:right}"
           "th:first-child,td:first-child{text-align:left}.nv{color:#555}</style>",
           "</head><body>", f"<h1>{_h(body.title)}</h1>"]
    meta = KIND_LABELS[body.kind]
    if generated_from:
        meta += f" -- from Research session {generated_from}"
    out.append(f"<p><em>{_h(meta)}</em></p>")
    for s in body.sections:
        out.append(f"<h2>{_h(s.heading)}</h2>")
        out += [f"<p>{_linked(p.text)}</p>" for p in s.paragraphs]
        for t in s.tables:
            out.append(f"<table><caption>{_h(t.title)}</caption><thead><tr>"
                       + "".join(f"<th>{_h(c)}</th>" for c in t.columns) + "</tr></thead><tbody>")
            out += ["<tr>" + "".join(f"<td>{_linked(c)}</td>" for c in r) + "</tr>"
                    for r in t.rows]
            out.append("</tbody></table>")
    if body.not_verified:
        out += [f'<h2>{_NOT_VERIFIED_HEADING}</h2>', f'<p class="nv"><em>{_h(_NOT_VERIFIED_NOTE)}'
                '</em></p>', '<ul class="nv">']
        out += [f"<li>{_h(n.get('text'))} -- {_h(n.get('status'))}: {_h(n.get('reason'))}</li>"
                for n in body.not_verified]
        out.append("</ul>")
    if body.claims:
        out += ["<h2>Sources</h2>", "<ol>"]
        for c in body.claims:
            where = "; ".join(x.label() for x in c.citations) or "Evidence not located"
            out.append(f'<li id="src-{c.n}">{_h(c.text)} -- {_h(where)}</li>')
        out.append("</ol>")
    out.append("</body></html>")
    return "\n".join(out) + "\n"
