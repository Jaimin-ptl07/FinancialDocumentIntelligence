"""R10.1: documents writes usage's ledger only through usage's repository.

`RegistryRepository.record_ocr_usage` and `DocumentRepository.delete` delegate to
`UsageRepository` on the same session, and the delete keeps its order: the Report's
lock, without which a step that ends meanwhile adds rows between the deletes, and its row,
then what Azure may still charge for, the usage rows, which stay without the Report, then
stage_run, then document, and last the end of the Processing run, which may lock its Batch.
Its cost is complete by then, and its row refers to none of those that are gone. No
documents file builds or deletes a usage row itself."""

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
        what = stmt.table.name if hasattr(stmt, "table") else str(stmt).split("FROM ")[1]
        self.log.append("execute:" + " ".join(what.split()))

    async def flush(self) -> None:
        self.log.append("flush")


class _FakeUsageRepository:
    def __init__(self, session: _Session) -> None:
        self.session = session

    async def record_ocr_usage(self, id: str, **kwargs: object) -> None:
        self.session.log.append(f"usage.record_ocr_usage:{id}:{sorted(kwargs.items())}")

    async def detach_from_document(self, doc_id: str) -> None:
        self.session.log.append(f"usage.detach_from_document:{doc_id}")


class _FakeOperations:
    def __init__(self, session: _Session) -> None:
        self.session = session

    async def charge_before_deletion(self, doc_id: str) -> None:
        self.session.log.append(f"ocr.charge_before_deletion:{doc_id}")


class _FakeSteps:
    def __init__(self, session: _Session) -> None:
        self.session = session

    async def open_run(self, doc_id: str) -> str | None:
        return None if doc_id == "idle" else f"run of {doc_id}"

    async def close_run(self, run: str, outcome: str) -> None:
        self.session.log.append(f"close:{run}:{outcome}")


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


@pytest.mark.parametrize("doc_id", ["d1", "idle"])
async def test_delete_locks_the_report_and_keeps_what_was_spent(
    monkeypatch: pytest.MonkeyPatch, doc_id: str,
) -> None:
    monkeypatch.setattr(documents_repo, "UsageRepository", _FakeUsageRepository)
    monkeypatch.setattr(documents_repo, "RegistryRepository", _FakeRegistry)
    monkeypatch.setattr(documents_repo, "OcrOperationRepository", _FakeOperations)
    monkeypatch.setattr(documents_repo, "StepRepository", _FakeSteps)
    log: list[str] = []
    await DocumentRepository(_Session(log)).delete(doc_id)  # type: ignore[arg-type]
    assert log == [
        f"lock:{doc_id}",
        "execute:document WHERE document.id = :id_1 FOR UPDATE",
        f"ocr.charge_before_deletion:{doc_id}",
        f"usage.detach_from_document:{doc_id}",
        "execute:stage_run",
        "execute:document",
        *([] if doc_id == "idle" else [f"close:run of {doc_id}:cancelled"]),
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
