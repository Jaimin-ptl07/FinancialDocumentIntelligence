"""A document's latest stage artifact, read the way the
GET /documents/{id}/artifacts/{stage} route reads it: the newest completed
stage run's `artifact_key`, fetched from the artifact store.

Moved here from fdi.modules.companies.services.crossdoc (ruling R3.8): artifacts are the
documents pipeline's outputs, and every reader (companies, facts,
retrieval) sits above documents in the module order.
"""

from collections.abc import Mapping
from typing import cast

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.repositories.registry import RegistryRepository


async def read_artifact(
    repo: RegistryRepository, store: ArtifactStore, doc_id: str, stage: str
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
    sink every other document's resolution."""
    run = await repo.latest_completed_run(doc_id, stage)
    if run is None or run.artifact_key is None:
        return None
    try:
        return cast(Mapping[str, object], await store.get_json(run.artifact_key))
    except Exception:
        return None
