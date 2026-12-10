"""Companies' request-scoped dependencies (ruling R3.7): what a Report's
erase hooks read, and the entity-resolution threshold. Moved out of
`fdi.api.deps`. The HTTP glue companies' and research's routers share (R11.3) --
`refused` and the response mappers -- is in `presenters` (R11.5, Task 17)."""

from collections.abc import Mapping
from typing import Annotated

from fastapi import Depends, Request


def get_erase_services(request: Request) -> Mapping[str, object]:
    """The clients a Report's erase hooks read (R3.4), keyed by name: the
    erase routes pass this through instead of naming another module's
    store. `vector_store` is None when Milvus is unconfigured.

    It reads `app.state.vector_store` itself -- the same read retrieval's
    `get_vector_store` makes -- because companies sits below retrieval in
    the module order and so names nothing of it."""
    vector_store: object | None = request.app.state.vector_store
    return {"vector_store": vector_store}


def get_entity_threshold(request: Request) -> float:
    threshold: float = request.app.state.entity_threshold
    return threshold


EraseServicesDep = Annotated[Mapping[str, object], Depends(get_erase_services)]
EntityThresholdDep = Annotated[float, Depends(get_entity_threshold)]
