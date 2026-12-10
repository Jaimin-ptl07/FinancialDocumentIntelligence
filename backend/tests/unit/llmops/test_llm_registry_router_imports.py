"""The llmops router reaches usage only through the `UsageLedger` port
(ruling R21.1): llmops sits below usage in the module order, so the
registry's test call must not import usage's repository.

import-linter's module-order contract (rule 4) forbids the edge too; this test
names the one place it was tempting, so a regression reads as R21.1 rather than
as a generic layers violation."""

import ast
from pathlib import Path

import fdi.modules.llmops.router as llmops_router

SRC = Path(__file__).resolve().parents[3] / "src"


def _usage_modules() -> set[str]:
    """Every module of the usage package, and the bare package: a re-export
    from `fdi.modules.usage` counts too."""
    root = SRC / "fdi" / "modules" / "usage"
    return {".".join(p.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")
            for p in root.rglob("*.py")}


def test_the_llmops_router_imports_nothing_from_usage() -> None:
    usage = _usage_modules()
    # guards a vacuous check
    assert {"fdi.modules.usage", "fdi.modules.usage.repository"} <= usage
    tree = ast.parse(Path(str(llmops_router.__file__)).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            # `from fdi.modules import usage` names the package too
            imported.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert not imported & usage, sorted(imported & usage)
