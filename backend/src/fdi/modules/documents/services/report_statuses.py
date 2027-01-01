"""Reads what is known of many Reports at once, for `report_status` to say
(`services/status.py`; E2 spec §9)."""

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from typing import Final

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.keys import derived_input_hash
from fdi.modules.documents.models import StageStatus
from fdi.modules.documents.pipeline.failures import FailureKind, RetryRules
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.run import LLM_STAGES, PAID_STAGES
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.status import StatusRepository
from fdi.modules.documents.schemas import ProcessingOut, ProgressOut
from fdi.modules.documents.services.report_facts import (
    StatusFacts,
    StepFacts,
    status_facts,
    steps_to_retry,
)
from fdi.modules.documents.services.retry_cost import Money, StepCost, retry_cost
from fdi.modules.documents.services.status import report_status
from fdi.modules.usage import UsagePrices

log = structlog.get_logger(__name__)

# The prompts, models and taxonomy a model step would use now: what `key_material` reads.
StepKeys = Callable[[], Awaitable[Mapping[str, object]]]

# The result whose items a model step reads, one call each, and where they are in it.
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

    async def one(self, s: AsyncSession, doc_id: str) -> ProcessingOut | None:
        return (await self.of(s, [doc_id])).get(doc_id)

    async def of(self, s: AsyncSession, doc_ids: Collection[str]) -> dict[str, ProcessingOut]:
        """By Report, without those that do not exist. The number of queries does not depend
        on how many there are."""
        if not doc_ids:
            return {}
        statuses, rules = StatusRepository(s), self._settings.rules
        reports = await statuses.reports(doc_ids)
        outages = await statuses.outages() if rules.breakers.enabled else {}
        now = (await statuses.now()).astimezone(self._settings.time_zone)
        facts = {doc_id: status_facts(rows, self._resolver, outages=outages, rules=rules)
                 for doc_id, rows in reports.items()}
        progress = await self._progress(statuses, facts)
        facts = {doc_id: replace(f, progress=progress.get(doc_id)) for doc_id, f in facts.items()}
        facts = await self._with_costs(s, statuses, facts)
        return {doc_id: report_status(f, now) for doc_id, f in facts.items()}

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
                running = next((other.latest for other in f.steps if other.latest is not None
                                and other.latest.status == StageStatus.RUNNING), None)
                if step is None or run is None or running is None or running.stage != name:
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
        wanted = {doc_id: () if f.open_run else steps_to_retry(f) for doc_id, f in facts.items()}
        sent: Mapping[str, int] = {}
        typical: dict[str, float] = {}
        keys: Mapping[str, object] | None = None
        if any(_may_pay(f, wanted[doc_id]) for doc_id, f in facts.items()):
            sent = await statuses.pages_sent(facts)
            typical = {stage: usd * settings.usd_to_inr for stage, usd in
                       (await ledger.typical_step_costs(prices=settings.prices)).items()}
            keys = await self._keys()
        out: dict[str, StatusFacts] = {}
        for doc_id, f in facts.items():
            costs = spent.get(doc_id, [])
            before_runs = sum(c["cost_usd"] for c in costs if not c["in_run"])
            total = (f.report.runs_cost_inr + before_runs * settings.usd_to_inr
                     + old_pages.get(doc_id, 0) * settings.page_price_inr)
            steps = {
                stage: StepCost(
                    full_inr=max(c["cost_usd"] for c in own) * settings.usd_to_inr,
                    calls=sum(c["calls"] for c in own),
                    all_inr=sum(c["cost_usd"] for c in own) * settings.usd_to_inr)
                for stage in LLM_STAGES if (own := [c for c in costs if c["stage"] == stage])}
            money = Money(
                pages=sent.get(doc_id) or pages.get(doc_id),
                page_price_inr=settings.page_price_inr,
                submissions=settings.rules.attempts.get(FailureKind.UNCERTAIN_CHARGE, 1),
                steps=steps, typical=typical, changed=self._changed(f, keys))
            steps_wanted = wanted[doc_id]
            out[doc_id] = replace(
                f, cost_inr=total,
                retry_cost=retry_cost(f, steps_wanted, money) if steps_wanted else None)
        return out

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


def _may_pay(facts: StatusFacts, steps: Collection[str]) -> bool:
    return any(step.name in PAID_STAGES and (
        step.name in steps or not step.needs.isdisjoint(steps)) for step in facts.steps)
