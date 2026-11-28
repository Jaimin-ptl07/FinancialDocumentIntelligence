"""`fdi-graph` (#59) with the graph store and the repair step faked: what the
operator sees, and which Reports a repair would reload."""

import asyncio

import pytest

from fdi.platform.graphstore import GraphSchemaStatus
from fdi.workers import graph_cli


class _Store:
    def __init__(self, status: GraphSchemaStatus) -> None:
        self.status = status
        self.closed = False

    def ensure_schema(self) -> GraphSchemaStatus:
        return self.status

    def close(self) -> None:
        self.closed = True


def _patch(monkeypatch: pytest.MonkeyPatch, status: GraphSchemaStatus) -> _Store:
    store = _Store(status)
    monkeypatch.setattr(graph_cli, "get_settings", lambda: object())
    monkeypatch.setattr(graph_cli, "_graph_store", lambda settings: store)
    return store


def test_setup_reports_a_clean_graph_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _patch(monkeypatch, GraphSchemaStatus(unique=True, duplicate_doc_ids=(), labelled=7))
    asyncio.run(graph_cli.amain(["setup"]))
    out = capsys.readouterr().out
    assert "labelled 7 nodes" in out
    assert "graph_node_id constraint: present" in out
    assert store.closed


def test_setup_names_duplicated_reports_and_exits_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, GraphSchemaStatus(unique=False, duplicate_doc_ids=("d1", "d2"), labelled=0))
    with pytest.raises(SystemExit) as exc:
        asyncio.run(graph_cli.amain(["setup"]))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "DUPLICATED\td1" in out and "DUPLICATED\td2" in out
    assert "fdi-graph repair" in out


def test_repair_reloads_only_the_duplicated_reports(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch(monkeypatch, GraphSchemaStatus(
        unique=False, duplicate_doc_ids=(None, "d1"), labelled=0
    ))
    seen: list[tuple[list[str], bool]] = []

    async def fake_repair(settings: object, doc_ids: list[str], *, dry_run: bool) -> int:
        seen.append((doc_ids, dry_run))
        return len(doc_ids)

    monkeypatch.setattr(graph_cli, "_repair", fake_repair)
    asyncio.run(graph_cli.amain(["repair", "--dry-run"]))
    captured = capsys.readouterr()
    assert seen == [(["d1"], True)]
    assert "would reload 1 reports" in captured.out
    assert "no doc_id" in captured.err
