"""Module-order boundaries R3.4 and R3.5 open, checked from the path map:
companies' filings sits below facts and retrieval, so it names neither
(their effects reach it as registered erase hooks); facts sits below
extraction, so the facts service names nothing of extraction's (the
reviewed-value reads live in facts' repository, an Option-1 read join)."""

import ast
import tomllib
from pathlib import Path

import pytest

import fdi.pipeline.filings as filings
import fdi.pipeline.financial_facts as financial_facts

PATHMAP = Path(__file__).resolve().parents[2] / "tools" / "restructure" / "pathmap.toml"


def _modules_of(*owners: str) -> set[str]:
    moves = tomllib.loads(PATHMAP.read_text(encoding="utf-8"))["moves"]
    return {old for old, new in moves.items()
            if any(new == f"fdi.modules.{o}" or new.startswith(f"fdi.modules.{o}.")
                   for o in owners)}


def _imports(path: str) -> set[str]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            # `from fdi.pipeline import x` names module fdi.pipeline.x
            imported.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


@pytest.mark.parametrize(("module", "owners", "guard"), [
    (filings, ("facts", "retrieval"),
     {"fdi.pipeline.financial_facts", "fdi.pipeline.vectorstore"}),
    (financial_facts, ("extraction",), {"fdi.platform.db.extraction_repository"}),
])
def test_the_module_imports_nothing_the_map_sends_above_it(
    module: object, owners: tuple[str, ...], guard: set[str]
) -> None:
    above = _modules_of(*owners)
    assert guard <= above  # guards a vacuous check
    imported = _imports(str(getattr(module, "__file__")))  # noqa: B009
    assert not imported & above, sorted(imported & above)


def test_the_facts_service_names_no_extraction_model() -> None:
    """Extraction's ORM classes are read only from facts' repository (Option 1)."""
    tree = ast.parse(Path(str(financial_facts.__file__)).read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
             for a in n.names}
    assert not names & {"FieldRead", "ValueReview", "ExtractionField", "ExtractionRun",
                        "ExtractionRunItem", "authoritative_read"}
