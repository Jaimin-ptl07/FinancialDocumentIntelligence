"""`/api/v1/usage`: an Invitee's own model spend today, against their daily
cap (S10 #39, story 4).

The same numbers the cap is enforced with (`fdi.modules.usage.service`): INR priced
at the configured token rates from the LLM usage ledger, for the current UTC
day. Only ever the caller's own spend."""

from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.identity import CurrentUserDep
from fdi.modules.usage.dependencies import SpendCapDep
from fdi.modules.usage.service import SpendCap, spend_today

router = APIRouter(prefix="/usage", tags=["usage"])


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


@router.get("/today", response_model=SpendTodayOut)
async def my_spend_today(session: SessionDep, user_id: CurrentUserDep,
                         spend_cap: SpendCapDep) -> SpendTodayOut:
    """What my Agent runs and Extraction runs have spent today, my cap, and
    what is left of it. `capped` false: no cap is configured."""
    cap = spend_cap
    if cap is None:
        cap = SpendCap(cap_inr=0, input_usd_per_mtok=0, output_usd_per_mtok=0, usd_to_inr=0)
    today = await spend_today(session, user_id, cap)
    capped = cap.enabled
    return SpendTodayOut(
        capped=capped, cap_inr=round(cap.cap_inr, 2) if capped else None,
        spent_inr=round(today.spent_inr, 2),
        remaining_inr=round(today.remaining_inr, 2) if capped else None,
        input_tokens=today.input_tokens, output_tokens=today.output_tokens, calls=today.calls,
        window_start=today.window_start, reset_seconds=today.reset_seconds)
