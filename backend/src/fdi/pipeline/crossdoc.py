"""Corpus-level entity resolution orchestrator.

Enumerates every document, reads each one's already-cached `embedding` and
`knowledge` artifacts, clusters documents on embedding similarity, and folds each
cluster into an entity record. A pipeline-layer service that imports platform
(repository + store) and core -- the same shape as fdi.modules.documents.services.intake and
fdi.pipeline.eval_service, called by an API route. pipeline -> platform -> core
is legal under the layers contract. Makes no new embedding call: the vectors are
the SP-13 per-section vectors already stored, mean-pooled by fdi.core.crossdoc.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.crossdoc import cluster, consolidate_entity, document_vector
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.services.artifacts import read_artifact
from fdi.platform.db.repository import RegistryRepository


async def resolve_entities(
    *, session: AsyncSession, store: ArtifactStore, threshold: float
) -> dict[str, object]:
    repo = RegistryRepository(session)
    documents = await repo.list_documents()

    vectors: dict[str, list[float]] = {}
    stash: dict[str, dict[str, object]] = {}
    unresolved: list[str] = []

    for doc in documents:
        embedding = await read_artifact(repo, store, doc.id, "embedding")
        vec = document_vector(embedding) if embedding is not None else []
        if not vec:
            unresolved.append(doc.id)
            continue
        knowledge = await read_artifact(repo, store, doc.id, "knowledge")
        vectors[doc.id] = vec
        stash[doc.id] = {
            "doc_id": doc.id,
            "doc_key": doc.doc_key,
            "version": doc.version,
            "knowledge": knowledge if knowledge is not None else {},
        }

    components = cluster(vectors, threshold)
    entities = [consolidate_entity([stash[d] for d in comp]) for comp in components]

    return {
        "schema_version": 1,
        "threshold": threshold,
        "entity_count": len(entities),
        "entities": entities,
        "unresolved": sorted(unresolved),
    }
