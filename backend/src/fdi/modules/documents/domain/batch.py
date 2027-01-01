"""A Batch: Reports an admin has processed together, apart from everyday uploads (E2 spec
§4.1). Pure."""

from enum import StrEnum
from typing import Final


class BatchStatus(StrEnum):
    DRAFT = "draft"
    RUNNING = "running"
    PAUSED = "paused"
    FINISHED = "finished"


class PauseReason(StrEnum):
    PERSON = "person"
    SPENDING_LIMIT = "spending_limit"


# A Batch in one of these holds the steps of its Reports back.
HELD: Final = frozenset({BatchStatus.DRAFT, BatchStatus.PAUSED})


def batch_share(total: int) -> int:
    """How many of the `total` steps at work may be a Batch's: one place stays free, so an
    everyday upload does not wait for the end of a long step."""
    return max(1, total - 1)
