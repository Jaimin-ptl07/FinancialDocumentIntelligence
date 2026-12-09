"""Module-order boundaries R3.4 and R3.5: companies' filings sits below facts
and retrieval, so it names neither (their effects reach it as registered erase
hooks); facts sits below extraction, so the facts service names nothing of
extraction's (the reviewed-value reads live in facts' repository, an Option-1
read join).

import-linter's module-order contract (rule 4) forbids the upward edges as well;
these tests name the decouplings by ruling, and also pin what rule 4 cannot see:
that the facts SERVICE names no extraction ORM class (Option 1 lets only facts'
repository do that, which the per-module models contract enforces) and that the
erase-hook types stay a leaf."""

import ast
from pathlib import Path

import pytest

import fdi.modules.companies.erase as erase
import fdi.modules.companies.services.filings as filings
import fdi.modules.facts.service as financial_facts

SRC = Path(__file__).resolve().parents[2] / "src"


def _modules_of(*owners: str) -> set[str]:
    """Every module of each owner package, the packages included: a re-export
    from `fdi.modules.<owner>` counts too."""
    return {".".join(p.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")
            for o in owners for p in (SRC / "fdi" / "modules" / o).rglob("*.py")}


def _imports(path: str) -> set[str]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            # `from fdi.modules import facts` names module fdi.modules.facts
            imported.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


@pytest.mark.parametrize(("module", "owners", "guard"), [
    (filings, ("facts", "retrieval"),
     {"fdi.modules.facts.service", "fdi.modules.retrieval.ports.vector"}),
    (erase, ("facts", "retrieval"),
     {"fdi.modules.facts.service", "fdi.modules.retrieval.ports.vector"}),
    (financial_facts, ("extraction",), {"fdi.modules.extraction.repository"}),
])
def test_the_module_imports_nothing_from_the_modules_above_it(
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


def test_the_erase_hook_types_are_a_leaf() -> None:
    """facts and retrieval register erase hooks through these types; the module
    names nothing else of companies, so registering loads no registry machinery."""
    imported = _imports(str(erase.__file__))
    assert not {m for m in imported if m.startswith("fdi.modules.")}, sorted(imported)
