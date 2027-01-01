"""Reads what is known of many Reports at once, for `report_status` to say
(`services/status.py`; E2 spec §9)."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from time import monotonic
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.health import PAID_STAGES
from fdi.modules.documents.domain.keys import derived_input_hash
from fdi.modules.documents.models import StageStatus
from fdi.modules.documents.pipeline.failures import FailureKind, RetryRules
from fdi.modules.documents.pipeline.planning import run_plan
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import LLM_STAGES
from fdi.modules.documents.repositories.registry import (
    CallCost,
    RegistryRepository,
    StepCallCost,
)
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.schemas import ProcessingOut, ProgressOut
from fdi.modules.documents.services.model_prices import live_prices, step_cost, usual_cost
from fdi.modules.documents.services.outside import Outside, StepKeys
from fdi.modules.documents.services.report_facts import (
    StatusFacts,
    StepFacts,
    status_facts,
    would_retry,
)
from fdi.modules.documents.services.retry_cost import (
    Money,
    StepCost,
    Usual,
    needs_usual,
    only_gaps,
    retry_cost,
)
from fdi.modules.documents.services.status import report_status
from fdi.modules.usage import UsagePrices

# For how many seconds `_usual` keeps what it read.
USUAL_COSTS_KEPT: Final = 600.0

# The result whose items a model step reads, one call each, and where they are in it.
# Not for `fog_mapping`: which lines it has to ask a model about it only finds out by looking
# for their Concepts itself, group after group, so their number is not known before.
_ITEMS: Final = {"semantic": ("ast", "sections")}


@dataclass(frozen=True)
class StatusSettings:
    prices: UsagePrices
    usd_to_inr: float
    page_price_inr: float
    rules: RetryRules
    time_zone: tzinfo


class ReportStatuses:
    """`step_keys`: while it fails, the cost of a model step is not known."""

    def __init__(
        self, registry: StageRegistry, resolver: DagResolver, store: ArtifactStore,
        settings: StatusSettings, step_keys: StepKeys | None = None,
    ) -> None:
        self._registry, self._resolver, self._store = registry, resolver, store
        self._settings, self._step_keys = settings, step_keys
        self._kept: Mapping[str, list[CallCost]] | None = None
        self._kept_at = 0.0

    def outside(self) -> Outside:
        """For `facts` under a lock: call it once before with this, `close` it, then lock."""
        return Outside(self._store, self._step_keys)

    async def one(self, s: AsyncSession, doc_id: str) -> ProcessingOut | None:
        return (await self.of(s, [doc_id])).get(doc_id)

    async def of(
        self, s: AsyncSession, doc_ids: Collection[str], *, for_batch: str | None = None,
        outside: Outside | None = None,
    ) -> dict[str, ProcessingOut]:
        """By Report, without those that do not exist. The number of queries does not depend
        on how many there are. `for_batch`: as the admin of that Batch sees them, whose Retry
        is the Batch's."""
        if not doc_ids:
            return {}
        facts = await self.facts(s, doc_ids, outside, for_batch=for_batch)
        now = await self._now(s)
        return {doc_id: report_status(f, now) for doc_id, f in facts.items()}

    async def facts(
        self, s: AsyncSession, doc_ids: Collection[str], outside: Outside | None = None, *,
        for_batch: str | None = None,
    ) -> dict[str, StatusFacts]:
        """What is known of each, with what a Retry of it would cost now."""
        outside = outside or self.outside()
        statuses, rules = StatusRepository(s), self._settings.rules
        reports = await statuses.reports(doc_ids)
        outages = await statuses.outages() if rules.breakers.enabled else {}
        facts = {doc_id: replace(
                     status_facts(rows, self._resolver, outages=outages, rules=rules),
                     for_batch=for_batch)
                 for doc_id, rows in reports.items()}
        progress = await self._progress(statuses, facts, outside)
        facts = {doc_id: replace(f, progress=progress.get(doc_id)) for doc_id, f in facts.items()}
        return await self._with_costs(s, statuses, facts, outside)

    async def said(self, s: AsyncSession, facts: StatusFacts) -> ProcessingOut:
        return report_status(facts, await self._now(s))

    async def _now(self, s: AsyncSession) -> datetime:
        return (await StatusRepository(s).now()).astimezone(self._settings.time_zone)

    async def _progress(
        self, statuses: StatusRepository, facts: Mapping[str, StatusFacts], outside: Outside
    ) -> dict[str, ProgressOut]:
        """Of the Reports whose step at work reads a known number of items."""
        out: dict[str, ProgressOut] = {}
        for name, (source, key) in _ITEMS.items():
            since: dict[str, datetime | None] = {}
            totals: dict[str, int] = {}
            for doc_id, f in facts.items():
                step, run = f.step(name), f.open_run
                if step is None or run is None:
                    continue
                running = step.latest
                if running is None or running.status != StageStatus.RUNNING or (
                        running.run_id != run.id):
                    continue
                total = await outside.count(f.step(source), key, for_cost=False)
                if total is None:
                    continue
                # Answers to other inputs do not count, and what was saved for these does.
                other_inputs = (step.done is not None
                                and step.done.input_hash != running.input_hash)
                totals[doc_id] = total
                since[doc_id] = run.requested_at if other_inputs else None
            answered = await statuses.answers(name, since)
            out |= {doc_id: ProgressOut(done=min(answered.get(doc_id, 0), total), total=total)
                    for doc_id, total in totals.items()}
        return out

    async def _with_costs(
        self, s: AsyncSession, statuses: StatusRepository, facts: Mapping[str, StatusFacts],
        outside: Outside,
    ) -> dict[str, StatusFacts]:
        ledger, settings = RegistryRepository(s), self._settings
        spent = await ledger.step_costs(facts, prices=settings.prices)
        pages, old_pages = await ledger.ocr_pages(facts)
        out: dict[str, StatusFacts] = {}
        for doc_id, f in facts.items():
            before_runs = sum(c["cost_usd"] for c in spent.get(doc_id, []) if not c["in_run"])
            out[doc_id] = replace(f, cost_inr=(
                f.report.runs_cost_inr + before_runs * settings.usd_to_inr
                + old_pages.get(doc_id, 0) * settings.page_price_inr))
        asked = {doc_id: steps for doc_id, f in facts.items() if (steps := would_retry(f))}
        plans = await self._plans(ledger, asked)
        money = await self._money(ledger, statuses, facts, asked, plans, spent, pages, outside)
        for doc_id, steps in asked.items():
            out[doc_id] = replace(out[doc_id], retry_cost=retry_cost(
                facts[doc_id], steps, plans[doc_id], money.get(doc_id, Money())))
        return out

    async def _money(
        self, ledger: RegistryRepository, statuses: StatusRepository,
        facts: Mapping[str, StatusFacts], asked: Mapping[str, Collection[str]],
        plans: Mapping[str, Collection[str]], spent: Mapping[str, Collection[StepCallCost]],
        pages: Mapping[str, int], outside: Outside,
    ) -> dict[str, Money]:
        """Of the Reports whose Retry has a paid step."""
        paying = {doc_id for doc_id, plan in plans.items() if not PAID_STAGES.isdisjoint(plan)}
        if not paying:
            return {}
        settings = self._settings
        sent = await statuses.pages_sent(paying)
        keys = await outside.keys()
        prices = live_prices(keys, settings.prices) if keys is not None else {}
        money: dict[str, Money] = {}
        needed: set[str] = set()
        for doc_id in paying:
            f, plan = facts[doc_id], plans[doc_id]
            changed = self._changed(f, keys)
            in_full = {step.name for step in f.steps if step.name in plan and (
                step.name in changed or not only_gaps(step, asked[doc_id], plan))}
            # Without prices the number of calls tells nothing, and takes a file per Report.
            items = await self._items(f, in_full, outside) if prices else {}
            money[doc_id] = own = Money(
                pages=sent.get(doc_id) or pages.get(doc_id),
                page_price_inr=settings.page_price_inr,
                submissions=settings.rules.attempts.get(FailureKind.UNCERTAIN_CHARGE, 1),
                steps=self._step_costs(spent.get(doc_id, []), prices),
                items=items, changed=changed, unknown=_not_known(prices, outside))
            needed |= {step.name for step in f.steps
                       if step.name in LLM_STAGES and step.name in plan
                       and step.name not in own.unknown and needs_usual(step, own)}
        if not needed:
            return money
        usual = self._usual_costs(await self._ledger(ledger, needed), prices)
        return {doc_id: replace(own, usual=usual) for doc_id, own in money.items()}

    async def _plans(
        self, ledger: RegistryRepository, asked: Mapping[str, Collection[str]]
    ) -> dict[str, frozenset[str]]:
        """What each Retry would have made, as `request_processing` plans it."""
        histories = await ledger.completed_histories(asked) if asked else {}
        return {doc_id: frozenset[str]().union(*(
                    run_plan(self._resolver, histories.get(doc_id, {}), step) for step in steps))
                for doc_id, steps in asked.items()}

    def _step_costs(
        self, costs: Collection[StepCallCost], prices: Mapping[str, UsagePrices | None]
    ) -> dict[str, StepCost]:
        rate = self._settings.usd_to_inr
        return {stage: cost for stage, price in prices.items() if price is not None and (
                    cost := step_cost([c for c in costs if c["stage"] == stage], price, rate))}

    def _usual_costs(
        self, ledger: Mapping[str, list[CallCost]], prices: Mapping[str, UsagePrices | None]
    ) -> dict[str, Usual]:
        rate = self._settings.usd_to_inr
        return {stage: cost for stage, price in prices.items() if price is not None and (
                    cost := usual_cost(ledger.get(stage, []), price, rate))}

    async def _ledger(
        self, registry: RegistryRepository, needed: Collection[str]
    ) -> Mapping[str, list[CallCost]]:
        """What every Report's steps have cost. Kept for a while, as the screen asks often,
        but not without a step that is `needed`: the first Report may be paid for any minute."""
        kept = self._kept
        if (kept is not None and monotonic() - self._kept_at <= USUAL_COSTS_KEPT
                and kept.keys() >= set(needed)):
            return kept
        read = await registry.usual_step_costs(prices=self._settings.prices)
        if read.keys() >= set(needed):
            self._kept, self._kept_at = read, monotonic()
        return read

    async def _items(
        self, f: StatusFacts, in_full: Collection[str], outside: Outside
    ) -> dict[str, int]:
        return {name: n for name, (source, key) in _ITEMS.items()
                if name in in_full and (n := await outside.count(f.step(source), key)) is not None}

    def _changed(
        self, facts: StatusFacts, keys: Mapping[str, object] | None
    ) -> frozenset[str]:
        """The model steps that would not find their saved answers: what they depend on is
        not what their last result was made from (`stage_input`)."""
        return frozenset(
            step.name for step in facts.steps
            if step.name in LLM_STAGES and step.gaps and not self._same(facts, step, keys))

    def _same(
        self, facts: StatusFacts, step: StepFacts, keys: Mapping[str, object] | None
    ) -> bool:
        stage = self._registry.get(step.name)
        inputs = [dep.done for name in stage.deps if (dep := facts.step(name)) is not None]
        if keys is None or step.done is None or step.done.stage_version != stage.version:
            return False
        try:
            material = stage.key_material(keys)
        except Exception:  # noqa: BLE001 -- as in `stage_input`: no key, so not comparable
            return False
        now = derived_input_hash([row.output_hash or "" for row in inputs if row is not None])
        if material:
            now = derived_input_hash([now, material])
        return now == step.done.input_hash


def _not_known(
    prices: Mapping[str, UsagePrices | None], outside: Outside
) -> dict[str, str]:
    """The model steps whose cost cannot be told, and why."""
    if outside.missed:
        return dict.fromkeys(LLM_STAGES, "the Report has just changed")
    if not prices:
        return dict.fromkeys(LLM_STAGES, "which model is in use could not be read")
    return {stage: "its model has no price on record"
            for stage, price in prices.items() if price is None}
