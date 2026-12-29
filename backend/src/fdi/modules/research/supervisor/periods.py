"""The Fiscal years a turn asks about, read in code (F-AN-7, F-AN-8): relative
periods ("last financial year", "latest", "the year before") resolved against
today and the Fiscal years FDI holds for the Company -- never the model's own
clock -- the years the Invitee stated, so one only the model gave is not
researched (#137), and the previous answer's scope a follow-up carries. Pure."""

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final

from fdi.modules.companies.domain.issuer import fiscal_year_period

# An Invitee-written year: "FY2025-26", "FY26", "2025-26", "2025".
_EXPLICIT: Final = re.compile(r"\bFY\s*'?\d{2}|(?<!\d)(?:19|20)\d{2}(?!\d)", re.IGNORECASE)

# Back one year from the year the conversation is about (or, with none, the
# latest completed one): "the year before", "a year earlier", "prior year".
_BEFORE: Final = re.compile(
    r"\b(?:the\s+)?year\s+before(?!\s+last)(?:\s+that)?\b|\b(?:a|one)\s+year\s+"
    r"(?:earlier|prior|before)\b|\b(?:the\s+)?(?:previous|prior|preceding)\s+"
    r"(?:financial\s+|fiscal\s+)?year\b", re.IGNORECASE)

# The latest completed Fiscal year FDI holds a Report of.
_LATEST: Final = re.compile(
    r"\b(?:the\s+)?year\s+before\s+last\b|\b(?:the\s+)?(?:latest|most\s+recent|newest)\b"
    r"(?:\s+(?:financial\s+|fiscal\s+)?year)?|\blast\s+(?:financial\s+|fiscal\s+)?year\b"
    r"|\blast\s+fy\b|\b(?:this|current)\s+(?:financial\s+|fiscal\s+)?(?:year|fy)\b",
    re.IGNORECASE)

# A question over several years, or one placed by another ("the year after"):
# which years it means is the model's to read.
_SPAN: Final = re.compile(
    r"\byears\b|\byear[\s-]+(?:on|over)[\s-]+year\b|\b(?:yoy|cagr|trends?|trending|growth|grow"
    r"|grew|grown|growing|chang(?:e|es|ed|ing)|increas(?:e|es|ed|ing)|decreas(?:e|es|ed|ing)"
    r"|declin(?:e|es|ed|ing)|improv(?:e|es|ed|ing)|risen|rose|fell|fallen|histor(?:y|ical)"
    r"|over\s+time|since)\b|\b(?:next|following)\s+(?:financial\s+|fiscal\s+)?year\b"
    r"|\byear\s+(?:after|later|ago)\b", re.IGNORECASE)

# "2024-25", "FY 2024-2025", "24-25": one Fiscal year.
_TWO_YEARS: Final = re.compile(
    r"(?<![\d.,-])(?:(?:19|20)(\d{2})|(\d{2}))\s*[-\u2013/]\s*(?:(?:19|20)(\d{2})|(\d{2}))"
    r"(?![\d.,-]?\d)")
# "FY25", "FY2025", "2025": the Fiscal year ending in it, or starting in it.
_ONE_YEAR: Final = re.compile(
    r"\bFY\s*'?(?:(?:19|20)(\d{2})|(\d{2}))(?!\d)|(?<!\d)((?:19|20)\d{2})(?!\d)", re.IGNORECASE)


def current_fiscal_year(today: date) -> str:
    """The Indian Fiscal year (April-March) `today` falls in."""
    start = today.year if today.month >= 4 else today.year - 1
    return f"FY{start}-{(start + 1) % 100:02d}"


def _shift(label: str, years: int) -> str | None:
    period = fiscal_year_period(label)
    if period is None:
        return None
    start = period[1].year + years
    return f"FY{start}-{(start + 1) % 100:02d}"


def states_period(text: str) -> bool:
    """Whether `text` itself names a Fiscal year or a relative period."""
    return any(p.search(text) for p in (_EXPLICIT, _BEFORE, _LATEST))


def _label(start: int) -> str:
    return f"FY{start}-{(start + 1) % 100:02d}"


def stated_years(texts: Sequence[str]) -> list[str]:
    """Every Fiscal year the Invitee's own `texts` may mean, newest first.
    Generous on purpose, since it only decides which of the model's years to
    believe: a lone "2025" may be the year ending or starting in it, and
    "FY2022-23 to FY2024-25" states the year between them too."""
    starts: set[int] = set()
    for text in texts:
        here: set[int] = set()
        rest = text
        for m in _TWO_YEARS.finditer(text):
            first, second = int(m[1] or m[2]), int(m[3] or m[4])
            if (first + 1) % 100 == second:
                here.add((1900 if m[0].startswith("19") and m[1] else 2000) + first)
                rest = rest.replace(m[0], " ", 1)
        for m in _ONE_YEAR.finditer(rest):
            year = int(m[3]) if m[3] else 2000 + int(m[1] or m[2])
            here |= {year - 1, year}
        if here:
            starts |= set(range(min(here), max(here) + 1))
    return [_label(y) for y in sorted(starts, reverse=True)]


def resolve_fiscal_years(
    question: str, *, understood: Sequence[str], carried: Sequence[str],
    held: Mapping[str, tuple[str, Sequence[str]]], today: date, stated: Sequence[str] = (),
) -> tuple[list[str], str | None]:
    """The Fiscal years a turn is about, and a note saying how a relative
    period was read (None when none was). `understood` is the model's reading,
    `carried` the previous answer's years, `held` company_id -> (name, the
    Fiscal years FDI holds a Report of), `stated` the years the Invitee gave
    earlier in the conversation or picked with the question.

    A year the Invitee wrote is the model's to read. Otherwise "the year
    before" moves back from the carried year, and "latest" / "last financial
    year" / "this year" is each Company's latest Report up to the last
    completed Fiscal year (the running year's Report is not filed yet) --
    unless the model's years already hold those (a growth "over the previous
    year" needs both). With no relative period, the model's years the Invitee
    stated (#137), else the carried ones, else the latest Report -- but a
    question over several years ("the last three years", "growth") keeps the
    model's reading, unless FDI holds none of those years."""
    years, note = _relative(question, understood=understood, carried=carried, held=held,
                            today=today, stated=stated)
    if note is None or years == list(understood) or not set(years) <= set(understood):
        return years, note
    return list(understood), None


def _relative(
    question: str, *, understood: Sequence[str], carried: Sequence[str],
    held: Mapping[str, tuple[str, Sequence[str]]], today: date, stated: Sequence[str],
) -> tuple[list[str], str | None]:
    if _EXPLICIT.search(question):
        return list(understood), None
    before = _BEFORE.search(question)
    if before is not None and carried:
        anchor = min(carried)
        shifted = _shift(anchor, -1)
        if shifted is not None:
            return [shifted], f"\"{before.group(0)}\" read as {shifted}, the year before {anchor}"
    latest = before or _LATEST.search(question)
    if latest is None:
        return _unnamed(question, understood=understood, carried=carried, held=held,
                        today=today, stated=stated)
    phrase = latest.group(0)
    back = 1 if re.search(r"before\s+last", phrase, re.IGNORECASE) else 0
    return latest_years(held, today, read=f"\"{phrase}\" read as", back=back)


def _unnamed(
    question: str, *, understood: Sequence[str], carried: Sequence[str],
    held: Mapping[str, tuple[str, Sequence[str]]], today: date, stated: Sequence[str],
) -> tuple[list[str], str | None]:
    """The years of a question that names none."""
    known = {*stated, *stated_years([question]), *carried}
    kept = [y for y in understood if y in known]
    filed = {y for _, years in held.values() for y in years}
    if _SPAN.search(question):
        return list(understood if kept or filed & set(understood) else carried), None
    if kept or carried:
        return kept or list(carried), None
    return latest_years(held, today) if filed else ([], None)


def latest_years(held: Mapping[str, tuple[str, Sequence[str]]], today: date, *,
                 read: str = "No year named: read", back: int = 0,
                 ) -> tuple[list[str], str]:
    """Each Company's latest Report up to the last completed Fiscal year
    (`back` years before it), and a note saying so; with no Company held, the
    last completed Fiscal year itself."""
    running = current_fiscal_year(today)
    completed = _shift(running, -1)
    assert completed is not None
    years: list[str] = []
    found: list[str] = []
    for name, fys in held.values():
        filed = sorted((y for y in fys if y <= completed), reverse=True)
        if len(filed) > back:
            if filed[back] not in years:
                years.append(filed[back])
            found.append(f"{filed[back]} for {name}")
    if not years:
        target = _shift(completed, -back)
        assert target is not None
        return [target], f"{read} {target} (today falls in {running})"
    return sorted(years, reverse=True), (
        f"{read} the latest Report FDI holds: {'; '.join(found)} "
        f"({running}, the running year, has no filed Report yet)")


def _items(value: object) -> list[object]:
    return list(value) if isinstance(value, list | tuple) else []


def carried_scope(
    messages: Sequence[tuple[str, Mapping[str, object] | None]],
) -> dict[str, object]:
    """The scope the last answer that resolved a Company was given (oldest
    first, as (role, scope)): its Companies, Fiscal years and basis -- what a
    follow-up that names none of them is about."""
    for role, scope in reversed(messages):
        if role != "assistant" or not isinstance(scope, Mapping):
            continue
        ids = [c for c in _items(scope.get("company_ids")) if isinstance(c, str)]
        if not ids:
            continue
        years = [y for y in _items(scope.get("fiscal_years")) if isinstance(y, str)]
        names = [str(c["name"]) for c in _items(scope.get("companies"))
                 if isinstance(c, Mapping) and c.get("name")]
        basis = scope.get("basis")
        return {"company_ids": ids, "company_names": names, "fiscal_years": years,
                "basis": basis if basis in ("consolidated", "standalone") else None}
    return {}
