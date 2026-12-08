"""usage's response bodies."""

from datetime import datetime

from pydantic import BaseModel


class SpendTodayOut(BaseModel):
    capped: bool
    cap_inr: float | None
    spent_inr: float
    remaining_inr: float | None
    input_tokens: int
    output_tokens: int
    calls: int
    window_start: datetime
    reset_seconds: int
