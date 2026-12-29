"""retrieval: the Retrieval service (S4) and the retrieval layer under it -- the
chunks a Report is cut into, their embeddings and the vector index (dense BGE +
Milvus BM25), the Report's structure graph (Postgres `graph_node`/`graph_edge`,
ADR-0026), hybrid/structured/structural/cross-document retrieval into Evidence,
Evidence inspection, the RT-5..RT-9 lookups (graph, tables, concepts, entity
timeline and comparison) and the vector delete a Report erase runs (R3.4). Its
pure domain (chunk building and fusion, Evidence context reads, the entity
timeline/comparison builders) is in `domain/`.

The public API of this module: what other modules use, and nothing more. Never ORM
models, never routers (the composition root imports the routers directly), never the
store adapters (`infrastructure/`: the composition roots build them). The pure domain
is public through `fdi.modules.retrieval.domain`.

The names load on first use (PEP 562, the default template since R12.1), not when
the package is imported. Importing any `fdi.modules.retrieval.domain` module runs
this `__init__` first; loading the services eagerly would make every pure domain
import pull in sqlalchemy, the documents, companies and facts services and the
FastAPI dependencies. No lower module reads retrieval's models. Stages register only
when the collector imports `fdi.modules.retrieval.stages` (or a stage is named).
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Request-scoped dependencies (R3.7): the embedder and vector store the lifespan
    # builds.
    from fdi.modules.retrieval.dependencies import EmbedderDep, VectorStoreDep

    # Ports: the seams the stages, the services and the agent tools are typed with.
    from fdi.modules.retrieval.ports.embeddings import EmbeddingClient
    from fdi.modules.retrieval.ports.graph import GraphStore
    from fdi.modules.retrieval.ports.vector import VectorStore, VectorStoreUnreachable

    # Services: the Retrieval service, its request and inspected Evidence, the pre-S4
    # search surface, chunk reads, the RT-5..RT-7 lookups, and the Report-erase hook
    # the composition root registers (R3.4).
    from fdi.modules.retrieval.services.entities import (
        compare_concept_across_versions,
        entity_timeline,
    )
    from fdi.modules.retrieval.services.erase import register_erase_hooks
    from fdi.modules.retrieval.services.evidence import (
        NOTE_REFERENCE_KINDS,
        EvidencePackage,
        InspectedEvidence,
        RetrievalRequest,
        Scope,
        StructuralTarget,
    )
    from fdi.modules.retrieval.services.graphquery import document_structure
    from fdi.modules.retrieval.services.legacy import RetrievalUnavailable, legacy_search
    from fdi.modules.retrieval.services.search import read_chunks
    from fdi.modules.retrieval.services.tables import concept_lookup, get_tables
    from fdi.modules.retrieval.services.unified import RetrievalService

_EXPORTS: dict[str, str] = {
    "EmbedderDep": "fdi.modules.retrieval.dependencies",
    "VectorStoreDep": "fdi.modules.retrieval.dependencies",
    "EmbeddingClient": "fdi.modules.retrieval.ports.embeddings",
    "GraphStore": "fdi.modules.retrieval.ports.graph",
    "VectorStore": "fdi.modules.retrieval.ports.vector",
    "VectorStoreUnreachable": "fdi.modules.retrieval.ports.vector",
    "compare_concept_across_versions": "fdi.modules.retrieval.services.entities",
    "entity_timeline": "fdi.modules.retrieval.services.entities",
    "register_erase_hooks": "fdi.modules.retrieval.services.erase",
    "InspectedEvidence": "fdi.modules.retrieval.services.evidence",
    "NOTE_REFERENCE_KINDS": "fdi.modules.retrieval.services.evidence",
    "EvidencePackage": "fdi.modules.retrieval.services.evidence",
    "RetrievalRequest": "fdi.modules.retrieval.services.evidence",
    "Scope": "fdi.modules.retrieval.services.evidence",
    "StructuralTarget": "fdi.modules.retrieval.services.evidence",
    "document_structure": "fdi.modules.retrieval.services.graphquery",
    "RetrievalUnavailable": "fdi.modules.retrieval.services.legacy",
    "legacy_search": "fdi.modules.retrieval.services.legacy",
    "read_chunks": "fdi.modules.retrieval.services.search",
    "concept_lookup": "fdi.modules.retrieval.services.tables",
    "get_tables": "fdi.modules.retrieval.services.tables",
    "RetrievalService": "fdi.modules.retrieval.services.unified",
}


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    # dependencies
    "EmbedderDep",
    "VectorStoreDep",
    # ports
    "EmbeddingClient",
    "GraphStore",
    "VectorStore",
    "VectorStoreUnreachable",
    # services
    "NOTE_REFERENCE_KINDS",
    "InspectedEvidence",
    "EvidencePackage",
    "RetrievalRequest",
    "RetrievalService",
    "RetrievalUnavailable",
    "Scope",
    "StructuralTarget",
    "compare_concept_across_versions",
    "concept_lookup",
    "document_structure",
    "entity_timeline",
    "get_tables",
    "legacy_search",
    "read_chunks",
    "register_erase_hooks",
]
