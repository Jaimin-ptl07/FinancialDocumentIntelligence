"""What a Claim's own words say about a headline total or the Report's unit, set
against the Financial facts (#182). Pure.

A Claim that names its Concept is checked against the Financial fact. One that
does not -- a figure Claim without a Concept, or a qualitative Claim that quotes
a figure -- used to be checked against page text alone, so a page that says
"profit after tax was 88,888 crore" was enough to verify it. Here the sentence
itself is read: `<headline name> <plain linking words> <amount>`.

Every answer passes through this, so it is built to stay silent when in doubt.
The linking words are an allow-list: a segment, a quarter, a change, a combined
total, another entity or an approximation is not a statement of the total and
yields None. A figure agrees when it equals ANY value FDI holds for the Concept
(either basis unless the sentence names one, every Report's print of a restated
year), in any unit, at the precision stated, whatever its sign -- FDI has
wrong-signed facts, and there the page is right.

A conflict verifies neither side: the Claim ends `contradicted` and its reason
names both figures.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from fdi.modules.agents.domain.claims import FactView, scale_of, tolerance_for
from fdi.shared.numbers import parse_decimal
from fdi.shared.reporting_unit import ReportingUnit, unit_from_text

# The statement totals whose names mean one thing in any Report, with the tags
# that may hold them. Not "net profit" (often the owners' share) nor "net
# worth" (the Companies Act defines it apart from total equity).
_HEADLINES: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (r"revenue from operations", ("RFOGRS", "RFONET")),
    (r"total (?:income|revenue)", ("TOTRNOTINR",)),
    (r"profit before tax|pbt", ("PBTR",)),
    (r"profit after tax|profit for the year|pat", ("PATR",)),
    (r"total assets", ("TOTNCNCA",)),
    (r"total equity", ("TOTEQNR",)),
)
HEADLINE_TAGS: Final = tuple(t for _, tags in _HEADLINES for t in tags)

_SCALE: Final = r"lakh crore|thousand crore|crores?|lakhs?|million|billion"
_LINK: Final = (
    r"(?:for|in|the|this|fiscal|financial|year|ended|ending|as|at|on|of|was|were|is|are|be"
    r"|has|had|been|stood|to|came|amounted|totalled|totaled|reached|rose|fell|grew|increased"
    r"|decreased|declined|reported|recorded|stated|correct|actual|consolidated|standalone"
    r"|basis|company|group|total|inr|rs)")
_PART_OR_CHANGE: Final = re.compile(
    r"\b(?:segments?|vertical|division|geograph\w*|domestic|exports?|quarter\w*|q[1-4]|h[12]"
    r"|half|months?|subsidiar\w*|associates?|joint ventures?|attributable|growth|change"
    r"|increase in|decrease in|decline in|share of|excluding|adjusted|pro ?forma"
    r"|discontinued|continuing|before exceptional|guidance|target|expected|budget\w*)\b"
    r"|% of|per ?cent of")
_FY: Final = re.compile(r"\bfy ?'?(?:20)?(\d{2})\s?[-\u2013/]\s?(?:20)?(\d{2})\b"
                        r"|\b20(\d{2})\s?[-\u2013/]\s?(?:20)?(\d{2})\b")
_DATE: Final = re.compile(
    r"\b(?:\d{1,2}(?:st)? )?(?:march|december)(?: \d{1,2})?,? (?:19|20)\d{2}\b")
# Whose figure the sentence gives: "Diligenta's ...", "X reported ...".
_SUBJECT: Final = re.compile(
    r"((?:[A-Z][\w&.]*)(?: (?:[A-Z][\w&.]*|and|of))*)"
    r"(?:'s\b|' |\s(?:has )?(?:reported|posted|recorded|earned|had)\b)")
_COMMON: Final = frozenset({"the", "company", "group", "limited", "ltd", "ltd.", "report",
                            "and", "of", "it"})


@dataclass(frozen=True)
class HeadlineStatement:
    """A total one sentence states: the tags that may hold it, the amount as
    printed, its scale in rupees, and the Fiscal years and basis the sentence
    names (() and None when it names none)."""

    concepts: tuple[str, ...]
    printed: str
    value: Decimal
    scale: Decimal
    fiscal_years: tuple[str, ...] = ()
    basis: str | None = None


def _is_company(subject: str, company_name: str) -> bool:
    """Is `subject` how a sentence would name the Claim's Company: its
    initials, or words that are all in its name ("Reliance" for Reliance
    Industries Limited, but not "Reliance Retail")?"""
    said = [w for w in subject.casefold().split() if w not in _COMMON]
    if not said:
        return True
    name = company_name.casefold().split()
    initials = "".join(w[0] for w in name)
    short = "".join(w[0] for w in name if w not in _COMMON)
    return all(w in name for w in said) or (len(said) == 1 and said[0] in (initials, short))


def headline_statement(text: str, *, company_name: str = "") -> HeadlineStatement | None:
    """The headline total `text` states, or None when it states none plainly."""
    straight = " ".join(text.replace("\u2019", "'").split())
    subject = _SUBJECT.search(straight)
    if subject is not None and not _is_company(subject[1], company_name):
        return None
    low = straight.casefold()
    if _PART_OR_CHANGE.search(low):
        return None
    years = tuple(dict.fromkeys(
        f"FY20{m[1] or m[3]}-{m[2] or m[4]}" for m in _FY.finditer(low)))
    plain = " ".join(_DATE.sub(" ", _FY.sub(" ", low)).split())
    for name, tags in _HEADLINES:
        m = re.search(
            rf"\b(?:{name})\b(?:[\s,:()\u2013-]|{_LINK}\b\.?|\u20b9)*"
            rf"(?P<n>-?\d[\d,]*(?:\.\d+)?)\)? ?(?P<s>{_SCALE})\b", plain)
        if m is None:
            continue
        value, scale = parse_decimal(m["n"]), scale_of(m["s"])
        if value is None or scale is None:
            return None
        bases = [b for b in ("consolidated", "standalone") if b in low]
        return HeadlineStatement(tags, f"{m['n']} {m['s']}", value, scale, years,
                                 bases[0] if len(bases) == 1 else None)
    return None


def figure_conflict(stated: HeadlineStatement, held: Sequence[FactView]) -> str:
    """Why `stated` contradicts every value FDI holds for it, naming both; ""
    when it equals one of them, or FDI holds none in a known unit."""
    comparable = [f for f in held if f.unit.known]
    for f in comparable:
        actual = abs(f.value * f.unit.scale / stated.scale)
        if abs(abs(stated.value) - actual) <= tolerance_for(stated.value):
            return ""
    if not comparable:
        return ""
    f = comparable[0]
    return (f"the Financial fact is {f.printed or f.value} {f.unit.label}, "
            f"but the cited text states {stated.printed}")


# --------------------------------------------------------------------------
# The unit of the whole Report
# --------------------------------------------------------------------------

_LOCAL: Final = re.compile(
    r"\b(?:in|of|under|for) (?:this |the )?(?:notes?|tables?|schedules?|annexures?|sections?)\b"
    r"|\b(?:except|unless|other than|some|certain)\b")
_WHOLE: Final = re.compile(r"\b(?:annual report|reports?|financial statements|filing)\b")
_AMOUNTS: Final = re.compile(r"\b(?:amounts|figures|values|numbers)\b")
_NOT_UNIT: Final = re.compile(
    rf"\b(?:not|rather than|instead of) (?:in )?(?:\u20b9 ?)?(?:{_SCALE})\b")
_IN_UNIT: Final = re.compile(rf"\bin (?:\u20b9|rs\.?|inr|rupees)? ?(?P<s>{_SCALE})\b")


def report_wide_unit(text: str) -> ReportingUnit | None:
    """The unit `text` says the whole Report's amounts are in, or None when it
    says that of a note or a table only, names several, or says nothing."""
    low = " ".join(text.split()).casefold()
    if not (_WHOLE.search(low) and _AMOUNTS.search(low)) or _LOCAL.search(low):
        return None
    said = {m["s"].rstrip("s") for m in _IN_UNIT.finditer(_NOT_UNIT.sub(" ", low))}
    return unit_from_text(f"INR {said.pop()}") if len(said) == 1 else None


def unit_conflict(stated: ReportingUnit, held: Iterable[ReportingUnit]) -> str:
    """Why the Report is not in `stated`; "" when one of its facts is, or none
    has a known unit."""
    known = {u.label: u for u in held if u.known and u.currency is not None}
    if not known or any(u.scale == stated.scale for u in known.values()):
        return ""
    return (f"the Report's Financial facts are in {', '.join(sorted(known))}, "
            f"but the cited text states {stated.label}")
