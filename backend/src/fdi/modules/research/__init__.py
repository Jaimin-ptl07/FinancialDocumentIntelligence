"""research: the agentic-research application built on the agent runtime (S7/S8,
ADR-0011..0013). The supervisor graph -- plan, delegate, verify, answer, record --
serves `/ask`, Conversations and Research sessions; the graph catalogue (`ask`,
`supervisor`, `research_report`), the specialists' tool registry and the extraction
specialist's tools; Research sessions with their Findings, Evidence snapshots and
saved results, Research reports and their exports, Conversation services, and their
routes (`/ask`, `/api/v1/research`, `/research-reports`, `/conversations`,
`/reports`). Its pure domain (Findings, the Research report body, report diffs) is in
`domain/`.

The public API of this module: what other modules use, and nothing more -- today
evaluation's `llm_eval` job, which runs the supervisor graph by name. Never ORM
models, never routers (the composition root imports `routers.*` directly). The pure
domain is public through `fdi.modules.research.domain`.

The names load on first use (PEP 562, the default template since R12.1), not when
the package is imported. Importing any `fdi.modules.research.domain` module runs
this `__init__` first; loading the supervisor eagerly would make every pure domain
import pull in langgraph, openai and every lower module's services. A lower module
reads research's models (Option 1): audit's repositories (the audit backfill names
Research sessions and reports); loading this package eagerly from there would cycle.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # The supervisor graph's name in the graph catalogue.
    from fdi.modules.research.supervisor.state import SUPERVISOR_GRAPH

_EXPORTS: dict[str, str] = {
    "SUPERVISOR_GRAPH": "fdi.modules.research.supervisor.state",
}


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    # the supervisor graph's name
    "SUPERVISOR_GRAPH",
]
