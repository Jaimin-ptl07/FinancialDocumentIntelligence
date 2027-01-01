"""The states of a PDF sent to OCR (E2 spec §6.2), and for how long its result is there."""

from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final

# Microsoft keeps a result for a day, from the submission or from the end of the reading:
# its pages disagree, so the earlier one counts.
RESULT_KEPT: Final = timedelta(hours=24)

# What a PDF whose pages cannot be counted, or are not counted yet, is taken to have (spec §7).
ASSUMED_PAGES: Final = 500


def estimated_inr(pages: int | None, page_price_inr: Decimal) -> Decimal:
    return (ASSUMED_PAGES if pages is None else pages) * page_price_inr


class OcrState(StrEnum):
    SUBMITTING = "submitting"
    ACCEPTED = "accepted"
    COLLECTED = "collected"
    UNCERTAIN = "uncertain"
    EXPIRED = "expired"


# Azure has the PDF, or may have it, and its result was not collected.
OPEN_STATES: Final = (OcrState.SUBMITTING, OcrState.ACCEPTED)
