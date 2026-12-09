import pytest

from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.agents.ports import AgentClient, FakeAgentClient
from fdi.shared.llm.call import Operation, Prompt

META = Prompt("test", 1, "a test prompt").meta(Operation.ASK_TURN)


def test_fake_agent_client_replays_scripted_responses_in_order() -> None:
    r1 = AgentResponse(tool_calls=[ToolCall(id="1", name="search", arguments={"query": "q"})])
    r2 = AgentResponse(content="final")
    fake = FakeAgentClient([r1, r2])
    assert isinstance(fake, AgentClient)  # runtime_checkable structural match
    assert fake.complete([], [], meta=META) is r1
    assert fake.complete([], [], meta=META) is r2
    assert len(fake.calls) == 2


def test_fake_agent_client_records_messages_and_tools_per_call() -> None:
    fake = FakeAgentClient([AgentResponse(content="ok")])
    messages = [{"role": "user", "content": "hi"}]
    tools = [{"type": "function", "function": {"name": "search"}}]
    fake.complete(messages, tools, meta=META)
    assert fake.calls == [(messages, tools)]


def test_fake_agent_client_raises_a_diagnosable_error_on_overcall() -> None:
    fake = FakeAgentClient([AgentResponse(content="ok")])
    fake.complete([], [], meta=META)
    with pytest.raises(AssertionError, match="exhausted"):
        fake.complete([], [], meta=META)


def test_the_fake_refuses_a_call_that_does_not_say_what_it_is() -> None:
    """#102: `meta` is required -- a call site that forgets it fails here,
    in the default suite, not as an unplaceable row in production."""
    fake = FakeAgentClient([AgentResponse(content="ok")])
    with pytest.raises(AssertionError, match="CallMeta"):
        fake.complete([], [])
    assert fake.calls == []
    fake.complete([], [], meta=META)
    assert fake.metas == [META]
