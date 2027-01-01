"""A document's latest stage artifact, read the way the
GET /documents/{id}/artifacts/{stage} route reads it: the newest completed
stage run's `artifact_key`, fetched from the artifact store.

Moved here from fdi.modules.companies.services.crossdoc (ruling R3.8): artifacts are the
documents pipeline's outputs, and every reader (companies, facts,
retrieval) sits above documents in the module order.
"""

import asyncio
from collections.abc import Collection, Mapping
from typing import cast

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.repositories.registry import RegistryRepository


async def read_artifact(
    repo: RegistryRepository, store: ArtifactStore, doc_id: str, stage: str,
    *, shared: bool = False,
) -> Mapping[str, object] | None:
    """The latest `stage` artifact for `doc_id`, or None -- same read path as
    the GET /documents/{id}/artifacts/{stage} route.

    Public (RT-7's fdi.modules.retrieval.services.entities reuses this for `knowledge`, the same
    "one document's store failure isolates, does not abort the whole scan"
    posture resolve_entities relies on for its corpus-wide loop).

    A store-level read failure (the recorded `artifact_key` no longer resolves
    against THIS store -- e.g. deleted, or from a differently-configured store)
    degrades to "no artifact" rather than aborting the whole corpus scan over
    one document. Same isolate-one-failure posture as `routes._probe`: a scan
    over many independently-produced artifacts should not let one bad object
    sink every other document's resolution.

    `shared`: the caller only reads the body, so it may get the process
    cache's copy (`ArtifactStore.get_artifact`)."""
    run = await repo.latest_completed_run(doc_id, stage)
    if run is None or run.artifact_key is None:
        return None
    try:
        body = (await store.get_artifact(run.artifact_key, run.output_hash) if shared
                else await store.get_json(run.artifact_key))
        return cast(Mapping[str, object], body)
    except Exception:
        return None


async def read_artifacts(
    repo: RegistryRepository, store: ArtifactStore, doc_ids: Collection[str],
    stages: Collection[str],
) -> dict[tuple[str, str], Mapping[str, object]]:
    """`read_artifact` of many, by (Report, stage), for one query."""
    found = await repo.latest_results(doc_ids, stages)

    async def read(key: str) -> Mapping[str, object] | None:
        try:
            return cast(Mapping[str, object], await store.get_json(key))
        except Exception:
            return None

    bodies = await asyncio.gather(*(read(key) for key in found.values()))
    return {which: body for which, body in zip(found, bodies, strict=True) if body is not None}
