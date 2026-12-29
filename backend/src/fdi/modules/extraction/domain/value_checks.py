"""Does a value agree with its own evidence (#190)? Two checks, both applied
when a value is shown, never stored (ADR-0004), so they judge every stored read
and cost no model call. A value that fails one is kept as read and needs review.

* `quotation_problems` -- the model returns a figure and the text it read it
  from. A figure that text contradicts was misread: 84707 quoted from
  `84,207`, or 4 from `4,288`.
* `current_tax_problem` -- a note states the NET tax, the statement states
  current and deferred tax. A net figure stored as current tax adds up without
  the deferred tax the same Report prints.

Nothing is repaired. The printed figure is not always the right one: asked for
the owners' total comprehensive income, the model once quoted the line for
their net profit. Both checks only speak when the text or the sums leave no
other reading: a correct value flagged costs an Invitee's trust in the flag.
Measured in docs/groundtruth/extraction-20261229/README.md.

Pure (`domain` law): no I/O, deterministic, never raises on any input.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from fdi.shared.numbers import printed_places

# A figure: digits, their separators, and an accounting bracket or minus before
# them. Not a note reference: `10(b)`, `8(a)`.
_FIGURE: Final = re.compile(
    r"(?P<open>\(\s*)?(?P<minus>(?<!\w)[-−])?(?:₹\s*)?(?<!\d)(?<!\d[.,])"
    r"(?P<digits>\d+(?:,\d+)*(?:\.\d+)?)(?!\d|[.,]\d|\([a-z]{1,4}\))",
    re.IGNORECASE,
)
# `9 453`: a digit group the OCR separated with a space.
_SPACED: Final = re.compile(r"(?<![\d.,])\d{1,3}(?: \d{2,3})+(?![\d.,]*\d)")
_NIL: Final = re.compile(r"(?:^|[\s|])(?:nil|none|-|–|—)(?=$|[\s|.,;)])", re.IGNORECASE)

# lakh, million and crore to units, and between each other.
_UNIT_STEPS: Final = tuple(Decimal(10) ** k for k in (2, 3, 5, 6, 7))

# More figures than this can add up to almost anything: no claim is made.
_MAX_SUMMANDS: Final = 14
_MAX_SHOWN: Final = 4


@dataclass(frozen=True)
class _Quotation:
    """The figures a quoted text prints. `cut_off` holds what a reader gets who
    stops at a separator or takes it for a decimal point: 4 and 4.288 for
    `4,288`. `parts` are the pieces of figures the OCR split."""

    printed: tuple[str, ...]
    figures: tuple[Decimal, ...]
    parts: frozenset[Decimal]
    joined: frozenset[Decimal]
    cut_off: frozenset[Decimal]
    nil: bool


def _read_quotation(text: str) -> _Quotation:
    spaced = [(m.start(), m.end()) for m in _SPACED.finditer(text)]
    printed = [text[a:b] for a, b in spaced]
    figures: list[Decimal] = []
    parts: set[Decimal] = set()
    cut_off: set[Decimal] = set()
    for m in _FIGURE.finditer(text):
        digits = m["digits"]
        number = Decimal(digits.replace(",", ""))
        negative = m["open"] is not None or m["minus"] is not None
        figures.append(-number if negative else number)
        if any(start <= m.start("digits") < end for start, end in spaced):
            parts.add(number)
        else:
            printed.append(f"({digits})" if m["open"] else f"-{digits}" if negative else digits)
        groups = digits.partition(".")[0].split(",")
        for i in range(1, len(groups)):
            head, tail = "".join(groups[:i]), "".join(groups[i:])
            cut_off |= {Decimal(head), Decimal(f"{head}.{tail}")}
    return _Quotation(
        printed=tuple(dict.fromkeys(printed)), figures=tuple(figures), parts=frozenset(parts),
        joined=frozenset(Decimal(text[a:b].replace(" ", "")) for a, b in spaced),
        cut_off=frozenset(cut_off), nil=_NIL.search(text) is not None,
    )


def _is_total(value: Decimal, figures: Sequence[Decimal]) -> bool:
    """`value` is the sum of some of `figures`, signed as printed."""
    sums = {Decimal(0)}
    for f in figures:
        sums |= {s + f for s in sums}
    return value in sums or -value in sums


def _supported(value: Decimal, q: _Quotation) -> bool:
    """Signs are not compared: whether a bracketed expense is negative is a
    matter of convention, and either sign quotes the same figure."""
    size = abs(value)
    if size == 0 and q.nil:
        return True
    whole = {abs(f) for f in q.figures}
    if size in q.joined or (size in whole and not (size in q.parts and size in q.cut_off)):
        return True
    if size in q.cut_off:
        return False
    if any(size == f * step or size * step == f for f in whole for step in _UNIT_STEPS):
        return True
    places = printed_places(size)
    if any(printed_places(f) > places and abs(f - size) * 2 <= Decimal(1).scaleb(-places)
           for f in whole):
        return True  # the same figure, rounded
    return len(q.figures) > _MAX_SUMMANDS or _is_total(value, q.figures)


def _figure(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    d = Decimal(str(value))
    # 24.0 is what JSON makes of a printed 24.00: it says nothing of places.
    return d.quantize(Decimal(1)) if d == d.to_integral_value() and abs(d) < 10**20 else d


def _plain(value: Decimal) -> str:
    return format(value, "f")


def quotation_problems(value: object, snippet: object) -> list[str]:
    """One problem per number in `value` (a scalar or a {current, prior} pair)
    that `snippet` contradicts: it prints figures, and the number is none of
    them -- whatever their signs, digit grouping or unit -- nor a nil it
    prints, nor a total of its lines. A text without figures contradicts
    nothing."""
    if not isinstance(snippet, str):
        return []
    parts = list(value.values()) if isinstance(value, Mapping) else [value]
    numbers = [n for n in map(_figure, parts) if n is not None]
    if not numbers:
        return []
    quotation = _read_quotation(snippet)
    if not quotation.figures:
        return []
    shown = ", ".join(quotation.printed[:_MAX_SHOWN])
    if len(quotation.printed) > _MAX_SHOWN:
        shown += ", ..."
    return [f"{_plain(n)} is not in the quoted text, which prints {shown}"
            for n in dict.fromkeys(numbers) if not _supported(n, quotation)]


CURRENT_TAX: Final = "CT"
_PROFIT_BEFORE_TAX, _DEFERRED_TAX, _PROFIT_AFTER_TAX = "PBTR", "DT", "PATR"
_ROUNDING: Final = Decimal(2)
"""Three figures rounded to a whole unit can be this far out, so a deferred tax
this small proves nothing."""


def current_tax_problem(values_by_tag: Mapping[str, object]) -> str | None:
    """Why the current tax of one Report (effective values, by standard tag)
    cannot be right: profit before tax less it is ALREADY the profit after tax,
    though the Report also has a deferred tax. It is then the net of the two."""
    before, current, deferred, after = (
        _figure(values_by_tag.get(tag))
        for tag in (_PROFIT_BEFORE_TAX, CURRENT_TAX, _DEFERRED_TAX, _PROFIT_AFTER_TAX)
    )
    if before is None or current is None or deferred is None or after is None:
        return None
    if abs(deferred) <= _ROUNDING or before - abs(current) != after:
        return None
    return (f"{_plain(current)} is the whole tax charge (profit before tax less profit after "
            f"tax), but the Report also has a deferred tax of {_plain(deferred)}")
