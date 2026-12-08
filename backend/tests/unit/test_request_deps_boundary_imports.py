"""Module-order boundaries R3.7 and R3.8 open, checked from the path map.

R3.7: a module reaches the request-scoped dependencies through files the map
sends below or into the modules (identity's auth gate, the session dep in
infrastructure.db, each module's `dependencies`) -- never through `fdi.api`
glue, which sits above every module. R3.8: the pure helpers the lower
modules share moved below agents, so those modules name nothing of agents'.
"""

import ast
import tomllib
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2]
SRC = BACKEND / "src"
MOVES: dict[str, str] = tomllib.loads(
    (BACKEND / "tools" / "restructure" / "pathmap.toml").read_text(encoding="utf-8"))["moves"]
# The god file each module task cuts its Pydantic slice out of (recipe step 4).
GOD_FILES = {"fdi.api.schemas"}


def _path(module: str) -> Path:
    # A file a module task has already moved is read from where it lives now.
    module = MOVES[module] if not _exists(module) and module in MOVES else module
    base = SRC.joinpath(*module.split("."))
    return base / "__init__.py" if base.is_dir() else base.with_suffix(".py")


def _exists(module: str) -> bool:
    base = SRC.joinpath(*module.split("."))
    return base.is_dir() or base.with_suffix(".py").exists()


def _imports(module: str) -> set[str]:
    tree = ast.parse(_path(module).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    return imported


def _modules_of(*owners: str) -> set[str]:
    return {old for old, new in MOVES.items()
            if any(new == f"fdi.modules.{o}" or new.startswith(f"fdi.modules.{o}.")
                   for o in owners)}


def test_no_module_file_imports_api_glue() -> None:
    """Every file bound for a module imports from `fdi.api` only what is
    itself bound for a module (its routers, dependencies, ...) or a god file
    the module tasks slice."""
    bound = [old for old, new in MOVES.items() if new.startswith("fdi.modules.")]
    assert "fdi.api.v1.usage" in bound  # guards a vacuous check
    offenders = {
        old: sorted(i for i in _imports(old)
                    if i.startswith("fdi.api.") and i in _all_files()
                    and not MOVES.get(i, "").startswith("fdi.modules.")
                    and i not in GOD_FILES)
        for old in bound
    }
    assert not {k: v for k, v in offenders.items() if v}


def _all_files() -> set[str]:
    return {".".join(p.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")
            for p in (SRC / "fdi").rglob("*.py")}


@pytest.mark.parametrize(("module", "owners", "guard"), [
    # R3.8: the chat helpers and json_object live beside the model-call policy
    ("fdi.infrastructure.llm.model_policy", ("agents",), {"fdi.core.agent_plan"}),
    ("fdi.platform.semantic", ("agents",), {"fdi.platform.agent"}),
    ("fdi.platform.extractor", ("agents",), {"fdi.platform.agent"}),
    # R3.8: require_meta is fdi.shared.llm.call's
    ("fdi.pipeline.semantic", ("agents",), {"fdi.pipeline.agent"}),
    ("fdi.pipeline.extractor", ("agents",), {"fdi.pipeline.agent"}),
    # R3.8: LLM_EVAL_JOB is fdi.modules.llmops.domain.gate's
    ("fdi.api.limits", ("agents",), {"fdi.pipeline.agent_runs"}),
    ("fdi.modules.llmops.router", ("agents",), {"fdi.pipeline.agent_runs", "fdi.api.agents_deps"}),
    # R3.7: usage reads its spend cap without naming jobs' limits
    ("fdi.api.v1.usage", ("jobs",), {"fdi.api.jobs_deps", "fdi.api.limits"}),
    # R3.7: the erase services name nothing of retrieval
    ("fdi.api.companies_deps", ("retrieval",), {"fdi.api.retrieval_deps"}),
])
def test_the_module_imports_nothing_the_map_sends_above_it(
    module: str, owners: tuple[str, ...], guard: set[str]
) -> None:
    above = _modules_of(*owners)
    assert guard <= above  # guards a vacuous check
    # An owner that has moved is imported under its new name, so compare both.
    above |= {MOVES[o] for o in above}
    imported = _imports(module)
    assert not imported & above, sorted(imported & above)
