"""What a Retry may cost (E2 spec §5.2, §7). Pure. It counts every paid step of what the
request will plan (`run_plan`): where the steps before a paid one are made again, that one may
read something else and be paid for in full, so it is counted in full."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from fdi.modules.documents.domain.health import PAID_STAGES
from fdi.modules.documents.domain.ocr_operation import ASSUMED_PAGES

if TYPE_CHECKING:
    from fdi.modules.documents.services.report_facts import StatusFacts, StepFacts

_READS: Final = {"semantic": "the sections", "fog_mapping": "the lines"}


@dataclass(frozen=True)
class StepCost:
    """What a model step has cost a Report, or would with the model in use now if that is
    more (`dearer`). `full_inr`: the most for one result. `calls` and `all_inr`: every call
    ever made for it."""

    full_inr: float
    calls: int
    all_inr: float
    dearer: bool = False


@dataclass(frozen=True)
class Usual:
    """What a model step costs over all Reports, as `StepCost`: the most for one result, and
    one call on average."""

    highest_inr: float
    call_inr: float
    dearer: bool = False


@dataclass(frozen=True)
class Money:
    """`pages`, `steps` and `items` are the Report's. `items`: how many calls a step makes
    when nothing is saved, where that is known. `changed`: the steps whose prompt, model,
    taxonomy or input is not that of their last result, so no saved answer helps them.
    `unknown`: why the cost of these cannot be told, whatever is on record."""

    pages: int | None = None
    page_price_inr: float = 1.0
    submissions: int = 2  # how often `ocr` may send the PDF before it stops
    steps: Mapping[str, StepCost] = field(default_factory=dict)
    usual: Mapping[str, Usual] = field(default_factory=dict)
    items: Mapping[str, int] = field(default_factory=dict)
    changed: frozenset[str] = frozenset()
    unknown: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RetryCost:
    """`inr`: None when some of it cannot be estimated. `basis`: how it was made, and what
    is known of it then. `paid`: the steps it counts."""

    inr: float | None
    basis: str | None
    paid: frozenset[str] = frozenset()


def retry_cost(
    facts: "StatusFacts", asked: Sequence[str], plan: Collection[str], money: Money
) -> RetryCost:
    """`asked`: the steps the Retry is for. `plan`: all that is made with them."""
    paid = [step for step in facts.steps if step.name in PAID_STAGES and step.name in plan]
    if not paid:
        return RetryCost(0.0, None)
    known, parts, unknown, estimated = 0.0, list[str](), list[str](), False
    for step in paid:
        if step.name == "ocr":
            inr, how = _ocr(money)
            estimated = estimated or money.pages is None
            known += inr
            parts.append(f"reading the PDF: {how}")
            continue
        what = f"reading {_READS.get(step.name, 'the Report')}"
        if step.name in money.unknown:
            unknown.append(f"{what} ({money.unknown[step.name]})")
            continue
        cost = _model_step(step, money, only_gaps=only_gaps(step, asked, plan))
        if cost is None:
            unknown.append(what)
            continue
        estimated = True
        known += cost[0]
        parts.append(f"{what}: {cost[1]}")
    names = frozenset(step.name for step in paid)
    if unknown:
        rest = f". The rest: about INR {known:,.2f} for {'; '.join(parts)}" if parts else ""
        return RetryCost(None, f"Not known yet: the cost of {', '.join(unknown)}{rest}", names)
    made_of = "; ".join(parts)
    return RetryCost(round(known, 2), f"{'About' if estimated else 'At most'}. "
                                      f"{made_of[:1].upper()}{made_of[1:]}", names)


def _ocr(money: Money) -> tuple[float, str]:
    pages = ASSUMED_PAGES if money.pages is None else money.pages
    taken = " (taken as, for they could not be counted)" if money.pages is None else ""
    times = (f", sent up to {money.submissions} times as Azure may charge without giving a "
             "result" if money.submissions > 1 else "")
    return pages * money.page_price_inr * money.submissions, f"{pages} pages{taken}{times}"


def only_gaps(step: "StepFacts", asked: Collection[str], plan: Collection[str]) -> bool:
    """Whether the step is to answer only what is missing in its result, as long as what it
    depends on has not changed."""
    return (bool(_missing(step)) and step.name in asked and not step.stopped
            and step.needs.isdisjoint(plan))


def needs_usual(step: "StepFacts", money: Money) -> bool:
    """Whether what the Report itself has paid for the step does not tell its cost."""
    own = money.steps.get(step.name)
    return own is None or not own.calls or (step.done is None and step.name not in money.items)


def _model_step(
    step: "StepFacts", money: Money, *, only_gaps: bool
) -> tuple[float, str] | None:
    own, usual = money.steps.get(step.name), money.usual.get(step.name)
    a_call = (own.all_inr / own.calls if own is not None and own.calls
              else usual.call_inr if usual is not None else None)
    source = own if own is not None and not needs_usual(step, money) else usual
    why = (", at the price of the model in use now"
           if source is not None and source.dearer else "")
    if only_gaps and step.name not in money.changed:
        missing = _missing(step)
        return None if a_call is None else (
            missing * a_call, f"{missing} missing answers at their average price{why}")
    if only_gaps:
        why += ", all of it again as the prompt, the model, the taxonomy or its input has changed"
    spent = own.full_inr if own is not None else 0.0
    items = money.items.get(step.name)
    if items is not None and a_call is not None:
        return max(items * a_call, spent), f"{items:,} calls at their average price{why}"
    if step.done is not None and own is not None and own.calls:
        return spent, f"what it cost before{why}"
    if usual is not None:
        return max(usual.highest_inr, spent), f"the most it has cost for a Report so far{why}"
    return None


def _missing(step: "StepFacts") -> int:
    return sum(len(items) for items in step.gaps.values() if isinstance(items, list))


