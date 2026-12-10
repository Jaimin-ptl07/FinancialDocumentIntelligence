"""Extraction's request-scoped dependencies (ruling R3.7): the extractor
client and the extraction schema's path, both set in lifespan. Moved out
of `fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.modules.extraction.services.extractor.prompting import ExtractorClient


def get_extractor_client(request: Request) -> ExtractorClient | None:
    extractor_client: ExtractorClient | None = request.app.state.extractor_client
    return extractor_client


def get_extraction_schema_path(request: Request) -> str:
    path: str = request.app.state.extraction_schema_path
    return path


ExtractorClientDep = Annotated[ExtractorClient | None, Depends(get_extractor_client)]
ExtractionSchemaPathDep = Annotated[str, Depends(get_extraction_schema_path)]
