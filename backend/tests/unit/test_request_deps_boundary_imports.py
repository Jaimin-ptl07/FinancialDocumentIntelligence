"""Module-order boundaries R3.7 and R3.8.

R3.7: a module reaches the request-scoped dependencies through files below or
inside the modules (identity's auth gate, the session dep in
`fdi.infrastructure.db`, each module's `dependencies`) -- never through the
entrypoints (`fdi.api`, `fdi.main`, `fdi.lifespan`, `fdi.workers`, `fdi.cli`),
which sit above every module. R3.8: the pure helpers the lower modules share
moved below agents, so those modules name nothing of agents'.

import-linter's rule 1 (entrypoints above modules) and rule 4 (module order)
forbid the same edges; these tests name each decoupling by its ruling, so a
regression reads as the decision it undoes.
"""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"
MODULES = SRC / "fdi" / "modules"
ENTRYPOINTS = ("fdi.api", "fdi.main", "fdi.lifespan", "fdi.workers", "fdi.cli")


def _name(path: Path) -> str:
    return ".".join(path.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")


def _files(module: str) -> list[Path]:
    """The module's file, or every file of its package."""
    base = SRC.joinpath(*module.split("."))
    return sorted(base.rglob("*.py")) if base.is_dir() else [base.with_suffix(".py")]


def _imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def _modules_of(*owners: str) -> set[str]:
    """Every module of each owner package, the packages included: a re-export
    from `fdi.modules.<owner>` counts too."""
    return {_name(p) for o in owners for p in (MODULES / o).rglob("*.py")}


def test_no_module_file_imports_an_entrypoint() -> None:
    """R3.7: every file under `fdi.modules` reaches its request glue from below
    (identity's public API, `fdi.infrastructure.db`, its own `dependencies`)."""
    files = sorted(MODULES.rglob("*.py"))
    assert any(p.name == "dependencies.py" for p in files)  # guards a vacuous check
    offenders = {
        _name(p): sorted(i for i in _imports_of(p)
                         if any(i == e or i.startswith(f"{e}.") for e in ENTRYPOINTS))
        for p in files
    }
    assert not {k: v for k, v in offenders.items() if v}


@pytest.mark.parametrize(("module", "owners"), [
    # R3.8: the chat helpers and json_object live beside the model-call policy
    ("fdi.infrastructure.llm.model_policy", ("agents",)),
    ("fdi.modules.documents.infrastructure.azure_semantic", ("agents",)),
    ("fdi.modules.extraction.infrastructure.azure_extractor", ("agents",)),
    # R3.8: require_meta is fdi.shared.llm.call's
    ("fdi.modules.documents.ports.semantic", ("agents",)),
    ("fdi.modules.extraction.services.extractor", ("agents",)),
    # R3.8: LLM_EVAL_JOB is fdi.modules.llmops.domain.gate's
    ("fdi.modules.jobs.limits", ("agents",)),
    ("fdi.modules.llmops.router", ("agents",)),
    # R3.7: usage reads its spend cap without naming jobs' limits
    ("fdi.modules.usage.router", ("jobs",)),
    # R3.7: the erase services name nothing of retrieval
    ("fdi.modules.companies.dependencies", ("retrieval",)),
])
def test_the_module_imports_nothing_from_the_modules_above_it(
    module: str, owners: tuple[str, ...]
) -> None:
    files = _files(module)
    assert all(p.is_file() for p in files), files  # the module exists where named
    above = _modules_of(*owners)
    assert {f"fdi.modules.{o}" for o in owners} <= above  # guards a vacuous check
    imported: set[str] = set()
    for path in files:
        imported |= _imports_of(path)
    assert not imported & above, sorted(imported & above)
