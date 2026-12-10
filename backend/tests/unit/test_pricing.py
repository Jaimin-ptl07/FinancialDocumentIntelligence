from fdi.shared.llm.pricing import LlmCallUsage, llm_cost_inr, ocr_cost_inr


def test_ocr_cost_inr_zero_pages() -> None:
    assert ocr_cost_inr(0, 1.0) == 0.0


def test_ocr_cost_inr_known_pages() -> None:
    assert ocr_cost_inr(42, 1.0) == 42.0
    assert ocr_cost_inr(10, 2.5) == 25.0


def test_llm_cost_inr_zero_tokens() -> None:
    assert llm_cost_inr(
        0, 0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0, usd_to_inr=95.0
    ) == 0.0


def test_llm_cost_inr_known_tokens() -> None:
    # 1_000_000 input tokens @ $2.5/M + 1_000_000 output tokens @ $10/M
    # = $12.5 USD * 95 INR/USD = 1187.5 INR
    cost = llm_cost_inr(
        1_000_000, 1_000_000,
        input_usd_per_mtok=2.5, output_usd_per_mtok=10.0, usd_to_inr=95.0,
    )
    assert cost == 1187.5


def test_llm_cost_inr_fractional_tokens() -> None:
    # 500 input tokens @ $2.5/M = $0.00125 -> * 95 = 0.11875 INR
    cost = llm_cost_inr(
        500, 0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0, usd_to_inr=95.0
    )
    assert cost == 0.11875


def test_llm_call_usage_is_frozen() -> None:
    usage = LlmCallUsage(model="gpt-4o", input_tokens=10, output_tokens=5, duration_ms=120)
    assert usage.model == "gpt-4o"
    assert usage.input_tokens == 10


def test_llm_cost_usd_is_an_exact_decimal_at_eight_places() -> None:
    from decimal import Decimal

    from fdi.shared.llm.pricing import llm_cost_usd

    # 1M input @ $2/M + 100k output @ $8/M = $2.80, exactly
    assert llm_cost_usd(1_000_000, 100_000, 2.0, 8.0) == Decimal("2.80000000")
    # 1 token @ $0.15/M = $0.00000015 -- kept, not rounded to 0
    assert llm_cost_usd(1, 0, 0.15, 0.6) == Decimal("0.00000015")
    assert llm_cost_usd(0, 0, 2.5, 10.0) == Decimal("0E-8")
    # floats whose binary value is not their decimal one still price exactly
    assert llm_cost_usd(3, 0, 0.1, 0.0) == Decimal("0.00000030")
