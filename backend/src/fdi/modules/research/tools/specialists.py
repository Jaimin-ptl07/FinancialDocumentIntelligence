"""The agents' full tool registry (S8, design §3.2 / §13.2, ADR-0013): S7's
read-only research tools plus the four new specialists' tools, each with the
specialists allowed to call it -- so no agent can call a tool outside its
role (story 25), and writes are admitted only as their write class allows.

    research      search, tables, notes, Evidence, Financial facts (read)
    verification  Evidence, facts, Metric recomputation (read)
    extraction    schemas and Extraction runs (read; controlled writes)
    analytics     Metric catalogue, Metrics, facts, Evidence (read)
    comparison    comparisons, facts, Company resolution, cross-document
                  retrieval (read)
    reporting     its Research session (read); its Research report
                  (controlled write)
"""

from fdi.modules.agents import ToolRegistry, analytics_tools, research_registry
from fdi.modules.research.services.reports import reporting_tools
from fdi.modules.research.tools.extraction import extraction_tools


def agent_registry() -> ToolRegistry:
    reg = research_registry()
    reg.allow_writes = True
    for tool in (*extraction_tools(), *analytics_tools(), *reporting_tools()):
        reg.register(tool)
    return reg
