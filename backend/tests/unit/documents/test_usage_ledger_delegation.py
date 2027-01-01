"""R10.1: documents writes usage's ledger only through usage's repository.

`RegistryRepository.record_ocr_usage` and `DocumentRepository.delete` delegate to
`UsageRepository` on the same session, and the delete keeps its order: the Report's
lock, without which a step that ends meanwhile adds rows between the deletes, usage rows,
then stage_run, then document, then one flush. No documents file builds or deletes
a usage row itself."""

import ast
from pathlib import Path
from typing import Any

import pytest

import fdi.modules.documents as documents_pkg
from fdi.modules.documents import DocumentRepository, RegistryRepository
from fdi.modules.documents.repositories import documents as documents_repo
from fdi.modules.documents.repositories import registry as registry_repo

USAGE_MODELS = {"OcrUsageEvent", "LlmUsageEvent"}


class _Session:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def execute(self, stmt: Any) -> None:
        self.log.append(f"execute:{stmt.table.name}")

    async def flush(self) -> None:
        self.log.append("flush")


class _FakeUsageRepository:
    def __init__(self, session: _Session) -> None:
        self.session = session

    async def record_ocr_usage(self, id: str, **kwargs: object) -> None:
        self.session.log.append(f"usage.record_ocr_usage:{id}:{sorted(kwargs.items())}")

    async def delete_for_document(self, doc_id: str) -> None:
        self.session.log.append(f"usage.delete_for_document:{doc_id}")


class _FakeRegistry:
    def __init__(self, session: _Session) -> None:
        self.session = session

    async def lock_document(self, doc_id: str) -> None:
        self.session.log.append(f"lock:{doc_id}")


async def test_record_ocr_usage_goes_through_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry_repo, "UsageRepository", _FakeUsageRepository)
    log: list[str] = []
    await RegistryRepository(_Session(log)).record_ocr_usage(  # type: ignore[arg-type]
        "e1", doc_id="d1", stage_run_id="r1", correlation_id="c1",
        page_count=3, azure_model="m", duration_ms=7,
    )
    assert log == [
        "usage.record_ocr_usage:e1:" + str(sorted({
            "doc_id": "d1", "stage_run_id": "r1", "correlation_id": "c1",
            "page_count": 3, "azure_model": "m", "duration_ms": 7}.items()))
    ]


async def test_delete_locks_the_report_and_drops_usage_rows_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(documents_repo, "UsageRepository", _FakeUsageRepository)
    monkeypatch.setattr(documents_repo, "RegistryRepository", _FakeRegistry, raising=False)
    log: list[str] = []
    await DocumentRepository(_Session(log)).delete("d1")  # type: ignore[arg-type]
    assert log == [
        "lock:d1",
        "usage.delete_for_document:d1",
        "execute:stage_run",
        "execute:document",
        "flush",
    ]


def test_no_documents_file_writes_a_usage_row() -> None:
    root = Path(str(documents_pkg.__file__)).parent
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.ImportFrom) and node.module == "fdi.modules.usage.models"
                    and path.relative_to(root).as_posix() != "repositories/registry.py"):
                offenders.append(f"{path.name}: imports usage models")
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                # A usage row constructed, or a usage table deleted/inserted/updated.
                if name in USAGE_MODELS or (
                    name in {"delete", "insert", "update"}
                    and any(isinstance(a, ast.Name) and a.id in USAGE_MODELS
                            for a in node.args)):
                    offenders.append(f"{path.name}:{node.lineno}: writes {ast.unparse(node)[:60]}")
    assert not offenders, offenders
