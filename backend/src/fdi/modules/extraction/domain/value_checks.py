"""Does a value agree with its own evidence (#190)? Two checks are applied when
a value is shown, never stored (ADR-0004), so they judge every stored read and
cost no model call. A value that fails one is kept as read and needs review.

* `quotation_problems` -- the model returns a figure and the text it read it
  from. A figure that text contradicts was misread: 84707 quoted from
  `84,207`, or 4 from `4,288`.
* `current_tax_problem` -- a note states the NET tax, the statement states
  current and deferred tax. A net figure stored as current tax adds up without
  the deferred tax the same Report prints.

These two repair nothing. The printed figure is not always the right one: asked
for the owners' total comprehensive income, the model once quoted the line for
their net profit. Both only speak when the text or the sums leave no other
reading: a correct value flagged costs an Invitee's trust in the flag.

One misreading is undone, once, when a read is made and before it is stored:
`whole_value` puts back a cut-off figure, 99 quoted from `99,883`, when one
printed figure alone can be meant (ADR-0030). Anything less certain is left for
the check above to flag.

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
    if size in q.joined or (any(size == abs(f) for f in q.figures)
                            and not (size in q.parts and size in q.cut_off)):
        return True
    return size not in q.cut_off and _follows_from(value, q.figures)


def _follows_from(value: Decimal, figures: Sequence[Decimal]) -> bool:
    """`value` is one of `figures` in another unit or rounded, or a total."""
    size, whole = abs(value), {abs(f) for f in figures}
    if any(size == f * step or size * step == f for f in whole for step in _UNIT_STEPS):
        return True
    places = printed_places(size)
    if any(printed_places(f) > places and abs(f - size) * 2 <= Decimal(1).scaleb(-places)
           for f in whole):
        return True  # the same figure, rounded
    return len(figures) > _MAX_SUMMANDS or _is_total(value, figures)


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


# -- a figure cut off at a separator -------------------------------------------

MODEL_VALUE: Final = "model_value"
"""In a read's provenance: the value the model returned, when `whole_value`
replaced it. Its presence is the record that FDI did."""

# Separators where they belong: 99,883 or 1,23,456. Not a list ("notes 4,5").
_GROUPED: Final = re.compile(
    r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?|[1-9]\d?(?:,\d{2})+,\d{3}(?:\.\d+)?")
# A Field for which a small number is a likely answer in its own right.
_SMALL_BY_NATURE: Final = re.compile(
    r"%|\bper ?cent|\bper (?:\w+ )?share\b|\beps\b|\bratio\b|\brate\b|\bmargin\b(?! money)"
    r"|\bnumber\b|\bno\. of\b|\bcount\b|\bdays\b|\btimes\b", re.IGNORECASE)
_WORDS: Final = {
    1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight",
    9: "nine", 10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen",
    15: "fifteen", 16: "sixteen", 17: "seventeen", 18: "eighteen", 19: "nineteen",
    20: "twenty", 30: "thirty", 40: "forty", 50: "fifty", 60: "sixty", 70: "seventy",
    80: "eighty", 90: "ninety",
}


@dataclass(frozen=True)
class _Amount:
    """One printed figure and where it stands. `heads`: what is left of it when
    it is cut at each separator. `certain`: neither its digits nor its sign
    leave a doubt."""

    start: int
    end: int
    value: Decimal
    heads: frozenset[Decimal]
    certain: bool


def _heads(groups: Sequence[str]) -> frozenset[Decimal]:
    return frozenset(Decimal("".join(groups[:i])) for i in range(1, len(groups)))


def _amounts(text: str) -> list[_Amount]:
    """The figures `text` prints, in order."""
    out = [
        _Amount(m.start(), m.end(), Decimal(m[0].replace(" ", "")), _heads(m[0].split(" ")),
                certain=False)
        for m in _SPACED.finditer(text)
    ]
    spaced = [(a.start, a.end) for a in out]
    for m in _FIGURE.finditer(text):
        if any(start <= m.start("digits") < end for start, end in spaced):
            continue
        digits, before, after = m["digits"], text[:m.start()], text[m.end():]
        number = Decimal(digits.replace(",", ""))
        bracketed = m["open"] is not None
        out.append(_Amount(
            m.start(), m.end(), -number if bracketed or m["minus"] else number,
            _heads(digits.partition(".")[0].split(",")),
            certain=_GROUPED.fullmatch(digits) is not None
            and bracketed == (re.match(r"\s*\)", after) is not None)
            and re.match(r"[-−]", after) is None
            # `9 4,288`, `12,345 678`: a stray space may have split it
            and re.search(r"(?<!\d)\d{1,3}[ \xa0]$", before) is None
            and re.match(r"[ \xa0]\d{2,3}(?!\d|[.,]\d)", after) is None,
        ))
    return sorted(out, key=lambda a: a.start)


def _said_otherwise(size: Decimal, text: str, amounts: Sequence[_Amount]) -> bool:
    """`text` gives the number `size` outside its long figures: `4`, `Note 4`,
    `10(b)`, `four`."""
    rest = list(text)
    for a in amounts:
        if a.heads:
            rest[a.start:a.end] = " " * (a.end - a.start)
    left = "".join(rest)
    word = _WORDS.get(int(size)) if size < 100 else None
    return size in {Decimal(t) for t in re.findall(r"\d+", left)} or (
        word is not None and re.search(rf"\b{word}\b", left, re.IGNORECASE) is not None)


def _whole_figure(value: Decimal, text: str, *, prior: bool) -> Decimal | None:
    """The one printed figure `value` is the beginning of, or None."""
    size = abs(value)
    amounts = _amounts(text)
    fits = {a.value for a in amounts if size in a.heads}
    if len(fits) != 1 or _said_otherwise(size, text, amounts) or _follows_from(
            value, [a.value for a in amounts]):
        return None
    # The columns: this year first, then the previous one. A figure found in
    # the other column is not this value, whatever its digits.
    first = amounts[0]
    if len(amounts) > 2 and re.fullmatch(r"\d{1,2}", text[first.start:first.end]):
        amounts = amounts[1:]  # the note reference
    if prior and len(amounts) != 2:
        return None
    column = 1 if prior else 0
    if len(amounts) <= column:
        return None
    a, before = amounts[column], text[:amounts[column].start]
    if a.value not in fits or not a.certain or (a.value < 0) != (value < 0):
        return None
    if _NIL.search(before) or (a is amounts[-1] and not prior and re.search(r"\|\s*\|", before)):
        return None  # a nil or an empty cell may be this year's
    return a.value


def whole_value(value: object, snippet: object, *, data_type: str, label: str) -> object | None:
    """`value` (a scalar or a {current, prior} pair, each part on its own) with
    every figure that was cut off at a separator put back, or None when there
    is nothing to put back. `snippet` must be the model's OWN quotation; `label`
    is the Field's name and unit.

    A number is replaced only when it is what remains of one printed figure cut
    at a separator, no other printed figure could be cut to it, the text does
    not support the number in any other way, the figure stands in the number's
    own column, and both have the same sign."""
    if not isinstance(snippet, str) or _SMALL_BY_NATURE.search(label):
        return None

    def whole(part: object, *, prior: bool = False) -> int | float | None:
        n = _figure(part)
        if n is None or n == 0 or n != n.to_integral_value():
            return None
        figure = _whole_figure(n, snippet, prior=prior)
        if figure is None:
            return None
        if figure == figure.to_integral_value():
            return int(figure)
        return None if data_type == "integer" else float(figure)

    if not isinstance(value, Mapping):
        return whole(value)
    changed = {k: w for k in ("current", "prior")
               if (w := whole(value.get(k), prior=k == "prior")) is not None}
    return {**value, **changed} if changed else None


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
