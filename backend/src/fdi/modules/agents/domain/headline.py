"""What a Claim's own words say about a headline total or the Report's unit, set
against the Financial facts (#182). Pure.

A Claim that names its Concept is checked against the Financial fact. One that
does not -- a figure Claim without a Concept, or a qualitative Claim that quotes
a figure -- used to be checked against page text alone, so a page that says
"profit after tax was 88,888 crore" was enough to verify it. Here the sentence
itself is read: `<headline name> <plain linking words> <amount>`.

Every answer passes through this, so it is built to stay silent when in doubt.
The linking words are an allow-list: a segment, a quarter, a change, a combined
total, another entity or an approximation is not a statement of the total.

An amount belongs to ONE Fiscal year, and a sentence often gives two ("... for
FY 2026 was X, higher than the previous year's ... of Y"). So each amount is
bound to the year printed with it. When the words leave the year open --
several years, a comparison, two amounts and no year -- the statement says so
(`year_open`) and agrees with the value of any year it could mean.

A figure agrees when it equals ANY value FDI holds for the Concept (either basis
unless the sentence names one, every Report's print of a restated year), in any
unit, at the precision stated, whatever its sign -- FDI has wrong-signed facts,
and there the page is right. When FDI lacks a value the words may refer to,
there is nothing to say.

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
# that may hold them: every group must be held, any value may match. "Total
# revenue" is used for revenue from operations and for total income alike, so
# both must be known before a page is doubted. Left out because Reports use the
# name for more than one figure: "profit for the year" and "net profit" (often
# the owners' share), "total equity" (with or without non-controlling
# interests), "net worth" (the Companies Act defines it apart from equity).
_HEADLINES: Final[tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]] = (
    (r"revenues? from operations", (("RFOGRS", "RFONET"),)),
    (r"total revenues?", (("RFOGRS", "RFONET"), ("TOTRNOTINR",))),
    (r"total income", (("TOTRNOTINR",),)),
    (r"profit before tax|pbt", (("PBTR",),)),
    (r"profit after tax|pat", (("PATR",),)),
    (r"total assets", (("TOTNCNCA",),)),
)
HEADLINE_TAGS: Final = tuple(dict.fromkeys(
    t for _, groups in _HEADLINES for tags in groups for t in tags))

_SCALE: Final = r"lakh crore|thousand crore|crores?|lakhs?|million|billion"
_LINK: Final = (
    r"(?:for|in|the|this|fiscal|financial|year|ended|ending|as|at|on|of|was|were|is|are|be"
    r"|has|had|been|stood|to|came|amounted|totalled|totaled|reached|rose|fell|grew|increased"
    r"|decreased|declined|reported|recorded|stated|correct|actual|consolidated|standalone"
    r"|basis|company|group|total|inr|rs)")
_PART_OR_CHANGE: Final = re.compile(
    r"\b(?:entit(?:y|ies)|segments?|vertical|division|geograph\w*|domestic|exports?|quarter\w*|q[1-4]|h[12]"
    r"|half|months?|subsidiar\w*|associates?|joint ventures?|attributable|growth|change"
    r"|increase in|decrease in|decline in|share of|excluding|adjusted|pro ?forma"
    r"|discontinued|continuing|before exceptional|guidance|target|expected|budget\w*)\b"
    r"|% of|per ?cent of")
_YEAR: Final = re.compile(
    # "FY2025-26", "2025-26", "2025-2026"
    r"\b(?:(?:fy|fiscal(?: year)?|financial year) ?'?)?(?:20)?(?P<a>\d{2}) ?[-\u2013/] ?"
    r"(?:20)?(?P<b>\d{2})\b(?![\d,.]*\d)"
    # "FY 2026", "FY26", "fiscal 2026": the year it ends in
    r"|\b(?:fy|fiscal(?: year)?|financial year) ?'?(?:20)?(?P<c>\d{2})\b"
    # "31st March, 2026", "March 31, 2026", "31.03.2026"
    r"|\b(?:\d{1,2}(?:st)? ?)?march,?(?: \d{1,2}(?:st)?)?,? 20(?P<d>\d{2})\b"
    r"|\b31[./-]0?3[./-]20(?P<e>\d{2})\b"
    # any other date: a period that is not a Fiscal year's end
    r"|\b(?:\d{1,2}(?:st|nd|rd|th)? ?)?(?P<other>january|february|april|may|june|july|august"
    r"|september|october|november|december),?(?: \d{1,2}(?:st|nd|rd|th)?)?,? 20\d{2}\b"
    # "2026"
    r"|(?<![\d,.\u20b9])\b20(?P<f>\d{2})\b(?![\d,.]*\d)")
_MARK: Final = re.compile(r"<(\d{2}|x)>")
_AMOUNT: Final = rf"(?P<n>-?\d[\d,]*(?:\.\d+)?)\)? ?(?P<s>{_SCALE})\b"
_FOREIGN: Final = re.compile(r"\((?:us ?\$|usd|\$)[^)]*\)|(?:us ?\$|usd|\$) ?[\d,.]+(?: \w+)?")
_COMPARED: Final = re.compile(
    r"\b(?:previous|prior|preceding|last|earlier|compar\w+|against|versus|vs|from|up|down"
    r"|higher|lower|respectively)\b(?! operations)")
_AFTER: Final = re.compile(
    r"\s*,?\s*\(?(?:in|for|during|as at|as on|as of)?\s*(?:the )?(?:(?:fiscal|financial) )?"
    r"(?:year )?(?:ended )?(?:(?P<year><\d{2}>)|(?P<rel>previous|prior|preceding|last|earlier))")
# Whose figure the sentence gives: "Diligenta's ...", "X reported ...".
_SUBJECT: Final = re.compile(
    r"((?:[A-Z][\w&.]*)(?: (?:[A-Z][\w&.]*|and|of))*)"
    r"(?:'s\b|' |\s(?:has )?(?:reported|posted|recorded|earned|had)\b)")
_COMMON: Final = frozenset({"the", "company", "group", "limited", "ltd", "ltd.", "report",
                            "and", "of", "it"})


@dataclass(frozen=True)
class HeadlineStatement:
    """A total one sentence states: the tags that may hold it (a value of every
    group must be held to doubt it), the amount as printed, its scale in rupees,
    the Fiscal years the words tie it to (() for none), whether they leave the
    year open, and the basis they name."""

    concepts: tuple[tuple[str, ...], ...]
    printed: str
    value: Decimal
    scale: Decimal
    fiscal_years: tuple[str, ...] = ()
    year_open: bool = False
    basis: str | None = None

    @property
    def tags(self) -> tuple[str, ...]:
        return tuple(t for group in self.concepts for t in group)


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


def _mark_year(m: re.Match[str]) -> str:
    """A year as printed -> " <26> ", the two digits it ends in; <x> for a date
    that is no Fiscal year's end. Numbers that only look like a range stay."""
    if m["other"]:
        return " <x> "
    if m["a"]:
        return f" <{m['b']}> " if (int(m["a"]) + 1) % 100 == int(m["b"]) else m[0]
    return f" <{m['c'] or m['d'] or m['e'] or m['f']}> "


def _label(mark: str) -> str:
    end = int(mark)
    return f"FY20{(end - 1) % 100:02d}-{end:02d}"


def headline_statements(text: str, *, company_name: str = "") -> list[HeadlineStatement]:
    """The headline totals `text` plainly states, in order; [] for none."""
    straight = " ".join(text.replace("\u2019", "'").split())
    subject = _SUBJECT.search(straight)
    if subject is not None and not _is_company(subject[1], company_name):
        return []
    low = _FOREIGN.sub(" ", straight.casefold())
    if _PART_OR_CHANGE.search(low):
        return []
    plain = " ".join(_YEAR.sub(_mark_year, low).split())
    marks = _MARK.findall(plain)
    if "x" in marks:
        return []
    amounts = len(re.findall(_AMOUNT, plain))
    found: list[tuple[int, HeadlineStatement]] = []
    for name, groups in _HEADLINES:
        for m in re.finditer(rf"\b(?:{name})\b(?:[\s,:()\u2013\u20b9-]|<\d{{2}}>|{_LINK}\b\.?)*"
                             + _AMOUNT, plain):
            value, scale = parse_decimal(m["n"]), scale_of(m["s"])
            if value is None or scale is None:
                continue
            before, after = plain[:m.start("n")], plain[m.end():]
            named = list(dict.fromkeys(_MARK.findall(before)))
            tail = _AFTER.match(after)
            if tail is not None and tail["year"]:
                named = list(dict.fromkeys([*named, tail["year"][1:-1]]))
            year_open = (len(named) > 1 or bool(_COMPARED.search(before))
                         or (tail is not None and bool(tail["rel"]))
                         or (not named and (bool(marks) or amounts > 1)))
            years = dict.fromkeys(marks) if year_open else named
            bases = [b for b in ("consolidated", "standalone") if b in before]
            other = any(b in after for b in ("consolidated", "standalone"))
            found.append((m.start(), HeadlineStatement(
                groups, f"{m['n']} {m['s']}", value, scale,
                tuple(_label(y) for y in years), year_open,
                bases[0] if len(bases) == 1 and not other else None)))
    return [h for _, h in sorted(found, key=lambda f: f[0])]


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
