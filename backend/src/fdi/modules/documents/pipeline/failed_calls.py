"""What a step made of many model calls makes of one that failed (E2 spec §6.1)."""

from typing import Final

from fdi.modules.documents.pipeline.failures import FailureKind, classify
from fdi.shared.llm.paid import CallTally, PaidCaller

# Failures that may be over by the next attempt.
_TEMPORARY: Final = frozenset({
    FailureKind.RATE_LIMITED, FailureKind.UNAVAILABLE, FailureKind.RESOURCE})


def count_failed_call[Item](
    tally: CallTally[Item], item: Item, exc: Exception, *, stage: str, paid: PaidCaller
) -> None:
    """Count the call about `item` that ended with `exc`. Raises `CallsFailed` if that shows
    an outage."""
    kind = classify(exc, stage).kind
    tally.failed(item, temporary=kind in _TEMPORARY, refused=kind is FailureKind.REFUSED,
                 of_service=kind is not FailureKind.RESOURCE,
                 last=paid.is_last_attempt(kind), error=exc)
