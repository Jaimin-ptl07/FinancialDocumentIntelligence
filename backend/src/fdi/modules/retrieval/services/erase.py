"""Retrieval's part of erasing a Report (R3.4): its vectors leave Milvus.

Registered at boot (`fdi.workers.composition`) as an erase hook, so the
Company-side erase (`fdi.modules.companies.services.filings`) names no retrieval store. It runs
where the delete always ran: after the artifact prefixes, before the
Postgres row, inside the caller's transaction.
"""

import asyncio
from typing import cast

from fdi.modules.companies import EraseContext, ReportEraseHook, ReportEraseHooks
from fdi.modules.retrieval.ports.vector import VectorStore


async def delete_vectors(ctx: EraseContext) -> None:
    """Delete the Report's vectors; nothing when Milvus is unconfigured
    (the optional `vector` profile)."""
    vector_store = ctx.services.get("vector_store")
    if vector_store is not None:
        await asyncio.to_thread(cast(VectorStore, vector_store).delete_document, ctx.doc_id)


def register_erase_hooks(hooks: ReportEraseHooks) -> None:
    hooks.register(ReportEraseHook(name="vectors", purge=delete_vectors))
