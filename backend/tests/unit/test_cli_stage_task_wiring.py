"""`fdi-retrieval` and `fdi-graph` hand retrieval's CLI the worker's `fdi.run_stage`
task (R19.3(e)): a module may not import `fdi.workers`, so each console-script root
supplies a loader that imports `fdi.workers.tasks.run_stage_task` on first use."""

import sys
import types
from collections.abc import Callable
from typing import Any

import pytest

import fdi.cli.retrieval as retrieval_root
import fdi.cli.retrieval_graph as graph_root


@pytest.mark.parametrize(("root", "command"), [
    (retrieval_root, "main_retrieval"),
    (graph_root, "main_graph"),
])
def test_root_passes_the_run_stage_task_loader(
    monkeypatch: pytest.MonkeyPatch, root: types.ModuleType, command: str,
) -> None:
    sentinel = object()
    fake_tasks = types.ModuleType("fdi.workers.tasks")
    fake_tasks.run_stage_task = sentinel  # type: ignore[attr-defined]
    # The real module builds the Celery app at import; the loader only needs the name.
    monkeypatch.setitem(sys.modules, "fdi.workers.tasks", fake_tasks)
    seen: dict[str, Any] = {}

    def fake_command(argv: list[str] | None, *, stage_task: Callable[[], Any]) -> None:
        seen["argv"], seen["loader"] = argv, stage_task

    monkeypatch.setattr(root.cli, command, fake_command)
    root.main(["--help"])
    assert seen["argv"] == ["--help"]
    assert seen["loader"]() is sentinel
