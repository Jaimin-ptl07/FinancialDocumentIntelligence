"""The failed model calls of a step that makes many of them, and what they mean for it
(E2 spec §6.1)."""

from collections.abc import Callable
from typing import Final

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.documents.pipeline.failures import FailureKind, classify
from fdi.shared.llm.call import CallMeta
from fdi.shared.llm.paid import CallFailed, CallsFailed, CallTally, PaidCaller
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.shared.llm.usage import UsageAccumulator

# Failures that may be over by the next attempt.
_TEMPORARY: Final = frozenset({
    FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE, FailureKind.RESOURCE})
# Those that come from the service. The others are faults of the code or of the worker.
_OF_SERVICE: Final = frozenset({
    FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE, FailureKind.REFUSED})


class FailedCalls[Item]:
    """The items whose call failed in one attempt of `stage`. Tell it of every answer of the
    service too (`answered`), and call `settle` before the step ends, well or not.

    `source` and `meta` are those of the step's calls. `check` asks the service a short
    question, for its usage, only to see that it is there."""

    def __init__(
        self, stage: str, *, source: str, meta: CallMeta, paid: PaidCaller,
        usage: UsageAccumulator, check: Callable[[], LlmCallUsage | None],
    ) -> None:
        self._stage, self._source, self._meta = stage, source, meta
        self._paid, self._usage, self._check = paid, usage, check
        self._tally = CallTally[Item]()
        self._of_service = False

    def answered(self) -> None:
        self._tally.succeeded()

    def add(self, item: Item, exc: Exception) -> None:
        """Raises `CallsFailed` after three temporary failures in a row, unless the service
        then answers the check. The count starts anew after that."""
        self._record(exc)
        kind = classify(exc, self._stage).kind
        self._of_service = self._of_service or kind in _OF_SERVICE
        try:
            self._tally.failed(
                item, temporary=kind in _TEMPORARY, refused=kind is FailureKind.REFUSED,
                of_service=kind in _OF_SERVICE, last=self._paid.is_last_attempt(kind),
                error=exc)
        except CallsFailed:
            # Saved answers may lie between them: then each may be at fault itself.
            asked = self._tally.in_doubt and self._paid.tells_outages
            self.settle()
            if not asked:
                raise

    def settle(self) -> None:
        """An item may be at fault, or the service may have gone away: the others may all
        have been answered before this attempt. Raises `CallsFailed` if it is the service."""
        if not (self._tally.in_doubt and self._paid.tells_outages):
            return
        try:
            self._paid.sign_of_life(source=self._source, meta=self._meta, fn=self._check,
                                    usage_of=lambda usage: usage)
        except CallFailed as failure:
            self._record(failure.error)
            if classify(failure.error, self._stage).kind is not FailureKind.REFUSED:
                raise CallsFailed(
                    "no call was answered after one failed") from self._tally.cause
        self._tally.succeeded()

    @property
    def count(self) -> int:
        return self._tally.count

    @property
    def cause(self) -> BaseException | None:
        return self._tally.cause

    @property
    def all_our_own(self) -> bool:
        """None of them came from the service."""
        return self.count > 0 and not self._of_service

    def gaps(self) -> list[Item]:
        """The items the result is missing. Raises `CallsFailed` if another attempt is to
        ask for some of them."""
        return self._tally.gaps()

    def _record(self, exc: Exception) -> None:
        if isinstance(exc, ModelCallFailed):
            self._usage.record_failed(
                self._source, exc.usage(), meta=self._meta, error_kind=exc.reason)
