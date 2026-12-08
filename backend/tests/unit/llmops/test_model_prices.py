"""Known Azure OpenAI list prices (registry R1, spec section 10.2)."""

from fdi.modules.llmops.domain.model_prices import KNOWN_PRICES, PRICES_AS_OF, known_prices


def test_known_prices_strip_build_date() -> None:
    assert known_prices("gpt-4.1-2025-04-14") == known_prices("GPT-4.1")
    assert known_prices("GPT-4.1") is not None
    assert known_prices("unknown-model") is None


def test_table_is_dated_and_complete() -> None:
    assert PRICES_AS_OF == "2026-12-02"
    assert set(KNOWN_PRICES) == {"gpt-4.1", "gpt-4.1-mini", "gpt-4.1-nano", "gpt-4o", "gpt-4o-mini"}
    assert known_prices("gpt-4.1-mini") == (0.4, 1.6)
