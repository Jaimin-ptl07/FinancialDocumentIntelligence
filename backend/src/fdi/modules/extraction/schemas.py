"""Extraction's request and response views for the configured schema document's
routes (`fdi.modules.extraction.routers.schema_document`) and the `extract` job's
result (re-validated by `GET /jobs/{job_id}/result`). Cut out of
`fdi.api.schemas` (Task 13)."""

from pydantic import BaseModel


class ExtractRequest(BaseModel):
    doc_key: str
    module: str | None = None
    # When False (the default), a persisted record for this exact
    # (doc_id, schema) pair is served as-is -- no retrieval, no LLM calls.
    # Set True to discard it and re-run extraction from scratch.
    force: bool = False


class BoundingRegionView(BaseModel):
    """One page-scoped bounding region, in the shape `ocr`/`provenance`
    already store: `page_number` plus Azure's flat coordinate list."""

    page_number: int | None = None
    polygon: list[object] = []


class BoundingRegionsView(BaseModel):
    """A field's bounding geometry, split by period. `current` is always a
    list (possibly the whole-table/whole-section fallback box); `prior` is
    [] for a non-dual-period field or when no prior-column cell was found."""

    current: list[BoundingRegionView] = []
    prior: list[BoundingRegionView] = []


class ExtractSourceView(BaseModel):
    page: int | None
    snippet: str | None
    evidence_ids: list[str]
    # {current, prior}, not a flat list -- see 2026-07-25 design. A record
    # persisted before this change (schema_version 1) will not validate here;
    # EXTRACTION_RECORD_VERSION was bumped alongside this so a v1 record is a
    # cache miss (re-extracted fresh), never fed to this validator.
    bounding_regions: BoundingRegionsView = BoundingRegionsView()


class ExtractFieldView(BaseModel):
    field_name: str
    value: object
    source: ExtractSourceView
    confidence: float


class ExtractDocumentView(BaseModel):
    doc_key: str
    doc_id: str
    module: str | None
    field_count: int
    fields: list[ExtractFieldView]


class SchemaView(BaseModel):
    """The current field-extraction schema plus the counts a UI header
    shows. `source` is "store" (an edited copy in the artifact bucket) or
    "seed" (the immutable on-disk file, when nothing has been saved yet).
    The document field is named `schema_document`, not `schema`, because
    `schema` shadows a BaseModel attribute."""

    version: str
    source: str
    module_count: int
    unit_count: int
    field_count: int
    schema_document: dict[str, object]


class SchemaWriteRequest(BaseModel):
    base_version: str
    schema_document: dict[str, object]


class SchemaValidateRequest(BaseModel):
    schema_document: dict[str, object]


class SchemaValidationView(BaseModel):
    valid: bool
    errors: list[str]
    module_count: int
    unit_count: int
    field_count: int
