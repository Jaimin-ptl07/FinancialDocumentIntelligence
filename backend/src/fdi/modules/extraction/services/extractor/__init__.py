"""The extractor's orchestrator + ExtractorClient seam (design spec sec
3.2): extract_unit pools context ONCE per Retrieval Unit via the Retrieval
service's hybrid path (S4; fdi.modules.retrieval.services.unified) ALONE, basis-
filtered inside the vector store (dense BGE + Milvus BM25, RRF-fused -- table content already
reaches this pool as chunks, since build_chunks emits one table CARD
(`t{i}`) per canonicalized table alongside `s{i}` section chunks and
EmbeddingStage embeds all of them; a separate get_tables table-blob
injection was measured to flood the rerank with same-scored whole-table
renders and HURT top-20 recall, 78.8% -> 88.1% once removed -- see
docs/architecture/2026-07-19-ingestion-audit-and-improvement-plan.md),
scopes the pool with fdi.modules.extraction.domain.extractor's `filter_candidates` (drops
whole-table chunks for units with no numeric/list field) plus TR-1 P4b's
own `_filter_by_basis` (drops candidates whose basis is the OPPOSITE of the
unit's `basis_preference` -- replacing the old single-cutoff "drop
candidates at/after the Consolidated-section boundary" filter with a
labeled-region model that also handles reverse-ordered and standalone-only
filings; see docs/superpowers/specs/2026-07-22-table-representation-
design.md sec 6.2), reranks with an adaptive top_k (unit_top_k -- bigger
units get a bigger pool so no field is starved), renders each ranked TABLE
CARD's grid to markdown (TR-1 P3-wire's `_render_table_candidate` -- a
section-chunk candidate is untouched), prompts the client with the unit's
fields batched into as few calls as `CallLimits` allow, then again for the ones
a reply left out (schema v3.1's "Retrieve-once, extract-many"; #184), and
assembles one output_contract record per field.
extract_document groups fields into Retrieval Units (group_fields_by_unit)
and runs one retrieval per unit and its LLM calls, then restores the caller's
field order -- NOT one call per field, the pre-batching behaviour.
ExtractorClient.extract(*, system, user, meta) -> Mapping is SYNCHRONOUS,
mirroring fdi.modules.agents.ports.AgentClient.complete exactly; the engine
calls it in a thread (`prompting.call_client`).
AzureOpenAIExtractorClient (fdi.modules.extraction.infrastructure.azure_extractor, does
I/O) structurally satisfies this protocol without importing it: the adapter never
names the port. FakeExtractorClient lives here for tests: no live Azure OpenAI
call anywhere in the default suite. extract_field (single-field pooling/
prompting) is preserved unchanged for callers that hold one FieldSpec; it is
NOT routed through extract_unit, and is neither basis-filtered nor
table-rendered.

Never raises (decision 10): extract_unit guards every I/O step (hybrid_
search, client.extract) individually, so one UNIT's failure degrades that
unit's fields to well-formed null records, never the whole document's batch
-- extract_field does the same at field granularity for its own callers.
The basis/render helpers below are pure guarded-total functions (never
raise on any input shape), matching the pure `domain` posture even though
they live in this service module (they read the two artifacts extract_document
already fetched, not fresh I/O of their own).

ExtractContext carries doc_id AND doc_key AND version (resolved ONCE by the
caller -- the /extract/document route, which already looks the document up
by doc_key to 404 on an unknown one) rather than just doc_id. hybrid_search's
`filters` are doc_key/version-keyed, not doc_id-keyed; carrying all three on
the context lets extract_field scope hybrid_search to THIS document/version
directly, with no per-field `DocumentRepository.get` lookup inside the loop
-- avoiding an O(fields) redundant single-row lookup per document that
resolving only doc_id would require.

The module is a package, split along its sections with every body
verbatim: `prompting` (the client seam, ExtractContext, the pinned call and its
billing), `batching` (one Retrieval Unit's pool, filters, render and calls,
and the per-document artifacts it reads) and `orchestrator` (`extract_fields`,
`extract_document`, and the `extract` / `factsheet` jobs). Nothing is
re-exported here; import from the submodule that holds a name."""
