"""Fresh-import cycle guard (R15.4, modular-monolith restructure).

A lower module's repository may read a higher module's `models` (Option 1). Importing
`fdi.modules.<m>.models` runs `fdi.modules.<m>.__init__` first. If that `__init__`
eagerly loads code that imports the lower module, the lower module ends up
half-initialised: "cannot import name ... from partially initialized module". The
full suite never sees this, because something else has always imported the module
first, so every target here is imported ALONE, in a fresh interpreter.

Targets come from the filesystem, so a module added later is covered automatically:
every `fdi.modules.*` package, and every `repository` / `repositories` module (with
its submodules) under `fdi.modules`.

Lazy public APIs (PEP 562: an `__init__` that defines `_EXPORTS`) also get a
consistency check. Their TYPE_CHECKING imports, `_EXPORTS` keys and `__all__` must
name the same set, and `dir()` must list `__all__` before any name has been used.
"""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[3] / "src"
MODULES = SRC / "fdi" / "modules"


def _dotted(path: Path) -> str:
    parts = path.relative_to(SRC).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _packages() -> list[Path]:
    return sorted(p for p in MODULES.iterdir() if (p / "__init__.py").is_file())


def _targets() -> list[str]:
    found = {_dotted(p / "__init__.py") for p in _packages()}
    for path in MODULES.rglob("*.py"):
        rel = path.relative_to(MODULES).parts
        if any(part in ("repository.py", "repositories") for part in rel):
            found.add(_dotted(path))
    return sorted(found)


def _lazy_inits() -> list[Path]:
    return [p / "__init__.py" for p in _packages()
            if "_EXPORTS" in (p / "__init__.py").read_text(encoding="utf-8")]


def _run(code: str) -> subprocess.CompletedProcess[str]:
    """Run `code` in a fresh interpreter against THIS tree's `fdi`. A borrowed venv's
    editable install could point at another worktree, so SRC goes first on PYTHONPATH,
    and the child asserts that `fdi` really came from SRC."""
    env = {**os.environ,
           "PYTHONPATH": os.pathsep.join(filter(None, [str(SRC),
                                                       os.environ.get("PYTHONPATH")]))}
    guard = (
        "import fdi, pathlib\n"
        f"assert pathlib.Path(fdi.__file__).resolve().is_relative_to({str(SRC)!r}), "
        "fdi.__file__\n"
    )
    return subprocess.run([sys.executable, "-c", guard + code], capture_output=True,
                          text=True, timeout=120, cwd=SRC.parent, env=env, check=False)


def test_targets_are_discovered() -> None:
    targets = _targets()
    # Guards a vacuous check: jobs' models are read by llmops' and usage's repositories.
    assert {"fdi.modules.jobs", "fdi.modules.llmops.repository",
            "fdi.modules.usage.repository"} <= set(targets)


@pytest.mark.parametrize("target", _targets())
def test_imports_alone_in_a_fresh_interpreter(target: str) -> None:
    result = _run(f"import {target}")
    assert result.returncode == 0, f"import {target} failed alone:\n{result.stderr[-3000:]}"


def _lazy_names(init: Path) -> tuple[set[str], set[str], set[str]]:
    tree = ast.parse(init.read_text(encoding="utf-8"))
    checking: set[str] = set()
    exports: set[str] = set()
    declared: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for stmt in node.body:
                if isinstance(stmt, ast.ImportFrom):
                    checking |= {a.asname or a.name for a in stmt.names}
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, ast.AnnAssign) else [])
        names = {t.id for t in targets if isinstance(t, ast.Name)}
        value = getattr(node, "value", None)
        if "_EXPORTS" in names and isinstance(value, ast.Dict):
            exports = {k.value for k in value.keys if isinstance(k, ast.Constant)}
        if "__all__" in names and isinstance(value, ast.List):
            declared = {e.value for e in value.elts if isinstance(e, ast.Constant)}
    return checking, exports, declared


def test_jobs_is_lazy() -> None:
    """Guards a vacuous check: jobs is the first lazy module (R15.4)."""
    assert MODULES / "jobs" / "__init__.py" in _lazy_inits()


@pytest.mark.parametrize("init", _lazy_inits(), ids=lambda p: p.parent.name)
def test_lazy_init_names_agree(init: Path) -> None:
    checking, exports, declared = _lazy_names(init)
    assert declared, "no __all__"
    assert checking == exports == declared, {
        "TYPE_CHECKING only": sorted(checking - declared),
        "_EXPORTS only": sorted(exports - declared),
        "__all__ only": sorted(declared - checking - exports),
    }


@pytest.mark.parametrize("init", _lazy_inits(), ids=lambda p: p.parent.name)
def test_lazy_init_dir_lists_all_before_use(init: Path) -> None:
    package = _dotted(init)
    result = _run(
        f"import {package} as p\n"
        "missing = sorted(set(p.__all__) - set(dir(p)))\n"
        "assert not missing, missing\n"
        "for name in p.__all__:\n"
        "    getattr(p, name)\n"
    )
    assert result.returncode == 0, result.stderr[-3000:]
