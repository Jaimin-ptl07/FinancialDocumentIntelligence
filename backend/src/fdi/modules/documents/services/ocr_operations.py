"""Never paying twice for the OCR of a Report without saying so (`OcrOperations`; E2 spec
§6.2).

Reading a PDF is one large charge, so what was sent is on record before it is sent, and
the token that collects the result as soon as Azure has accepted it:

- A worker lost after that costs nothing: the next attempt collects the same result. So
  does any failure while waiting for it.
- A worker lost before that, or a reply that never came, leaves an uncertain charge. So
  does a result that is gone. Each is counted, and the PDF is sent once more. After a
  second one it is not sent again until a person asks for `ocr` with Retry.

Every charge is counted once, under the id of its operation: with the end of the step that
has the result, or when it turns out that none will come.

Two attempts never both send: each needs the step's lease, of which a Report has one, and
writes its row under the Report's lock, where a unique index allows one open row."""

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Final, Self

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.config import Settings
from fdi.infrastructure.llm.model_policy import retry_after_seconds
from fdi.infrastructure.ocr.errors import OcrResultLost, OcrUncertain, OcrUnreadable
from fdi.infrastructure.ocr.page_count import count_pages
from fdi.modules.documents.domain.ocr_operation import OcrState, estimated_inr
from fdi.modules.documents.pipeline.failures import (
    DEFAULT_RULES,
    FailureKind,
    RetryRules,
    Service,
    StepFailure,
    classify,
)
from fdi.modules.documents.ports.ocr import OcrClient
from fdi.modules.documents.repositories.ocr import OcrOperationRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import ClaimedStep, StepRepository
from fdi.modules.documents.services.paid_calls import save_in_time
from fdi.modules.documents.services.spending import PdfCost, why_stop
from fdi.modules.jobs import LeaseThread
from fdi.shared.llm.paid import StepYield

__all__ = ["OcrOperations", "OcrSettings", "count_pages"]

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class OcrSettings:
    page_price_inr: Decimal = Decimal(1)
    collect_timeout: timedelta = timedelta(seconds=600)

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        return cls(Decimal(str(settings.ocr_cost_per_page_inr)),
                   timedelta(seconds=settings.azure_di_polling_timeout_s))


DEFAULT_OCR_SETTINGS: Final = OcrSettings()


@dataclass(frozen=True)
class _Found:
    """An operation to collect, or how many were lost.

    The token stays in here: Sentry is sent the local variables of every frame of an
    error, and this one does not show it."""

    operation_id: str = ""
    token: str | None = field(default=None, repr=False)
    lost: int = 0


class OcrOperations:
    """What the `ocr` step of one worker uses in place of the OCR client. `analyze` blocks
    its thread."""

    def __init__(
        self, client: OcrClient, lease: LeaseThread, step: ClaimedStep, *, token: str,
        azure_model: str = "", rules: RetryRules = DEFAULT_RULES, in_batch: bool = False,
        settings: OcrSettings = DEFAULT_OCR_SETTINGS,
    ) -> None:
        self._client, self._lease, self._step = client, lease, step
        self._lease_token, self._azure_model, self._settings = token, azure_model, settings
        self._in_batch = in_batch
        # Azure gave this attempt a result, refused, or said that it still reads. That it
        # accepts PDFs is not enough: the breaker is there for the results too, and asking
        # for one again costs nothing.
        self.answered = False
        self._submissions = rules.attempts.get(FailureKind.UNCERTAIN_CHARGE, 1)

    def analyze(self, pdf: bytes) -> Mapping[str, object]:
        try:
            return self._analyze(pdf)
        except Exception as exc:
            if classify(exc, self._step.stage).kind is FailureKind.REFUSED:
                self.answered = True
            raise

    def _analyze(self, pdf: bytes) -> Mapping[str, object]:
        found = self._write(self._find)
        if found.token is not None:
            log.info("ocr.collecting_again", step_id=self._step.id, doc_id=self._step.doc_id,
                     operation_id=found.operation_id)
            return self._collect(found)
        if found.lost >= self._submissions:
            raise StepFailure(
                FailureKind.UNCERTAIN_CHARGE,
                f"the PDF was sent to Azure {found.lost} times without a result, and may have "
                f"been charged for each time")
        return self._collect(self._submit(pdf))

    async def collected(self, s: AsyncSession) -> None:
        """Count what the step's result cost, in the transaction that records the result.
        Also when this attempt found it stored: the worker that made it was then lost
        before it could do this. Nothing for a result older than these records."""
        operations = OcrOperationRepository(s)
        operation = await operations.open(self._step.doc_id)
        if operation is not None:
            await operations.end(
                operation, OcrState.COLLECTED if operation.state == OcrState.ACCEPTED
                else OcrState.UNCERTAIN)

    async def _find(self, s: AsyncSession) -> _Found:
        operations = OcrOperationRepository(s)
        operation = await operations.open(self._step.doc_id)
        if operation is not None:
            if operation.state == OcrState.SUBMITTING:
                ended = OcrState.UNCERTAIN
            elif operation.token is None or await operations.too_old(operation):
                ended = OcrState.EXPIRED
            else:
                return _Found(operation.id, operation.token)
            await operations.end(operation, ended)
            log.warning("ocr.charge_uncertain", step_id=self._step.id, doc_id=self._step.doc_id,
                        operation_id=operation.id, state=ended.value)
        return _Found(lost=await operations.lost_count(self._step.doc_id))

    def _submit(self, pdf: bytes) -> _Found:
        operation_id, pages = str(uuid.uuid4()), count_pages(pdf)
        cost = PdfCost(pages, estimated_inr(pages, self._settings.page_price_inr))
        self._lease.check()
        refused = self._write(lambda s: self._begin(s, operation_id, cost))
        if refused is not None:
            raise StepYield(refused, needs_inr=cost.inr)
        self._lease.check()
        try:
            sent = _Found(operation_id, self._client.submit(pdf))
        except OcrUncertain as exc:
            self._end_as(OcrState.UNCERTAIN)
            raise StepFailure(
                FailureKind.UNCERTAIN_CHARGE, str(exc),
                service=Service.AZURE_OCR if exc.azure_away else None,
                retry_after=retry_after_seconds(exc.__cause__) if exc.__cause__ else None,
            ) from exc
        except Exception:
            self._write(lambda s: OcrOperationRepository(s).discard(operation_id))
            raise
        try:
            self._write(lambda s: OcrOperationRepository(s).accepted(
                operation_id, sent.token or ""))
        except Exception as exc:
            # It stays `submitting`, so the next attempt counts it as uncertain.
            log.warning("ocr.token_not_saved", step_id=self._step.id, doc_id=self._step.doc_id,
                        operation_id=operation_id, error=type(exc).__name__)
            # Without the frames below this one, which hold the token.
            raise exc.with_traceback(None) from None
        return sent

    async def _begin(self, s: AsyncSession, operation_id: str, cost: PdfCost) -> str | None:
        """Put on record that the PDF is being sent. In a Batch that sets aside what it will
        cost, unless the Batch may not go on. Then nothing is on record, and the reason is
        returned. Asked before every PDF, also one that is sent again: the step may have been
        let through during a pause to collect a result, which is gone by now."""
        operations = OcrOperationRepository(s)
        await operations.begin(
            operation_id, doc_id=self._step.doc_id, stage_run_id=self._step.id, pages=cost.pages,
            page_price_inr=self._settings.page_price_inr, azure_model=self._azure_model)
        reason = (await why_stop(s, self._step.id, pdf=cost)
                  if self._in_batch else None)
        if reason is not None:
            await operations.discard(operation_id)
        return reason

    def _collect(self, found: _Found) -> Mapping[str, object]:
        try:
            raw = self._client.collect(
                found.token or "", timeout_s=self._settings.collect_timeout.total_seconds())
        except Exception as exc:
            # Without the frames below this one, which hold the token.
            raise self._not_collected(found, exc.with_traceback(None)) from None
        self.answered = True
        pages = raw.get("pages")
        count = len(pages) if isinstance(pages, list) else 0
        # Now: should storing the result be the last thing this worker does, nobody else
        # would know the number.
        self._write(lambda s: OcrOperationRepository(s).read(
            found.operation_id, count))
        return raw

    def _not_collected(self, found: _Found, exc: Exception) -> Exception:
        """Record what the failure means for the operation. Returns what to raise."""
        if isinstance(exc, OcrResultLost):
            self._end_as(OcrState.EXPIRED)
            return StepFailure(FailureKind.UNCERTAIN_CHARGE, str(exc))
        if isinstance(exc, OcrUnreadable):
            self._write(lambda s: OcrOperationRepository(s).discard(found.operation_id))
            return StepFailure(FailureKind.REFUSED, str(exc), service=Service.AZURE_OCR)
        if isinstance(exc, TimeoutError):
            self.answered = True  # and no service is named: this is no outage
            return StepFailure(FailureKind.UNAVAILABLE, "Azure is still reading the PDF")
        return exc

    def _end_as(self, state: OcrState) -> None:
        async def end(s: AsyncSession) -> None:
            operations = OcrOperationRepository(s)
            operation = await operations.open(self._step.doc_id)
            if operation is not None:  # an earlier try was not committed
                await operations.end(operation, state)

        self._write(end)

    def _write[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
        """`fn` in a short transaction of its own, while the step is this worker's."""
        async def write(s: AsyncSession) -> T:
            await RegistryRepository(s).lock_document(self._step.doc_id)
            await StepRepository(s).check_lease(self._step.id, self._lease_token)
            return await fn(s)

        return save_in_time(self._lease, self._step.id, write)
