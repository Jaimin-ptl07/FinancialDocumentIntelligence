"""Reads what is known of many Reports at once, for `report_status` to say
(`services/status.py`; E2 spec §9)."""

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from time import monotonic
from typing import Final

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.keys import derived_input_hash
from fdi.modules.documents.models import StageStatus
from fdi.modules.documents.pipeline.failures import FailureKind, RetryRules
from fdi.modules.documents.pipeline.planning import run_plan
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import LLM_STAGES, PAID_STAGES
from fdi.modules.documents.repositories.registry import RegistryRepository, StepCallCost
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.schemas import ProcessingOut, ProgressOut
from fdi.modules.documents.services.report_facts import (
    StatusFacts,
    StepFacts,
    status_facts,
    steps_to_retry,
)
from fdi.modules.documents.services.retry_cost import (
    Money,
    StepCost,
    Usual,
    needs_usual,
    retry_cost,
)
from fdi.modules.documents.services.status import report_status
from fdi.modules.usage import UsagePrices

log = structlog.get_logger(__name__)

# The prompts, models and taxonomy a model step would use now: what `key_material` reads.
StepKeys = Callable[[], Awaitable[Mapping[str, object]]]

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
    """`step_keys`: without it, or when it fails, every gap is taken to cost as much as the
    whole step."""

    def __init__(
        self, registry: StageRegistry, resolver: DagResolver, store: ArtifactStore,
        settings: StatusSettings, step_keys: StepKeys | None = None,
    ) -> None:
        self._registry, self._resolver, self._store = registry, resolver, store
        self._settings, self._step_keys = settings, step_keys
        self._usual_costs: Mapping[str, Usual] | None = None
        self._usual_read_at = 0.0

    async def one(self, s: AsyncSession, doc_id: str) -> ProcessingOut | None:
        return (await self.of(s, [doc_id])).get(doc_id)

    async def of(self, s: AsyncSession, doc_ids: Collection[str]) -> dict[str, ProcessingOut]:
        """By Report, without those that do not exist. The number of queries does not depend
        on how many there are."""
        if not doc_ids:
            return {}
        facts = await self.facts(s, doc_ids)
        now = await self._now(s)
        return {doc_id: report_status(f, now) for doc_id, f in facts.items()}

    async def facts(
        self, s: AsyncSession, doc_ids: Collection[str]
    ) -> dict[str, StatusFacts]:
        """What is known of each, with what a Retry of it would cost now."""
        statuses, rules = StatusRepository(s), self._settings.rules
        reports = await statuses.reports(doc_ids)
        outages = await statuses.outages() if rules.breakers.enabled else {}
        facts = {doc_id: status_facts(rows, self._resolver, outages=outages, rules=rules)
                 for doc_id, rows in reports.items()}
        progress = await self._progress(statuses, facts)
        facts = {doc_id: replace(f, progress=progress.get(doc_id)) for doc_id, f in facts.items()}
        return await self._with_costs(s, statuses, facts)

    async def said(self, s: AsyncSession, facts: StatusFacts) -> ProcessingOut:
        return report_status(facts, await self._now(s))

    async def _now(self, s: AsyncSession) -> datetime:
        return (await StatusRepository(s).now()).astimezone(self._settings.time_zone)

    async def _progress(
        self, statuses: StatusRepository, facts: Mapping[str, StatusFacts]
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
                total = await self._count(f.step(source), key)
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

    async def _count(self, source: StepFacts | None, key: str) -> int | None:
        if source is None or source.done is None or source.done.artifact_key is None:
            return None
        try:
            body = await self._store.get_artifact(
                source.done.artifact_key, source.done.output_hash)
        except Exception as exc:  # noqa: BLE001 -- the status is shown without it
            log.warning("status.no_progress", stage=source.name, error=repr(exc))
            return None
        items = body.get(key) if isinstance(body, Mapping) else None
        return len(items) if isinstance(items, list) and items else None

    async def _with_costs(
        self, s: AsyncSession, statuses: StatusRepository, facts: Mapping[str, StatusFacts]
    ) -> dict[str, StatusFacts]:
        ledger, settings = RegistryRepository(s), self._settings
        spent = await ledger.step_costs(facts, prices=settings.prices)
        pages, old_pages = await ledger.ocr_pages(facts)
        asked = {doc_id: steps for doc_id, f in facts.items()
                 if _may_be_retried(f) and (steps := steps_to_retry(f))}
        plans = await self._plans(ledger, asked)
        paying = {doc_id for doc_id, plan in plans.items() if not PAID_STAGES.isdisjoint(plan)}
        sent = await statuses.pages_sent(paying)
        keys = await self._keys() if paying else None
        out: dict[str, StatusFacts] = {}
        for doc_id, f in facts.items():
            costs = spent.get(doc_id, [])
            before_runs = sum(c["cost_usd"] for c in costs if not c["in_run"])
            out[doc_id] = replace(f, cost_inr=(
                f.report.runs_cost_inr + before_runs * settings.usd_to_inr
                + old_pages.get(doc_id, 0) * settings.page_price_inr))
            if doc_id not in asked:
                continue
            money = Money(page_price_inr=settings.page_price_inr)
            if doc_id in paying:
                money = Money(
                    pages=sent.get(doc_id) or pages.get(doc_id),
                    page_price_inr=settings.page_price_inr,
                    submissions=settings.rules.attempts.get(FailureKind.UNCERTAIN_CHARGE, 1),
                    steps=self._own_costs(costs), items=await self._items(f, plans[doc_id]),
                    changed=self._changed(f, keys))
                if any(needs_usual(step, money) for step in f.steps
                       if step.name in LLM_STAGES and step.name in plans[doc_id]):
                    money = replace(money, usual=await self._usual(ledger))
            out[doc_id] = replace(
                out[doc_id], retry_cost=retry_cost(f, asked[doc_id], plans[doc_id], money))
        return out

    async def _plans(
        self, ledger: RegistryRepository, asked: Mapping[str, Collection[str]]
    ) -> dict[str, frozenset[str]]:
        """What each Retry would have made, as `request_processing` plans it."""
        histories = await ledger.completed_histories(asked) if asked else {}
        return {doc_id: frozenset[str]().union(*(
                    run_plan(self._resolver, histories.get(doc_id, {}), step) for step in steps))
                for doc_id, steps in asked.items()}

    def _own_costs(self, costs: Collection[StepCallCost]) -> dict[str, StepCost]:
        rate = self._settings.usd_to_inr
        return {stage: StepCost(
                    full_inr=max(c["cost_usd"] for c in own) * rate,
                    calls=sum(c["calls"] for c in own),
                    all_inr=sum(c["cost_usd"] for c in own) * rate)
                for stage in LLM_STAGES if (own := [c for c in costs if c["stage"] == stage])}

    async def _items(self, f: StatusFacts, plan: Collection[str]) -> dict[str, int]:
        return {name: n for name, (source, key) in _ITEMS.items()
                if name in plan and (n := await self._count(f.step(source), key)) is not None}

    async def _usual(self, ledger: RegistryRepository) -> Mapping[str, Usual]:
        """Kept for a while: it reads the whole ledger, and the screen asks often."""
        if self._usual_costs is None or monotonic() - self._usual_read_at > USUAL_COSTS_KEPT:
            rate = self._settings.usd_to_inr
            read = await ledger.usual_step_costs(prices=self._settings.prices)
            self._usual_costs = {
                stage: Usual(cost["highest_usd"] * rate, cost["call_usd"] * rate)
                for stage, cost in read.items()}
            self._usual_read_at = monotonic()
        return self._usual_costs

    async def _keys(self) -> Mapping[str, object] | None:
        if self._step_keys is None:
            return None
        try:
            return await self._step_keys()
        except Exception as exc:  # noqa: BLE001 -- then the highest cost is shown
            log.warning("status.no_step_keys", error=repr(exc))
            return None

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


def _may_be_retried(facts: StatusFacts) -> bool:
    return facts.open_run is None or facts.open_run.retry_of is not None
