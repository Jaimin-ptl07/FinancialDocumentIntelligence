"""The tools an Agent run's graph may call, each with its write class (S6).

A `Tool` is what the runtime needs to call one tool safely: the schema the
model sees, the write class that decides whether it needs an Approval
(design §13.2), argument validation for the audit, and the call itself.
A `ToolBox` is the closed set one graph is given -- a model naming any
other tool gets `execute_tool`'s structured "unknown tool" error, exactly as
`/ask` always has.

S6 ships one toolbox: the seven read-only retrieval tools of `/ask`. Write
tools (controlled and consequential) arrive with the specialists in S7/S8;
the Approval mechanism is proven now with a test-only tool.
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass

from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.agents.tools.retrieval import (
    TOOL_SCHEMAS,
    AgentContext,
    execute_tool,
    validated_arguments,
)

ToolCallable = Callable[[Mapping[str, object], AgentContext], Awaitable[dict[str, object]]]
ArgumentValidator = Callable[[Mapping[str, object]], dict[str, object] | None]


@dataclass(frozen=True)
class Tool:
    name: str
    schema: dict[str, object]
    write_class: WriteClass
    call: ToolCallable
    validate: ArgumentValidator


class ToolBox:
    def __init__(self, tools: Iterable[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"duplicate tool {tool.name!r}")
            self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    @property
    def schemas(self) -> list[dict[str, object]]:
        return [t.schema for t in self._tools.values()]

    def with_tools(self, *extra: Tool) -> "ToolBox":
        return ToolBox([*self._tools.values(), *extra])


def _schema_name(schema: Mapping[str, object]) -> str:
    function = schema.get("function")
    if not isinstance(function, Mapping) or not isinstance(function.get("name"), str):
        raise ValueError("tool schema without a function name")
    return str(function["name"])


def retrieval_toolbox() -> ToolBox:
    """`/ask`'s seven tools, in `TOOL_SCHEMAS` order (the order the model has
    always seen them in), all read-only."""
    tools = []
    for schema in TOOL_SCHEMAS:
        name = _schema_name(schema)

        async def call(
            arguments: Mapping[str, object], ctx: AgentContext, _name: str = name
        ) -> dict[str, object]:
            return await execute_tool(_name, arguments, ctx=ctx)

        def validate(
            arguments: Mapping[str, object], _name: str = name
        ) -> dict[str, object] | None:
            return validated_arguments(_name, arguments)

        tools.append(Tool(name=name, schema=schema, write_class=WriteClass.READ_ONLY,
                          call=call, validate=validate))
    return ToolBox(tools)
