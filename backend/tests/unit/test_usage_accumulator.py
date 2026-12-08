from fdi.shared.llm.call import Operation, Prompt
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.shared.llm.usage import UsageAccumulator

META = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN)


def test_accumulator_starts_empty() -> None:
    acc = UsageAccumulator()
    assert acc.llm_calls == []


def test_accumulator_records_calls_in_order() -> None:
    acc = UsageAccumulator()
    u1 = LlmCallUsage(model="gpt-4o", input_tokens=10, output_tokens=5, duration_ms=100)
    u2 = LlmCallUsage(model="gpt-4o", input_tokens=20, output_tokens=8, duration_ms=150)
    acc.record_llm("semantic_classify", u1, meta=META)
    acc.record_llm("semantic_classify", u2, meta=META)
    assert [c.usage for c in acc.llm_calls] == [u1, u2]
    assert all(c.source == "semantic_classify" for c in acc.llm_calls)
