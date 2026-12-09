"""The per-Invitee daily spend cap's pure parts (S10, fdi.modules.usage.service and
the run budget): prices, the day window, the token allowance, and the stop."""

from datetime import UTC, datetime

import pytest

from fdi.modules.agents.domain.runtime import Budget, StopReason, Usage, budget_stop
from fdi.modules.usage import SpendCap
from fdi.modules.usage.service import SpendToday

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


def test_the_dearest_rate_counts_settings_live_configs_and_skips_missing_prices() -> None:
    """Registry R3: the allowance's rate is the dearest of the settings
    prices and every live config's prices. A config missing a price is
    priced at settings by the resolver, which is already in the max."""
    from decimal import Decimal
    from types import SimpleNamespace

    from fdi.modules.usage.service import dearest_live_usd_per_mtok

    def row(i: str | None, o: str | None) -> SimpleNamespace:
        return SimpleNamespace(input_usd_per_mtok=None if i is None else Decimal(i),
                               output_usd_per_mtok=None if o is None else Decimal(o))

    assert dearest_live_usd_per_mtok({}, CAP) == 10.0
    assert dearest_live_usd_per_mtok({"a": row("0.1", "0.4")}, CAP) == 10.0  # never below settings
    assert dearest_live_usd_per_mtok({"a": row(None, "12.5"), "b": row("40", None)}, CAP) == 40.0
    assert dearest_live_usd_per_mtok({"a": row(None, None)}, CAP) == 10.0
    assert dearest_live_usd_per_mtok({"a": row("1", "15")}, CAP) == 15.0
