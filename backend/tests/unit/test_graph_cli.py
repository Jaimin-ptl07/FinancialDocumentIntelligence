"""`fdi-graph backfill` (ADR-0026) with the database plan, the stage task and
the artifact store faked: what the operator sees, what is dispatched, and when a
receipt is deleted."""

import asyncio
import sys
import types
from typing import Any

import pytest

from fdi.cli import retrieval_graph as graph_cli


class _Task:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def apply_async(self, *, args: list[str], kwargs: dict[str, Any]) -> None:
        self.calls.append((args, kwargs))


class _Artifacts:
    deleted: list[str] = []

    def __init__(self, *_a: object, **_k: object) -> None:
        pass

    async def delete(self, key: str) -> None:
        _Artifacts.deleted.append(key)


class _Settings:
    s3_endpoint = "minio:9000"
    s3_access_key = "a"
    s3_secret_key = "b"
    s3_secure = False
    s3_bucket = "bucket"


def _patch(
    monkeypatch: pytest.MonkeyPatch, plan: list[tuple[str, str | None]]
) -> _Task:
    task = _Task()

    async def fake_plan(_settings: object) -> list[tuple[str, str | None]]:
        return plan

    monkeypatch.setattr(graph_cli, "_plan", fake_plan)
    monkeypatch.setattr(graph_cli, "get_settings", lambda: _Settings())
    monkeypatch.setattr(graph_cli, "Minio", lambda *a, **k: object())
    monkeypatch.setattr(graph_cli, "ArtifactStore", _Artifacts)
    # The real module builds the Celery app at import; the CLI imports it lazily.
    monkeypatch.setitem(sys.modules, "fdi.workers.tasks",
                        types.SimpleNamespace(run_stage_task=task))
    _Artifacts.deleted = []
    return task


def test_dry_run_lists_reports_and_dispatches_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    task = _patch(monkeypatch, [("d1", "artifacts/d1/graph_load/v2/x.json"), ("d2", None)])
    asyncio.run(graph_cli.amain(["backfill", "--dry-run"]))
    out = capsys.readouterr().out
    assert "d1\tgraph_load" in out and "d2\tgraph_load" in out
    assert "would dispatch graph_load for 2 reports" in out
    assert task.calls == []


def test_backfill_dispatches_graph_load_per_report_and_keeps_receipts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    task = _patch(monkeypatch, [("d1", "artifacts/d1/graph_load/v2/x.json"), ("d2", None)])
    asyncio.run(graph_cli.amain(["backfill"]))
    assert [args for args, _ in task.calls] == [["d1", "graph_load"], ["d2", "graph_load"]]
    correlation_ids = {kw["correlation_id"] for _, kw in task.calls}
    assert len(correlation_ids) == 1  # one operator action, one correlation id
    assert _Artifacts.deleted == []  # the v3 bump already makes each a cache miss
    assert "dispatched graph_load for 2 reports" in capsys.readouterr().out


def test_force_deletes_each_existing_receipt_before_dispatch(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _patch(monkeypatch, [("d1", "artifacts/d1/graph_load/v3/x.json"), ("d2", None)])
    asyncio.run(graph_cli.amain(["backfill", "--force"]))
    assert _Artifacts.deleted == ["artifacts/d1/graph_load/v3/x.json"]
    assert len(task.calls) == 2


def test_nothing_to_backfill_dispatches_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    task = _patch(monkeypatch, [])
    asyncio.run(graph_cli.amain(["backfill"]))
    assert task.calls == []
    assert "dispatched graph_load for 0 reports" in capsys.readouterr().out
