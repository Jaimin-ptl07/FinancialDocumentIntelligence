"""Module-order boundaries R3.4 and R3.5 open, checked from the path map:
companies' filings sits below facts and retrieval, so it names neither
(their effects reach it as registered erase hooks); facts sits below
extraction, so the facts service names nothing of extraction's (the
reviewed-value reads live in facts' repository, an Option-1 read join)."""

import ast
import tomllib
from pathlib import Path

import pytest

import fdi.modules.companies.erase as erase
import fdi.modules.companies.services.filings as filings
import fdi.modules.facts.service as financial_facts

PATHMAP = Path(__file__).resolve().parents[2] / "tools" / "restructure" / "pathmap.toml"


def _modules_of(*owners: str) -> set[str]:
    """Every map key bound for `owners`. Callers add the new names and the bare
    public packages, so a moved owner or a re-export is caught too."""
    moves = tomllib.loads(PATHMAP.read_text(encoding="utf-8"))["moves"]
    return {old for old, new in moves.items()
            if any(new == f"fdi.modules.{o}" or new.startswith(f"fdi.modules.{o}.")
                   for o in owners)}


def _moved_names(old: set[str], owners: tuple[str, ...]) -> set[str]:
    moves = tomllib.loads(PATHMAP.read_text(encoding="utf-8"))["moves"]
    return {moves[o] for o in old} | {f"fdi.modules.{o}" for o in owners}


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
     {"fdi.pipeline.financial_facts", "fdi.modules.retrieval.ports.vector"}),
    (erase, ("facts", "retrieval"),
     {"fdi.pipeline.financial_facts", "fdi.modules.retrieval.ports.vector"}),
    (financial_facts, ("extraction",), {"fdi.platform.db.extraction_repository"}),
])
def test_the_module_imports_nothing_the_map_sends_above_it(
    module: object, owners: tuple[str, ...], guard: set[str]
) -> None:
    above = _modules_of(*owners)
    assert guard <= above  # guards a vacuous check
    # An owner that has moved is imported under its new name, and its public
    # package too: a re-export from `fdi.modules.<owner>` counts.
    above |= _moved_names(above, owners)
    imported = _imports(str(getattr(module, "__file__")))  # noqa: B009
    assert not imported & above, sorted(imported & above)


def test_the_facts_service_names_no_extraction_model() -> None:
    """Extraction's ORM classes are read only from facts' repository (Option 1)."""
    tree = ast.parse(Path(str(financial_facts.__file__)).read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
             for a in n.names}
    assert not names & {"FieldRead", "ValueReview", "ExtractionField", "ExtractionRun",
                        "ExtractionRunItem", "authoritative_read"}


def test_the_erase_hook_types_are_a_leaf() -> None:
    """facts and retrieval register erase hooks through these types; the module
    names nothing else of companies, so registering loads no registry machinery."""
    imported = _imports(str(erase.__file__))
    assert not {m for m in imported if m.startswith("fdi.modules.")}, sorted(imported)
