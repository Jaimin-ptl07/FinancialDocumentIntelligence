"""The per-Invitee daily spend cap's pure parts (S10, fdi.pipeline.spend and
the run budget): prices, the day window, the token allowance, and the stop."""

from datetime import UTC, datetime

import pytest

from fdi.core.agent_runtime import Budget, StopReason, Usage, budget_stop
from fdi.pipeline.spend import SpendCap, SpendToday

CAP = SpendCap(cap_inr=100.0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0,
               usd_to_inr=95.0)
NOW = datetime(2026, 11, 29, 18, 30, tzinfo=UTC)


def test_inr_is_priced_from_tokens_like_the_costing_views() -> None:
    assert CAP.inr(1_000_000, 0) == pytest.approx(237.5)
    assert CAP.inr(0, 1_000_000) == pytest.approx(950.0)


def test_the_allowance_is_bought_at_the_dearer_price_so_no_mix_overspends() -> None:
    tokens = CAP.tokens_for(100.0)
    assert tokens == 105_263  # 100 INR / (10 USD * 95 per Mtok)
    for share_out in (0.0, 0.3, 1.0):
        out = int(tokens * share_out)
        assert CAP.inr(tokens - out, out) <= 100.0
    assert CAP.tokens_for(0) == 0


def test_the_window_is_the_utc_day_shared_with_the_rate_limits() -> None:
    start, reset = CAP.window(NOW)
    assert start == datetime(2026, 11, 29, tzinfo=UTC)
    assert reset == 5 * 3600 + 30 * 60


def test_spend_today_reports_remaining_and_exhaustion() -> None:
    today = SpendToday(cap_inr=100.0, spent_inr=120.0, input_tokens=1, output_tokens=1,
                       calls=1, window_start=NOW, reset_seconds=10)
    assert today.remaining_inr == 0.0 and today.exhausted
    assert not SpendToday(cap_inr=0.0, spent_inr=999.0, input_tokens=0, output_tokens=0,
                          calls=0, window_start=NOW, reset_seconds=1).exhausted
    assert not SpendCap(cap_inr=0, input_usd_per_mtok=1, output_usd_per_mtok=1,
                        usd_to_inr=1).enabled


def test_a_run_stops_when_its_daily_allowance_is_spent() -> None:
    budget = Budget(daily_allowance_tokens=1_000, max_tokens=300_000)
    assert budget_stop(budget, Usage(input_tokens=600, output_tokens=399), started_at=NOW,
                       now=NOW, next_step="step") is None
    assert budget_stop(budget, Usage(input_tokens=600, output_tokens=400), started_at=NOW,
                       now=NOW, next_step="tool") is StopReason.DAILY_SPEND_CAP


def test_the_allowance_and_retry_budget_snapshot_with_the_run() -> None:
    b = Budget(daily_allowance_tokens=5_000, max_model_retries=3)
    assert Budget.from_dict(b.as_dict()) == b
    assert Budget.from_dict({"max_steps": 4}).daily_allowance_tokens is None  # older runs
    with pytest.raises(ValueError):
        Budget(max_model_retries=-1)
    with pytest.raises(ValueError):
        Budget(daily_allowance_tokens=0)
