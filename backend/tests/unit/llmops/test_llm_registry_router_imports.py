"""The llmops router reaches usage only through the `UsageLedger` port
(ruling R21.1): llmops sits below usage in the module order, so the
registry's test call must not import usage's repository."""

import ast
import tomllib
from pathlib import Path

import fdi.modules.llmops.router as llmops_router

PATHMAP = Path(__file__).resolve().parents[3] / "tools" / "restructure" / "pathmap.toml"


def _usage_modules() -> set[str]:
    moves = tomllib.loads(PATHMAP.read_text(encoding="utf-8"))["moves"]
    return {old for old, new in moves.items() if new.startswith("fdi.modules.usage")}


def test_the_llmops_router_imports_nothing_from_usage() -> None:
    usage = _usage_modules()
    assert "fdi.modules.usage.repository" in usage  # guards a vacuous check
    tree = ast.parse(Path(str(llmops_router.__file__)).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert not imported & usage, sorted(imported & usage)
