"""Retrieval's part of erasing a Report (R3.4): its vectors leave Milvus.

Registered at boot (`fdi.workers.composition`) as an erase hook, so the
Company-side erase (`fdi.modules.companies.services.filings`) names no retrieval store. It runs
after the artifact prefixes and before the Postgres row, inside the caller's
transaction -- and once more when that has committed: until then an `index` step
at work could still write entries and end as if nothing had happened.
"""

import asyncio
from typing import cast

import structlog

from fdi.modules.companies import EraseContext, ReportEraseHook, ReportEraseHooks
from fdi.modules.retrieval.ports.vector import VectorStore

log = structlog.get_logger(__name__)


async def delete_vectors(ctx: EraseContext) -> None:
    """Delete the Report's vectors; nothing when Milvus is unconfigured
    (the optional `vector` profile)."""
    vector_store = ctx.services.get("vector_store")
    if vector_store is not None:
        await asyncio.to_thread(cast(VectorStore, vector_store).delete_document, ctx.doc_id)


async def delete_late_vectors(ctx: EraseContext) -> None:
    """Delete what was written since `delete_vectors`. The Report is deleted by now, so a
    failure is only logged."""
    try:
        await delete_vectors(ctx)
    except Exception as exc:  # noqa: BLE001
        log.warning("report.vectors_may_be_left", doc_id=ctx.doc_id, error=repr(exc))


def register_erase_hooks(hooks: ReportEraseHooks) -> None:
    hooks.register(ReportEraseHook(
        name="vectors", purge=delete_vectors, after_commit=delete_late_vectors))
