"""R3.2: job kinds register their handlers; `jobs` imports no kind's module.

The runner (`fdi.modules.jobs.service.execute_job`) looks a job's kind up in a
`JobHandlerRegistry`; each kind-owning module exposes
`register_job_handlers(registry)`, and the worker's composition root calls
them all at boot."""

import pytest

from fdi.modules.jobs import JobHandlerRegistry


async def _handler(params: dict[str, object], services: object, ref: object) -> object:
    return {}


def test_registry_rejects_duplicate_kind() -> None:
    registry = JobHandlerRegistry()
    registry.register("extract", _handler)
    with pytest.raises(ValueError, match="'extract'"):
        registry.register("extract", _handler)


def test_unknown_kind_raises_same_error_as_before() -> None:
    """Before R3.2 the runner did `_HANDLERS[kind]` on a plain dict: an
    unknown kind raised `KeyError(kind)`, which `execute_job` recorded as the
    job's error `"KeyError: 'nope'"` and re-raised."""
    registry = JobHandlerRegistry()
    registry.register("extract", _handler)
    with pytest.raises(KeyError) as caught:
        registry.get("nope")
    assert type(caught.value) is KeyError
    assert caught.value.args == ("nope",)
    assert f"{type(caught.value).__name__}: {caught.value}" == "KeyError: 'nope'"


def test_boot_registers_all_current_kinds() -> None:
    """The kinds hard-coded from `_HANDLERS` in jobs.py before R3.2."""
    import fdi.workers.composition  # noqa: F401 -- boot: registers every kind
    from fdi.modules.jobs.service import JOB_HANDLERS, JOB_KINDS

    expected = {"ask", "extract", "factsheet", "eval", "extraction", "research_report",
                "llm_eval"}
    assert set(JOB_HANDLERS.kinds()) == expected
    assert set(JOB_KINDS) == expected


def test_jobs_imports_no_kind_module() -> None:
    """jobs sits low (R3.2): no jobs file imports any module above it (where every
    handler lives), at any depth -- `...services.llm_eval.job` included."""
    import ast
    from pathlib import Path

    import fdi.modules.jobs as jobs_pkg

    higher = ("documents", "companies", "facts", "retrieval", "extraction", "agents",
              "research", "evaluation")
    prefixes = tuple(f"fdi.modules.{m}" for m in higher)
    root = Path(str(jobs_pkg.__file__)).parent
    files = sorted(root.rglob("*.py"))
    assert any(f.name == "service.py" for f in files)
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {n.module for n in ast.walk(tree)
                    if isinstance(n, ast.ImportFrom) and n.module}
        imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
                     for a in n.names}
        for name in imported:
            assert not (name == "fdi.modules" or name.startswith(prefixes)), (path.name, name)
