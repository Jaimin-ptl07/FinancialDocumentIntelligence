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
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final, Self

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.config import Settings
from fdi.infrastructure.db.errors import connection_failed
from fdi.infrastructure.llm.model_policy import before_each_send, effective_model
from fdi.modules.documents.pipeline.failures import FailureKind, StepFailure, classify
from fdi.modules.documents.repositories.batches import BatchRepository
from fdi.modules.documents.repositories.paid import PaidAnswerRepository, SavedAnswer
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import (
    INR_PLACES,
    ClaimedStep,
    StepRepository,
)
from fdi.modules.jobs import LeaseLost, LeaseThread
from fdi.shared.hashing import sha256_hex
from fdi.shared.llm.call import CallMeta
from fdi.shared.llm.paid import CallFailed, StepYield, attempt_call
from fdi.shared.llm.pricing import LlmCallUsage, llm_cost_usd
from fdi.shared.serialization import canonical_json_bytes

log = structlog.get_logger(__name__)

SAVE_RETRY_SECONDS: Final = 1.0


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


def save_in_time[T](
    lease: LeaseThread, step_id: str, fn: Callable[[AsyncSession], Awaitable[T]]
) -> T:
    """Run `fn` on the lease's thread, again while Postgres is away, until the lease has
    run out without a renewal and once after that: the row decides whose the step is."""
    last_try = False
    while True:
        try:
            return lease.run(fn)
        except Exception as exc:
            if last_try or not connection_failed(exc):
                raise
            log.warning("step.save_retry", step_id=step_id, error=type(exc).__name__)
            time.sleep(SAVE_RETRY_SECONDS)
            last_try = not _still_ours(lease)


def ask_batch(lease: LeaseThread, step: ClaimedStep) -> None:
    """Call it before everything that costs money in a Batch: each new question to a model,
    and each PDF sent to OCR. Only here is it asked whether the Batch may go on. If not, the
    step gives its place back (`StepYield`)."""
    reason = save_in_time(lease, step.id, lambda s: BatchRepository(s).why_stop(step.id))
    if reason is not None:
        raise StepYield(reason)


def _still_ours(lease: LeaseThread) -> bool:
    """Waits for the next renewal if the lease is not safe: this is work already done."""
    try:
        lease.wait_until_safe()
    except LeaseLost:
        return False
    return True


@dataclass(frozen=True)
class _Charge:
    """What one answered call cost. Its `id` tells whether it was recorded already."""

    usage: LlmCallUsage
    inr: Decimal
    source: str
    meta: CallMeta
    id: str = field(default_factory=lambda: str(uuid.uuid4()))


class PaidCalls:
    """The `PaidCaller` of one claimed step. Call `load` first, once.

    `call` blocks its thread, and may be used from several. Two that ask the same at the
    same moment both pay; then the answer saved first is used, and both charges are counted.

    Without `may_pay` there are only saved answers: a request that has none raises
    `StepFailure` instead of being sent. One that is `in_batch` raises `StepYield` instead
    once its Batch may not go on."""

    def __init__(
        self, lease: LeaseThread, step: ClaimedStep, *, token: str,
        last_attempt_for: Collection[str] = (), may_pay: bool = True,
        tells_outages: bool = False, in_batch: bool = False,
        settings: PaidCallSettings = DEFAULT_SETTINGS,
    ) -> None:
        self._last_attempt_for = last_attempt_for
        self._lease, self._step, self._token = lease, step, token
        self._may_pay, self._settings, self._in_batch = may_pay, settings, in_batch
        self._saved: dict[str, SavedAnswer] = {}
        self.tells_outages = tells_outages
        # The service answered this attempt, if only to refuse. A saved answer says nothing
        # about it today.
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
        result = self._send(fn)
        usage = usage_of(result)
        mine = SavedAnswer(str(uuid.uuid4()), dump(result))
        kept = self._save(request_hash, mine, usage, source=source, meta=meta, unreadable=saved)
        self._saved[request_hash] = kept
        return result if kept is mine else load(kept.answer)

    def sign_of_life[T](
        self, *, source: str, meta: CallMeta, fn: Callable[[], T],
        usage_of: Callable[[T], LlmCallUsage | None],
    ) -> None:
        # Not kept as an answer: a step would count as getting further by it for ever.
        usage = usage_of(self._send(fn))
        if usage is None:
            return
        charge = _Charge(usage, self._settings.cost_inr(usage), source, meta)

        async def write(s: AsyncSession) -> None:
            await self._lock(s)
            await self._add_charge(s, charge)

        self._record(write, charge)

    def _send[T](self, fn: Callable[[], T]) -> T:
        if self._in_batch:
            ask_batch(self._lease, self._step)
        self._lease.check()
        try:
            with before_each_send(self._lease.check):  # one call may be several requests
                result = attempt_call(fn, passing=(LeaseLost,))
        except CallFailed as failed:
            if classify(failed.error, self._step.stage).kind is FailureKind.REFUSED:
                self.answered = True
            raise
        self.answered = True
        return result

    def _save(
        self, request_hash: str, mine: SavedAnswer, usage: LlmCallUsage | None, *,
        source: str, meta: CallMeta, unreadable: SavedAnswer | None,
    ) -> SavedAnswer:
        """Save the answer and its charge. Returns the answer that is saved now: another
        one if that was first. The charge is counted all the same: it was paid."""
        step = self._step
        charge = (_Charge(usage, self._settings.cost_inr(usage), source, meta)
                  if usage is not None else None)

        async def write(s: AsyncSession) -> SavedAnswer:
            await self._lock(s)
            answers = PaidAnswerRepository(s)
            if unreadable is not None:
                new = await answers.replace(
                    unreadable.id, answer_id=mine.id, answer=mine.answer)
            else:
                new = await answers.add(
                    mine.id, doc_id=step.doc_id, stage=step.stage,
                    request_hash=request_hash, answer=mine.answer)
            if charge is not None:
                await self._add_charge(s, charge)
            if new:
                return mine
            # Also if an earlier try was committed and its reply was lost.
            found = await answers.find(step.doc_id, step.stage, request_hash)
            return mine if found is None or found.id == mine.id else found

        return self._record(write, charge)

    async def _lock(self, s: AsyncSession) -> None:
        """The Report's lock, and proof that the step is still this worker's. No service's
        row is touched here (`repositories/health.py` has the order of locks)."""
        await RegistryRepository(s).lock_document(self._step.doc_id)
        await StepRepository(s).check_lease(self._step.id, self._token)

    async def _add_charge(self, s: AsyncSession, charge: _Charge) -> None:
        """Count it once, also if an earlier try was committed without our knowing. Call it
        after `_lock`."""
        step, registry = self._step, RegistryRepository(s)
        if await registry.has_llm_call(charge.id):
            return
        await registry.record_llm_call(
            charge.id, usage=charge.usage, meta=charge.meta, source=charge.source,
            doc_id=step.doc_id, stage_run_id=step.id,
            correlation_id=step.correlation_id or None)
        await StepRepository(s).add_cost(step.run_id, charge.inr)

    def _record[T](
        self, write: Callable[[AsyncSession], Awaitable[T]], charge: _Charge | None
    ) -> T:
        try:
            return self._in_time(write)
        except Exception as exc:
            log.warning("paid_call.not_saved", step_id=self._step.id,
                        doc_id=self._step.doc_id, stage=self._step.stage,
                        error=type(exc).__name__, cost_inr=str(charge.inr if charge else 0),
                        input_tokens=charge.usage.input_tokens if charge else None,
                        output_tokens=charge.usage.output_tokens if charge else None)
            raise

    def _in_time[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        return save_in_time(self._lease, self._step.id, fn)
