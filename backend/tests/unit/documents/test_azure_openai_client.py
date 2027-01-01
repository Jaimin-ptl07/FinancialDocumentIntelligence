"""AzureOpenAIClient wraps the openai SDK. The SDK is monkeypatched -- no live
Azure OpenAI call."""

import pytest

from fdi.shared.llm.call import Operation, Prompt
from tests.conftest import TEST_SIGNING_SECRET

META = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN)


def test_azure_client_calls_sdk_and_parses_label(monkeypatch: pytest.MonkeyPatch) -> None:
    from fdi.modules.documents.infrastructure import azure_semantic as sem

    calls: dict[str, object] = {}

    class _Msg:
        content = " balance_sheet \n"

    class _Choice:
        message = _Msg()

    class _Usage:
        prompt_tokens = 12
        completion_tokens = 3

    class _Resp:
        choices = [_Choice()]
        usage = _Usage()

    class _Completions:
        def create(self, **kwargs: object) -> _Resp:
            calls["kwargs"] = kwargs
            return _Resp()

    class _Chat:
        completions = _Completions()

    class _Client:
        def __init__(self, **kwargs: object) -> None:
            calls["init"] = kwargs

        chat = _Chat()

    monkeypatch.setattr(sem, "AzureOpenAI", _Client)
    c = sem.AzureOpenAIClient(
        endpoint="e", key="k", deployment="dep1", model="gpt-4o", api_version="2024-10-21"
    )
    result = c.classify("Balance Sheet", "Assets 100", meta=META, system="Classify.")
    assert result.label == "BALANCE_SHEET"
    assert result.usage is not None
    assert result.usage.input_tokens == 12
    assert result.usage.output_tokens == 3
    kwargs = calls["kwargs"]
    assert kwargs["model"] == "dep1"
    messages = kwargs["messages"]
    assert "Balance Sheet" in messages[1]["content"]
    assert messages[0] == {"role": "system", "content": "Classify."}  # the caller's text


def test_a_reply_without_choices_is_still_paid_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its usage reaches the caller, who makes of it what it makes of any other non-label."""
    from types import SimpleNamespace

    import fdi.modules.documents.infrastructure.azure_semantic as sem

    reply = SimpleNamespace(
        choices=[], usage=SimpleNamespace(prompt_tokens=12, completion_tokens=0))
    sdk = SimpleNamespace(chat=SimpleNamespace(
        completions=SimpleNamespace(create=lambda **_: reply)))
    monkeypatch.setattr(sem, "AzureOpenAI", lambda **_: sdk)
    client = sem.AzureOpenAIClient(
        endpoint="e", key="k", deployment="d", model="gpt-4o", api_version="v")
    result = client.classify("Notes", "text", meta=META, system="Classify.")
    assert result.label == "" and result.usage is not None
    assert result.usage.input_tokens == 12


def test_from_settings_none_when_unconfigured() -> None:
    from fdi.core.config import Settings
    from fdi.modules.documents.infrastructure.azure_semantic import AzureOpenAIClient

    s = Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db",
        broker_url="amqp://guest:guest@h:5672/%2F", result_backend="redis://h:6379/0",
        s3_endpoint="h:9000", s3_access_key="ak", s3_secret_key="sk",
        auth_secret=TEST_SIGNING_SECRET,
    )
    assert AzureOpenAIClient.from_settings(s) is None
