"""Retrieval's HTTP views. The unversioned search, entity, table, keyword/hybrid
and graph routes' requests and responses (cut out of `fdi.api.schemas`), and the
Evidence package views of `/api/v1/retrieval` and `/api/v1/evidence` (cut out of
the v1 router, where they were inline). Restructure Task 14; bodies verbatim.
"""

from typing import Literal

from pydantic import BaseModel

from fdi.modules.documents.domain.ontology import CanonicalConcept


class SearchRequest(BaseModel):
    query: str
    k: int = 5


class SearchResultView(BaseModel):
    id: str
    score: float
    metadata: dict[str, object]


class SearchResultsView(BaseModel):
    results: list[SearchResultView]


class TableGridBody(BaseModel):
    n_rows: int
    n_cols: int
    header_row_count: int
    column_headers: list[str]
    grid: list[list[str]]


class TableView(BaseModel):
    table_index: int
    row_count: int
    column_count: int
    stitched: bool = False
    grid: TableGridBody


class TablesView(BaseModel):
    doc_id: str
    tables: list[TableView]


class ConceptValueView(BaseModel):
    column_header: str
    raw: str
    value: float | None


class ConceptRowView(BaseModel):
    table_index: int
    row_label: str
    values: list[ConceptValueView]


class ConceptLookupView(BaseModel):
    doc_id: str
    concept: str
    rows: list[ConceptRowView]


class VectorSearchFilters(BaseModel):
    section_type: str | None = None
    doc_key: str | None = None
    version: int | None = None


class VectorSearchRequest(BaseModel):
    query: str
    k: int = 5
    filters: VectorSearchFilters | None = None


class VectorSearchResultView(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    chunk_id: str
    heading: str | None
    page: int | None
    section_type: str | None
    text: str
    score: float


class VectorSearchResultsView(BaseModel):
    results: list[VectorSearchResultView]


class IndexFtsView(BaseModel):
    doc_id: str
    chunks_indexed: int


class KeywordSearchRequest(BaseModel):
    query: str
    k: int = 5
    section_type: str | None = None
    doc_key: str | None = None
    version: int | None = None


class KeywordHitView(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    chunk_id: str
    heading: str | None
    page: int | None
    section_type: str | None
    text: str
    score: float


class KeywordSearchResultsView(BaseModel):
    results: list[KeywordHitView]


class HybridSearchFilters(BaseModel):
    section_type: str | None = None
    doc_key: str | None = None
    version: int | None = None


class HybridSearchRequest(BaseModel):
    query: str
    k: int = 5
    filters: HybridSearchFilters | None = None


class HybridSearchResultView(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    chunk_id: str
    heading: str | None
    page: int | None
    section_type: str | None
    text: str
    score: float


class HybridSearchResultsView(BaseModel):
    results: list[HybridSearchResultView]


class GraphCitationView(BaseModel):
    doc_id: str | None
    doc_key: str | None
    version: int | None
    heading: str | None
    page: int | None
    bounding_regions: list[dict[str, object]] | None


class GraphNodeView(BaseModel):
    id: str
    type: str
    label: str
    doc_id: str | None = None
    citation: GraphCitationView


class GraphParagraphView(BaseModel):
    id: str
    type: str
    label: str
    citation: GraphCitationView


class GraphSectionView(BaseModel):
    id: str
    type: str
    label: str
    citation: GraphCitationView
    paragraphs: list[GraphParagraphView]


class GraphNeighborsRequest(BaseModel):
    node_id: str


class GraphNeighborView(BaseModel):
    node: GraphNodeView
    relationship: str
    direction: str


class GraphNeighborsView(BaseModel):
    schema_version: int
    node_id: str
    neighbors: list[GraphNeighborView]


class DocumentStructureView(BaseModel):
    schema_version: int
    doc_id: str
    document: GraphNodeView | None
    sections: list[GraphSectionView]


class ReadingOrderView(BaseModel):
    schema_version: int
    doc_id: str
    sections: list[GraphNodeView]


class EntityTimelineQualityView(BaseModel):
    ok: bool
    error_count: int
    warning_count: int


class EntityTimelineEntryView(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    section_count: int
    concept_count: int
    quality_ok: bool
    concepts: list[str]
    quality: EntityTimelineQualityView


class EntityTimelineView(BaseModel):
    schema_version: int
    doc_key: str
    member_count: int
    timeline: list[EntityTimelineEntryView]
    concepts: list[str]
    concept_presence: dict[str, list[int | str]]


class ConceptComparisonValueView(BaseModel):
    column_header: str
    raw: str
    value: float | None


class ConceptComparisonRowView(BaseModel):
    table_index: int
    row_label: str
    values: list[ConceptComparisonValueView]


class ConceptComparisonVersionView(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    status: str
    rows: list[ConceptComparisonRowView]


class ConceptCompareRequest(BaseModel):
    doc_key: str
    concept: CanonicalConcept


class ConceptComparisonView(BaseModel):
    schema_version: int
    doc_key: str
    concept: str
    versions: list[ConceptComparisonVersionView]


class EvidenceOut(BaseModel):
    evidence_id: str
    kind: str
    doc_id: str
    doc_key: str | None
    version: int | None
    company_id: str | None
    fiscal_year: str | None
    page: int | None
    section: str | None
    section_type: str | None
    basis: str | None
    content: str
    table_index: int | None
    cell_refs: list[str]
    links: list[str]
    bounding_regions: list[dict[str, object]]
    value: float | None
    retrieval_path: str | None
    retrieval_paths: list[str]
    score: float | None


class ReportOutcomeOut(BaseModel):
    doc_id: str
    doc_key: str | None
    version: int | None
    company_id: str | None
    fiscal_year: str | None
    status: Literal["matched", "no_match", "not_processed"]
    evidence_count: int


class PathOutcomeOut(BaseModel):
    path: str
    status: Literal["ok", "degraded", "skipped"]
    reason: str | None
    evidence_count: int


class FiscalYearGroupOut(BaseModel):
    fiscal_year: str | None
    reports: list[ReportOutcomeOut]
    evidence_ids: list[str]


class EvidencePackageOut(BaseModel):
    evidence: list[EvidenceOut]
    reports: list[ReportOutcomeOut]
    paths: list[PathOutcomeOut]
    by_fiscal_year: list[FiscalYearGroupOut] | None


class InspectedEvidenceOut(BaseModel):
    evidence: EvidenceOut
    context: dict[str, object]
