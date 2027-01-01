"""Never paying twice for a model's answer (`PaidCalls`; E2 spec §6.1).

A step makes each of its paid calls through this. The answer, its usage and its cost are
saved in one transaction as soon as it arrives, on the lease's thread, so a worker that is
lost repeats at most the call it was in.

The answer is saved only while the step is still this worker's, which its row says (§4.3).
If it is not, or Postgres stays away for longer than the lease, the answer is gone and its
charge is only logged: the next attempt asks again, and that is the one repeated call.

Answers hold text of the Report. They are not logged."""

import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Self

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.config import Settings
from fdi.infrastructure.db.errors import connection_failed
from fdi.infrastructure.llm.model_policy import before_each_send, effective_model
from fdi.modules.documents.pipeline.failures import FailureKind, StepFailure
from fdi.modules.documents.repositories.paid import PaidAnswerRepository, SavedAnswer
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import ClaimedStep, StepRepository
from fdi.modules.jobs import LeaseLost, LeaseThread
from fdi.shared.hashing import sha256_hex
from fdi.shared.llm.call import CallMeta
from fdi.shared.llm.paid import attempt_call
from fdi.shared.llm.pricing import LlmCallUsage, llm_cost_usd
from fdi.shared.serialization import canonical_json_bytes

log = structlog.get_logger(__name__)

SAVE_RETRY_SECONDS: Final = 1.0
INR_PLACES: Final = Decimal("0.0001")  # processing_run.cost_inr is numeric(12,4)


@dataclass(frozen=True)
class PaidCallSettings:
    """What the model client uses when no model config is pinned, and what a call costs.
    The price of a pinned config goes before these."""

    deployment: str = "gpt-4o"
    model: str = "gpt-4o"
    input_usd_per_mtok: float = 2.5
    output_usd_per_mtok: float = 10.0
    usd_to_inr: float = 95.0

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(settings.gpt_deployment, settings.gpt_model,
                   settings.llm_input_cost_per_mtok_usd, settings.llm_output_cost_per_mtok_usd,
                   settings.usd_to_inr_rate)

    def cost_inr(self, usage: LlmCallUsage) -> Decimal:
        usd = usage.cost_usd
        if usd is None:
            usd = llm_cost_usd(usage.input_tokens, usage.output_tokens,
                               self.input_usd_per_mtok, self.output_usd_per_mtok)
        return (usd * Decimal(str(self.usd_to_inr))).quantize(INR_PLACES)

    def request_hash(self, meta: CallMeta, request: Mapping[str, object]) -> str:
        """Everything that changes the answer, and nothing else: not the price, say."""
        deployment, model, temperature = effective_model(
            meta, deployment=self.deployment, model=self.model)
        return sha256_hex(canonical_json_bytes({
            "operation": meta.operation.value,
            "prompt": [meta.prompt_name, meta.prompt_version, meta.prompt_hash],
            "deployment": deployment, "model": model, "temperature": float(temperature),
            "request": request}))


DEFAULT_SETTINGS: Final = PaidCallSettings()


class PaidCalls:
    """The `PaidCaller` of one claimed step. Call `load` first, once.

    `call` blocks its thread, and may be used from several. Two that ask the same at the
    same moment both pay; then the answer saved first is used, and both charges are counted.

    Without `may_pay` there are only saved answers: a request that has none raises
    `StepFailure` instead of being sent."""

    def __init__(
        self, lease: LeaseThread, step: ClaimedStep, *, token: str,
        last_attempt_for: Collection[str] = (), may_pay: bool = True,
        settings: PaidCallSettings = DEFAULT_SETTINGS,
    ) -> None:
        self._last_attempt_for = last_attempt_for
        self._lease, self._step, self._token = lease, step, token
        self._may_pay, self._settings = may_pay, settings
        self._saved: dict[str, SavedAnswer] = {}
        # The service answered this attempt. A saved answer says nothing about it today.
        self.answered = False

    def is_last_attempt(self, kind: str) -> bool:
        return kind in self._last_attempt_for

    def load(self) -> None:
        """Read every answer the Report has for this step, in one query."""
        self._saved = self._in_time(lambda s: PaidAnswerRepository(s).saved(
            self._step.doc_id, self._step.stage))

    @property
    def has_answers(self) -> bool:
        return bool(self._saved)

    def call[T](
        self, *, source: str, request: Mapping[str, object], meta: CallMeta,
        fn: Callable[[], T], usage_of: Callable[[T], LlmCallUsage | None],
        dump: Callable[[T], object], load: Callable[[object], T],
    ) -> T:
        request_hash = self._settings.request_hash(meta, request)
        saved = self._saved.get(request_hash)
        if saved is not None:
            try:
                return load(saved.answer)
            except Exception as exc:  # noqa: BLE001 -- of an older format: asked again
                log.warning("paid_call.answer_unreadable", answer_id=saved.id,
                            stage=self._step.stage, error=type(exc).__name__)
        if not self._may_pay:
            raise StepFailure(
                FailureKind.MISSING_INPUT,
                f"{self._step.stage} can be made again at no cost only from saved answers, "
                f"and one is missing")
        self._lease.check()
        with before_each_send(self._lease.check):  # one call may be several requests
            result = attempt_call(fn, passing=(LeaseLost,))
        self.answered = True
        usage = usage_of(result)
        mine = SavedAnswer(str(uuid.uuid4()), dump(result))
        kept = self._save(request_hash, mine, usage, source=source, meta=meta, unreadable=saved)
        self._saved[request_hash] = kept
        return result if kept is mine else load(kept.answer)

    def _save(
        self, request_hash: str, mine: SavedAnswer, usage: LlmCallUsage | None, *,
        source: str, meta: CallMeta, unreadable: SavedAnswer | None,
    ) -> SavedAnswer:
        """Save the answer and its charge. Returns the answer that is saved now: another
        one if that was first. The charge is counted all the same: it was paid."""
        step = self._step
        event_id = str(uuid.uuid4())
        cost = self._settings.cost_inr(usage) if usage is not None else Decimal(0)

        async def write(s: AsyncSession) -> SavedAnswer:
            registry, steps = RegistryRepository(s), StepRepository(s)
            answers = PaidAnswerRepository(s)
            await registry.lock_document(step.doc_id)
            await steps.check_lease(step.id, self._token)
            if unreadable is not None:
                new = await answers.replace(
                    unreadable.id, answer_id=mine.id, answer=mine.answer)
            else:
                new = await answers.add(
                    mine.id, doc_id=step.doc_id, stage=step.stage,
                    request_hash=request_hash, answer=mine.answer)
            # If it is not new, an earlier try may have been committed without our knowing.
            if usage is not None and (new or not await registry.has_llm_call(event_id)):
                await registry.record_llm_call(
                    event_id, usage=usage, meta=meta, source=source, doc_id=step.doc_id,
                    stage_run_id=step.id, correlation_id=step.correlation_id or None)
                await steps.add_cost(step.run_id, cost)
            if new:
                return mine
            found = await answers.find(step.doc_id, step.stage, request_hash)
            return mine if found is None or found.id == mine.id else found

        try:
            return self._in_time(write)
        except Exception as exc:
            log.warning("paid_call.not_saved", step_id=step.id, doc_id=step.doc_id,
                        stage=step.stage, error=type(exc).__name__, cost_inr=str(cost),
                        input_tokens=usage.input_tokens if usage else None,
                        output_tokens=usage.output_tokens if usage else None)
            raise

    def _in_time[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        """Run `fn` on the lease's thread, again while Postgres is away, until the lease has
        run out without a renewal and once after that: the row decides whose the step is."""
        last_try = False
        while True:
            try:
                return self._lease.run(fn)
            except Exception as exc:
                if last_try or not connection_failed(exc):
                    raise
                log.warning("paid_call.save_retry", step_id=self._step.id,
                            error=type(exc).__name__)
                time.sleep(SAVE_RETRY_SECONDS)
                last_try = not self._still_ours()

    def _still_ours(self) -> bool:
        """Waits for the next renewal if the lease is not safe: this is work already done."""
        try:
            self._lease.wait_until_safe()
        except LeaseLost:
            return False
        return True
