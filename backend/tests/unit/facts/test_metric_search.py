"""search_metrics: the Metrics an agent most likely meant by a name it guessed."""

from __future__ import annotations

import pytest

from fdi.modules.facts.domain.calculation import CATALOGUE
from fdi.modules.facts.domain.metric_search import search_metrics


def _names(query: str) -> list[str]:
    return [m.name for m in search_metrics(query, limit=3)]


@pytest.mark.parametrize(
    ("query", "meant"),
    [
        ("NETMARGIN", "net_profit_margin"),  # seen in the 2026-12-07 L7 run
        ("net margin", "net_profit_margin"),
        ("ROE", "return_on_equity"),  # initials
        ("debt_equity", "debt_to_equity"),
        ("Debt to equity ratio", "debt_to_equity"),
        ("revenue growth rate", "revenue_growth"),
        ("EBITDA", "ebitda_margin"),
        ("tax rate", "effective_tax_rate"),
    ],
)
def test_a_guessed_name_suggests_the_metric_meant(query: str, meant: str) -> None:
    assert _names(query)[0] == meant


def test_an_exact_name_ranks_itself_first() -> None:
    for name in CATALOGUE:
        assert _names(name)[0] == name


def test_unrelated_words_suggest_nothing() -> None:
    assert _names("dividend payout xyz") == []


def test_limit_is_respected() -> None:
    assert len(search_metrics("margin", limit=2)) == 2
