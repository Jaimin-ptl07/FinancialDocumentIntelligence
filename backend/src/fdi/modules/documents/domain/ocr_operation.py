"""The states of a PDF sent to OCR (E2 spec §6.2), and for how long its result is there."""

from datetime import timedelta
from enum import StrEnum
from typing import Final

# Microsoft keeps a result for a day, from the submission or from the end of the reading:
# its pages disagree, so the earlier one counts.
RESULT_KEPT: Final = timedelta(hours=24)


class OcrState(StrEnum):
    SUBMITTING = "submitting"
    ACCEPTED = "accepted"
    COLLECTED = "collected"
    UNCERTAIN = "uncertain"
    EXPIRED = "expired"
