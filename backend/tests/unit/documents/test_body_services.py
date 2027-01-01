"""The versions of prompts and models that a paid step begins with."""

from types import SimpleNamespace

import pytest

from fdi.modules.documents import FailureKind, StepFailure
from fdi.modules.documents.pipeline.run import LLM_STAGES, BodyUsage, body_services


class Registry:
    def __init__(self, source: str) -> None:
        self.pinned, self.asked = SimpleNamespace(source=source), 0

    async def pin(self) -> object:
        self.asked += 1
        return self.pinned


@pytest.mark.parametrize("stage", sorted(LLM_STAGES))
async def test_a_paid_step_waits_while_the_registry_cannot_be_read(stage: str) -> None:
    """With the prompts in the code its saved answers would not be found, and it would be
    paid for again."""
    with pytest.raises(StepFailure, match="prompt registry") as failed:
        await body_services(stage, {"llm_registry": Registry("code_fallback")}, BodyUsage())
    assert failed.value.kind is FailureKind.UNAVAILABLE


@pytest.mark.parametrize("source", ["registry", "stale_cache"])
async def test_it_begins_with_what_was_read_now_or_last(source: str) -> None:
    """An empty registry was read too: the prompts in the code are what it stands for."""
    registry = Registry(source)
    services = await body_services("semantic", {"llm_registry": registry}, BodyUsage())
    assert services["llm_pinned"] is registry.pinned


async def test_a_step_that_calls_no_model_does_not_ask() -> None:
    registry = Registry("code_fallback")
    assert "llm_pinned" not in await body_services("ocr", {"llm_registry": registry}, BodyUsage())
    assert registry.asked == 0
