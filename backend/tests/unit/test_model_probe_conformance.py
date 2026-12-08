"""The real model client satisfies the registry's `ModelProbe` port (ruling R23.1).

The composition root assigns the agent client to `app.state.model_probe`, an untyped
slot, so nothing else checks the fit. This is a static check: mypy verifies the typed
assignment (`mypy --strict src tests/unit/test_model_probe_conformance.py`).
"""

from fdi.pipeline.llm_ports import ModelProbe
from fdi.platform.agent import AzureOpenAIAgentClient


def _as_probe(client: AzureOpenAIAgentClient) -> ModelProbe:
    probe: ModelProbe = client
    return probe


def test_the_azure_agent_client_is_a_model_probe() -> None:
    assert callable(AzureOpenAIAgentClient.complete)
    assert _as_probe.__name__ == "_as_probe"
