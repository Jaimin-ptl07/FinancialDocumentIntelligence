"""What a Retry may cost (E2 spec §5.2, §7). Pure, and never much less than it does: where
the steps before a paid one are made again, that one may read something else and be paid
for in full, so it is counted in full."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from fdi.modules.documents.pipeline.run import LLM_STAGES
from fdi.modules.documents.repositories.ocr import ASSUMED_PAGES

if TYPE_CHECKING:
    from fdi.modules.documents.services.report_facts import StatusFacts, StepFacts

_CALLS: Final = {"semantic": "the sections", "fog_mapping": "the lines"}


@dataclass(frozen=True)
class StepCost:
    """What a model step has cost a Report. `full_inr`: the most that was paid for one
    result. `calls` and `all_inr`: every call ever made for it."""

    full_inr: float
    calls: int
    all_inr: float


@dataclass(frozen=True)
class Money:
    """`pages` and `steps` are the Report's. `typical`: what a model step costs a Report on
    average. `changed`: the steps whose prompt, model, taxonomy or input is not that of
    their last result, so no saved answer helps them."""

    pages: int | None = None
    page_price_inr: float = 1.0
    submissions: int = 2  # how often `ocr` may send the PDF before it stops
    steps: Mapping[str, StepCost] = field(default_factory=dict)
    typical: Mapping[str, float] = field(default_factory=dict)
    changed: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RetryCost:
    """`inr`: None when nothing of it can be estimated. `basis`: how it was made."""

    inr: float | None
    basis: str | None


def retry_cost(facts: "StatusFacts", steps: Sequence[str], money: Money) -> RetryCost:
    known, parts, unknown = 0.0, [], []
    for step in facts.steps:
        again = not step.needs.isdisjoint(steps)
        if step.name not in steps and not again:
            continue
        if step.name == "ocr":
            pages = ASSUMED_PAGES if money.pages is None else money.pages
            known += pages * money.page_price_inr * money.submissions
            parts.append(f"reading the PDF: {pages} pages, sent up to {money.submissions} times "
                         "as Azure may charge without giving a result")
        elif step.name in LLM_STAGES:
            inr, how = _model_step(step, money, in_full=again or step.stopped)
            what = f"reading {_CALLS.get(step.name, 'the Report')}"
            if inr is None:
                unknown.append(what)
            else:
                known += inr
                parts.append(f"{what}: {how}")
    if not parts and not unknown:
        return RetryCost(0.0, None)
    estimated = bool(parts)
    if unknown:
        parts.append(f"not included, as the cost is not known yet: {', '.join(unknown)}")
    basis = "At most. " + "; ".join(parts)
    return RetryCost(round(known, 2) if estimated else None, basis)


def _model_step(step: "StepFacts", money: Money, *, in_full: bool) -> tuple[float | None, str]:
    spent = money.steps.get(step.name)
    missing = _missing(step)
    changed = step.name in money.changed
    if missing and not in_full and not changed:
        if spent is None or not spent.calls:
            return None, ""
        return (missing * spent.all_inr / spent.calls,
                f"{missing} missing answers at their average price")
    why = ", all of it again as the prompt, the model or the taxonomy has changed" if (
        changed and not in_full) else ""
    if step.done is not None and spent is not None and spent.calls:
        return spent.full_inr, f"what it cost before{why}"
    typical = money.typical.get(step.name)
    return typical, f"what it costs for other Reports{why}"


def _missing(step: "StepFacts") -> int:
    return sum(len(items) for items in step.gaps.values() if isinstance(items, list))
