# Modular-monolith path map (old -> new)

> **Historical record (frozen 2026-12-09).** This is where every pre-restructure
> file went in the modular-monolith restructure (ADR-0027). It was generated
> from `backend/tools/restructure/pathmap.toml` by `pathmap_doc.py`; both, and
> the rest of that move tool, were deleted when the restructure finished, so
> this file is no longer regenerated and is not edited. Entries that say
> "Task N" refer to the restructure plan's tasks. For the layout as it is now,
> read [modular-monolith.md](modular-monolith.md).

> **Moved after the freeze.** The final review's fix wave moved four entries
> below once more:
> `fdi.modules.identity.routers.auth` -> `fdi.modules.identity.router`;
> `fdi.modules.llmops.services.registry.*` -> `fdi.modules.llmops.services.*`;
> `fdi.modules.extraction.services.values` -> `fdi.modules.extraction.services.views`;
> `fdi.shared.facts` -> `fdi.modules.documents.domain.run_facts`.

Design: `docs/superpowers/specs/2026-12-08-backend-modular-monolith-design.md`
(its appendix "Measured module order" gives the order and every deviation
from the spec's map, with its reason).

## Moved by the tool (238 files)

| Old module | New module | Old file |
|---|---|---|
| `fdi.core.hashing` | `fdi.shared.hashing` | `src/fdi/core/hashing.py` |
| `fdi.core.serialization` | `fdi.shared.serialization` | `src/fdi/core/serialization.py` |
| `fdi.core.numbers` | `fdi.shared.numbers` | `src/fdi/core/numbers.py` |
| `fdi.core.quantity` | `fdi.shared.quantity` | `src/fdi/core/quantity.py` |
| `fdi.core.reporting_unit` | `fdi.shared.reporting_unit` | `src/fdi/core/reporting_unit.py` |
| `fdi.core.facts` | `fdi.shared.facts` | `src/fdi/core/facts.py` |
| `fdi.core.llm_call` | `fdi.shared.llm.call` | `src/fdi/core/llm_call.py` |
| `fdi.core.pricing` | `fdi.shared.llm.pricing` | `src/fdi/core/pricing.py` |
| `fdi.pipeline.usage` | `fdi.shared.llm.usage` | `src/fdi/pipeline/usage.py` |
| `fdi.platform.db.engine` | `fdi.infrastructure.db.engine` | `src/fdi/platform/db/engine.py` |
| `fdi.platform.db.listener` | `fdi.infrastructure.db.listener` | `src/fdi/platform/db/listener.py` |
| `fdi.platform.storage.artifact_store` | `fdi.infrastructure.storage.artifact_store` | `src/fdi/platform/storage/artifact_store.py` |
| `fdi.platform.broker.health` | `fdi.infrastructure.broker.health` | `src/fdi/platform/broker/health.py` |
| `fdi.platform.model_policy` | `fdi.infrastructure.llm.model_policy` | `src/fdi/platform/model_policy.py` |
| `fdi.platform.ocr` | `fdi.infrastructure.ocr.azure` | `src/fdi/platform/ocr.py` |
| `fdi.platform.embeddings` | `fdi.infrastructure.embeddings.bge` | `src/fdi/platform/embeddings.py` |
| `fdi.platform.obs.tracing` | `fdi.observability.tracing` | `src/fdi/platform/obs/tracing.py` |
| `fdi.platform.obs.sentry` | `fdi.observability.sentry` | `src/fdi/platform/obs/sentry.py` |
| `fdi.platform.obs.langfuse` | `fdi.observability.langfuse` | `src/fdi/platform/obs/langfuse.py` |
| `fdi.platform.obs.request` | `fdi.observability.correlation` | `src/fdi/platform/obs/request.py` |
| `fdi.platform.config` | `fdi.core.config` | `src/fdi/platform/config.py` |
| `fdi.platform.security` | `fdi.core.security` | `src/fdi/platform/security.py` |
| `fdi.platform.obs.logging` | `fdi.core.logging` | `src/fdi/platform/obs/logging.py` |
| `fdi.api.app` | `fdi.main` | `src/fdi/api/app.py` |
| `fdi.api.v1.openapi` | `fdi.api.openapi` | `src/fdi/api/v1/openapi.py` |
| `fdi.workers.mirror_cli` | `fdi.cli.mirror` | `src/fdi/workers/mirror_cli.py` |
| `fdi.platform.admin_cli` | `fdi.cli.admin` | `src/fdi/platform/admin_cli.py` |
| `fdi.workers.audit_cli` | `fdi.cli.audit` | `src/fdi/workers/audit_cli.py` |
| `fdi.workers.companies_cli` | `fdi.cli.companies` | `src/fdi/workers/companies_cli.py` |
| `fdi.workers.facts_cli` | `fdi.cli.facts` | `src/fdi/workers/facts_cli.py` |
| `fdi.workers.schemas_cli` | `fdi.cli.schemas` | `src/fdi/workers/schemas_cli.py` |
| `fdi.workers.agent_cli` | `fdi.cli.agent` | `src/fdi/workers/agent_cli.py` |
| `fdi.workers.retrieval_cli` | `fdi.cli.retrieval` | `src/fdi/workers/retrieval_cli.py` |
| `fdi.workers.graph_cli` | `fdi.cli.retrieval_graph` | `src/fdi/workers/graph_cli.py` |
| `fdi.api.auth` | `fdi.modules.identity.routers.auth` | `src/fdi/api/auth.py` |
| `fdi.api.auth_gate` | `fdi.modules.identity.dependencies` | `src/fdi/api/auth_gate.py` |
| `fdi.core.audit` | `fdi.modules.audit.domain.events` | `src/fdi/core/audit.py` |
| `fdi.pipeline.audit` | `fdi.modules.audit.repositories.log` | `src/fdi/pipeline/audit.py` |
| `fdi.platform.db.audit_repository` | `fdi.modules.audit.repositories.events` | `src/fdi/platform/db/audit_repository.py` |
| `fdi.api.audit` | `fdi.modules.audit.dependencies` | `src/fdi/api/audit.py` |
| `fdi.api.v1.audit_events` | `fdi.modules.audit.router` | `src/fdi/api/v1/audit_events.py` |
| `fdi.pipeline.spend` | `fdi.modules.usage.service` | `src/fdi/pipeline/spend.py` |
| `fdi.platform.ratelimit` | `fdi.modules.usage.infrastructure.redis_counters` | `src/fdi/platform/ratelimit.py` |
| `fdi.platform.db.usage_cost` | `fdi.modules.usage.repository` | `src/fdi/platform/db/usage_cost.py` |
| `fdi.api.v1.usage` | `fdi.modules.usage.router` | `src/fdi/api/v1/usage.py` |
| `fdi.api.usage_deps` | `fdi.modules.usage.dependencies` | `src/fdi/api/usage_deps.py` |
| `fdi.core.llm_gate` | `fdi.modules.llmops.domain.gate` | `src/fdi/core/llm_gate.py` |
| `fdi.core.model_prices` | `fdi.modules.llmops.domain.model_prices` | `src/fdi/core/model_prices.py` |
| `fdi.core.run_quality` | `fdi.modules.llmops.domain.run_quality` | `src/fdi/core/run_quality.py` |
| `fdi.pipeline.llm_registry` | `fdi.modules.llmops.services.registry.resolver` | `src/fdi/pipeline/llm_registry.py` |
| `fdi.pipeline.llm_ports` | `fdi.modules.llmops.ports` | `src/fdi/pipeline/llm_ports.py` |
| `fdi.platform.db.llm_registry_repository` | `fdi.modules.llmops.repository` | `src/fdi/platform/db/llm_registry_repository.py` |
| `fdi.api.v1.llm_registry` | `fdi.modules.llmops.router` | `src/fdi/api/v1/llm_registry.py` |
| `fdi.api.llmops_deps` | `fdi.modules.llmops.dependencies` | `src/fdi/api/llmops_deps.py` |
| `fdi.core.ocr_schema` | `fdi.modules.documents.domain.ocr_schema` | `src/fdi/core/ocr_schema.py` |
| `fdi.core.ast` | `fdi.modules.documents.domain.ast` | `src/fdi/core/ast.py` |
| `fdi.core.structure` | `fdi.modules.documents.domain.structure` | `src/fdi/core/structure.py` |
| `fdi.core.table_grid` | `fdi.modules.documents.domain.table_grid` | `src/fdi/core/table_grid.py` |
| `fdi.core.table_render` | `fdi.modules.documents.domain.table_render` | `src/fdi/core/table_render.py` |
| `fdi.core.tables` | `fdi.modules.documents.domain.tables` | `src/fdi/core/tables.py` |
| `fdi.core.semantic` | `fdi.modules.documents.domain.semantic` | `src/fdi/core/semantic.py` |
| `fdi.core.quality` | `fdi.modules.documents.domain.quality` | `src/fdi/core/quality.py` |
| `fdi.core.provenance` | `fdi.modules.documents.domain.provenance` | `src/fdi/core/provenance.py` |
| `fdi.core.links` | `fdi.modules.documents.domain.links` | `src/fdi/core/links.py` |
| `fdi.core.knowledge` | `fdi.modules.documents.domain.knowledge` | `src/fdi/core/knowledge.py` |
| `fdi.core.basis` | `fdi.modules.documents.domain.basis` | `src/fdi/core/basis.py` |
| `fdi.core.graph` | `fdi.modules.documents.domain.graph` | `src/fdi/core/graph.py` |
| `fdi.core.ontology` | `fdi.modules.documents.domain.ontology` | `src/fdi/core/ontology.py` |
| `fdi.core.concept_values` | `fdi.modules.documents.domain.concept_values` | `src/fdi/core/concept_values.py` |
| `fdi.core.schema` | `fdi.modules.documents.domain.schema` | `src/fdi/core/schema.py` |
| `fdi.core.unified` | `fdi.modules.documents.domain.unified` | `src/fdi/core/unified.py` |
| `fdi.pipeline.intake` | `fdi.modules.documents.services.intake` | `src/fdi/pipeline/intake.py` |
| `fdi.pipeline.artifacts` | `fdi.modules.documents.services.artifacts` | `src/fdi/pipeline/artifacts.py` |
| `fdi.api.documents_deps` | `fdi.modules.documents.dependencies` | `src/fdi/api/documents_deps.py` |
| `fdi.pipeline.keys` | `fdi.modules.documents.domain.keys` | `src/fdi/pipeline/keys.py` |
| `fdi.pipeline.ocr` | `fdi.modules.documents.ports.ocr` | `src/fdi/pipeline/ocr.py` |
| `fdi.pipeline.semantic` | `fdi.modules.documents.ports.semantic` | `src/fdi/pipeline/semantic.py` |
| `fdi.platform.semantic` | `fdi.modules.documents.infrastructure.azure_semantic` | `src/fdi/platform/semantic.py` |
| `fdi.pipeline.stage` | `fdi.modules.documents.pipeline.stage` | `src/fdi/pipeline/stage.py` |
| `fdi.pipeline.run` | `fdi.modules.documents.pipeline.run` | `src/fdi/pipeline/run.py` |
| `fdi.pipeline.registry` | `fdi.modules.documents.pipeline.registry` | `src/fdi/pipeline/registry.py` |
| `fdi.pipeline.resolver` | `fdi.modules.documents.pipeline.resolver` | `src/fdi/pipeline/resolver.py` |
| `fdi.pipeline.stages.ocr` | `fdi.modules.documents.stages.ocr` | `src/fdi/pipeline/stages/ocr.py` |
| `fdi.pipeline.stages.normalize` | `fdi.modules.documents.stages.normalize` | `src/fdi/pipeline/stages/normalize.py` |
| `fdi.pipeline.stages.structure` | `fdi.modules.documents.stages.structure` | `src/fdi/pipeline/stages/structure.py` |
| `fdi.pipeline.stages.ast` | `fdi.modules.documents.stages.ast` | `src/fdi/pipeline/stages/ast.py` |
| `fdi.pipeline.stages.semantic` | `fdi.modules.documents.stages.semantic` | `src/fdi/pipeline/stages/semantic.py` |
| `fdi.pipeline.stages.quality` | `fdi.modules.documents.stages.quality` | `src/fdi/pipeline/stages/quality.py` |
| `fdi.pipeline.stages.provenance` | `fdi.modules.documents.stages.provenance` | `src/fdi/pipeline/stages/provenance.py` |
| `fdi.pipeline.stages.linking` | `fdi.modules.documents.stages.linking` | `src/fdi/pipeline/stages/linking.py` |
| `fdi.pipeline.stages.knowledge` | `fdi.modules.documents.stages.knowledge` | `src/fdi/pipeline/stages/knowledge.py` |
| `fdi.pipeline.stages.ontology` | `fdi.modules.documents.stages.ontology` | `src/fdi/pipeline/stages/ontology.py` |
| `fdi.pipeline.stages.basis` | `fdi.modules.documents.stages.basis` | `src/fdi/pipeline/stages/basis.py` |
| `fdi.pipeline.stages.graph` | `fdi.modules.documents.stages.graph` | `src/fdi/pipeline/stages/graph.py` |
| `fdi.pipeline.stages.ping` | `fdi.modules.documents.stages.ping` | `src/fdi/pipeline/stages/ping.py` |
| `fdi.core.issuer` | `fdi.modules.companies.domain.issuer` | `src/fdi/core/issuer.py` |
| `fdi.core.company_names` | `fdi.modules.companies.domain.names` | `src/fdi/core/company_names.py` |
| `fdi.core.crossdoc` | `fdi.modules.companies.domain.crossdoc` | `src/fdi/core/crossdoc.py` |
| `fdi.pipeline.companies` | `fdi.modules.companies.services.registry` | `src/fdi/pipeline/companies.py` |
| `fdi.pipeline.filings` | `fdi.modules.companies.services.filings` | `src/fdi/pipeline/filings.py` |
| `fdi.pipeline.crossdoc` | `fdi.modules.companies.services.crossdoc` | `src/fdi/pipeline/crossdoc.py` |
| `fdi.pipeline.stages.issuer` | `fdi.modules.companies.stages.issuer` | `src/fdi/pipeline/stages/issuer.py` |
| `fdi.api.v1.companies` | `fdi.modules.companies.routers.companies` | `src/fdi/api/v1/companies.py` |
| `fdi.pipeline.workspaces` | `fdi.modules.companies.services.workspaces` | `src/fdi/pipeline/workspaces.py` |
| `fdi.platform.db.workspace_repository` | `fdi.modules.companies.repositories.workspaces` | `src/fdi/platform/db/workspace_repository.py` |
| `fdi.api.v1.workspaces` | `fdi.modules.companies.routers.workspaces` | `src/fdi/api/v1/workspaces.py` |
| `fdi.api.companies_deps` | `fdi.modules.companies.dependencies` | `src/fdi/api/companies_deps.py` |
| `fdi.core.fog` | `fdi.modules.facts.domain.fog.objects` | `src/fdi/core/fog.py` |
| `fdi.core.fog_build` | `fdi.modules.facts.domain.fog.build` | `src/fdi/core/fog_build.py` |
| `fdi.core.fog_mapping` | `fdi.modules.facts.domain.fog.mapping` | `src/fdi/core/fog_mapping.py` |
| `fdi.core.fog_reason` | `fdi.modules.facts.domain.fog.reason` | `src/fdi/core/fog_reason.py` |
| `fdi.core.mapping` | `fdi.modules.facts.domain.fog.line_mapping` | `src/fdi/core/mapping.py` |
| `fdi.core.memory` | `fdi.modules.facts.domain.fog.memory` | `src/fdi/core/memory.py` |
| `fdi.core.concepts` | `fdi.modules.facts.domain.fog.concepts` | `src/fdi/core/concepts.py` |
| `fdi.core.notes` | `fdi.modules.facts.domain.fog.notes` | `src/fdi/core/notes.py` |
| `fdi.core.note_plan` | `fdi.modules.facts.domain.fog.note_plan` | `src/fdi/core/note_plan.py` |
| `fdi.core.statements` | `fdi.modules.facts.domain.fog.statements` | `src/fdi/core/statements.py` |
| `fdi.core.formula` | `fdi.modules.facts.domain.fog.formula` (deleted in #62) | `src/fdi/core/formula.py` |
| `fdi.core.compose` | `fdi.modules.facts.domain.fog.compose` | `src/fdi/core/compose.py` |
| `fdi.core.financial_facts` | `fdi.modules.facts.domain.financial_facts` | `src/fdi/core/financial_facts.py` |
| `fdi.core.fact_projection` | `fdi.modules.facts.domain.projection` | `src/fdi/core/fact_projection.py` |
| `fdi.core.derivation` | `fdi.modules.facts.domain.derivation` (deleted in #62) | `src/fdi/core/derivation.py` |
| `fdi.core.validation` | `fdi.modules.facts.domain.validation` | `src/fdi/core/validation.py` |
| `fdi.core.confidence` | `fdi.modules.facts.domain.confidence` | `src/fdi/core/confidence.py` |
| `fdi.core.coverage` | `fdi.modules.facts.domain.coverage` | `src/fdi/core/coverage.py` |
| `fdi.core.factsheet` | `fdi.modules.facts.domain.factsheet` | `src/fdi/core/factsheet.py` |
| `fdi.core.xbrl` | `fdi.modules.facts.domain.xbrl` (deleted in #62) | `src/fdi/core/xbrl.py` |
| `fdi.core.ratios` | `fdi.modules.facts.domain.ratios` (deleted in #62) | `src/fdi/core/ratios.py` |
| `fdi.core.taxonomy` | `fdi.modules.facts.domain.taxonomy` | `src/fdi/core/taxonomy.py` |
| `fdi.core.calculation` | `fdi.modules.facts.domain.calculation` | `src/fdi/core/calculation.py` |
| `fdi.core.comparison` | `fdi.modules.facts.domain.comparison` | `src/fdi/core/comparison.py` |
| `fdi.core.evidence` | `fdi.modules.facts.domain.evidence` | `src/fdi/core/evidence.py` |
| `fdi.pipeline.financial_facts` | `fdi.modules.facts.service` | `src/fdi/pipeline/financial_facts.py` |
| `fdi.platform.db.facts_repository` | `fdi.modules.facts.repository` | `src/fdi/platform/db/facts_repository.py` |
| `fdi.pipeline.stages.fog_mapping` | `fdi.modules.facts.stages.fog_mapping` | `src/fdi/pipeline/stages/fog_mapping.py` |
| `fdi.pipeline.stages.fog_objects` | `fdi.modules.facts.stages.fog_objects` | `src/fdi/pipeline/stages/fog_objects.py` |
| `fdi.pipeline.stages.fog_reason` | `fdi.modules.facts.stages.fog_reason` | `src/fdi/pipeline/stages/fog_reason.py` |
| `fdi.pipeline.stages.note_index` | `fdi.modules.facts.stages.note_index` | `src/fdi/pipeline/stages/note_index.py` |
| `fdi.pipeline.stages.statement_index` | `fdi.modules.facts.stages.statement_index` | `src/fdi/pipeline/stages/statement_index.py` |
| `fdi.api.v1.financial` | `fdi.modules.facts.router` | `src/fdi/api/v1/financial.py` |
| `fdi.core.extraction_schema` | `fdi.modules.extraction.domain.schema` | `src/fdi/core/extraction_schema.py` |
| `fdi.core.extractor` | `fdi.modules.extraction.domain.extractor` | `src/fdi/core/extractor.py` |
| `fdi.core.extracted_values` | `fdi.modules.extraction.domain.values` | `src/fdi/core/extracted_values.py` |
| `fdi.core.extraction_plan` | `fdi.modules.extraction.domain.plan` | `src/fdi/core/extraction_plan.py` |
| `fdi.core.extraction_compare` | `fdi.modules.extraction.domain.compare` | `src/fdi/core/extraction_compare.py` |
| `fdi.core.schema_builder` | `fdi.modules.extraction.domain.schema_builder` | `src/fdi/core/schema_builder.py` |
| `fdi.pipeline.extractor` | `fdi.modules.extraction.services.extractor` | `src/fdi/pipeline/extractor.py` |
| `fdi.pipeline.extraction_runs` | `fdi.modules.extraction.services.runs` | `src/fdi/pipeline/extraction_runs.py` |
| `fdi.pipeline.extraction_schemas` | `fdi.modules.extraction.services.schemas` | `src/fdi/pipeline/extraction_schemas.py` |
| `fdi.pipeline.schema_store` | `fdi.modules.extraction.services.schema_store` | `src/fdi/pipeline/schema_store.py` |
| `fdi.platform.db.extraction_repository` | `fdi.modules.extraction.repository` | `src/fdi/platform/db/extraction_repository.py` |
| `fdi.platform.extractor` | `fdi.modules.extraction.infrastructure.azure_extractor` | `src/fdi/platform/extractor.py` |
| `fdi.api.v1.extraction_schemas` | `fdi.modules.extraction.routers.schemas` | `src/fdi/api/v1/extraction_schemas.py` |
| `fdi.api.v1.extractions` | `fdi.modules.extraction.routers.extractions` | `src/fdi/api/v1/extractions.py` |
| `fdi.api.extraction_deps` | `fdi.modules.extraction.dependencies` | `src/fdi/api/extraction_deps.py` |
| `fdi.core.retrieval` | `fdi.modules.retrieval.domain.chunks` | `src/fdi/core/retrieval.py` |
| `fdi.core.evidence_context` | `fdi.modules.retrieval.domain.evidence_context` | `src/fdi/core/evidence_context.py` |
| `fdi.pipeline.retrieval` | `fdi.modules.retrieval.services.search` | `src/fdi/pipeline/retrieval.py` |
| `fdi.pipeline.retrieval_service` | `fdi.modules.retrieval.services.unified` | `src/fdi/pipeline/retrieval_service.py` |
| `fdi.pipeline.graphquery` | `fdi.modules.retrieval.services.graphquery` | `src/fdi/pipeline/graphquery.py` |
| `fdi.pipeline.tables` | `fdi.modules.retrieval.services.tables` | `src/fdi/pipeline/tables.py` |
| `fdi.core.entities` | `fdi.modules.retrieval.domain.entities` | `src/fdi/core/entities.py` |
| `fdi.pipeline.entities` | `fdi.modules.retrieval.services.entities` | `src/fdi/pipeline/entities.py` |
| `fdi.pipeline.graphstore` | `fdi.modules.retrieval.ports.graph` | `src/fdi/pipeline/graphstore.py` |
| `fdi.pipeline.vectorstore` | `fdi.modules.retrieval.ports.vector` | `src/fdi/pipeline/vectorstore.py` |
| `fdi.pipeline.vector_erase` | `fdi.modules.retrieval.services.erase` | `src/fdi/pipeline/vector_erase.py` |
| `fdi.pipeline.embeddings` | `fdi.modules.retrieval.ports.embeddings` | `src/fdi/pipeline/embeddings.py` |
| `fdi.platform.vectorstore` | `fdi.modules.retrieval.infrastructure.milvus` | `src/fdi/platform/vectorstore.py` |
| `fdi.platform.graphstore` | `fdi.modules.retrieval.infrastructure.postgres_graph` | `src/fdi/platform/graphstore.py` |
| `fdi.pipeline.stages.chunks` | `fdi.modules.retrieval.stages.chunks` | `src/fdi/pipeline/stages/chunks.py` |
| `fdi.pipeline.stages.index` | `fdi.modules.retrieval.stages.index` | `src/fdi/pipeline/stages/index.py` |
| `fdi.pipeline.stages.graphload` | `fdi.modules.retrieval.stages.graphload` | `src/fdi/pipeline/stages/graphload.py` |
| `fdi.pipeline.stages.embedding` | `fdi.modules.retrieval.stages.embedding` | `src/fdi/pipeline/stages/embedding.py` |
| `fdi.api.v1.retrieval` | `fdi.modules.retrieval.router` | `src/fdi/api/v1/retrieval.py` |
| `fdi.api.retrieval_deps` | `fdi.modules.retrieval.dependencies` | `src/fdi/api/retrieval_deps.py` |
| `fdi.pipeline.jobs` | `fdi.modules.jobs.service` | `src/fdi/pipeline/jobs.py` |
| `fdi.pipeline.dispatch` | `fdi.modules.jobs.dispatch` | `src/fdi/pipeline/dispatch.py` |
| `fdi.pipeline.outbox` | `fdi.modules.jobs.outbox` | `src/fdi/pipeline/outbox.py` |
| `fdi.pipeline.leases` | `fdi.modules.jobs.leases` | `src/fdi/pipeline/leases.py` |
| `fdi.api.job_submit` | `fdi.modules.jobs.submission` | `src/fdi/api/job_submit.py` |
| `fdi.api.limits` | `fdi.modules.jobs.limits` | `src/fdi/api/limits.py` |
| `fdi.platform.db.job_repository` | `fdi.modules.jobs.repository` | `src/fdi/platform/db/job_repository.py` |
| `fdi.api.jobs_deps` | `fdi.modules.jobs.dependencies` | `src/fdi/api/jobs_deps.py` |
| `fdi.core.agent` | `fdi.modules.agents.domain.responses` | `src/fdi/core/agent.py` |
| `fdi.core.agent_plan` | `fdi.modules.agents.domain.plan` | `src/fdi/core/agent_plan.py` |
| `fdi.core.agent_runtime` | `fdi.modules.agents.domain.runtime` | `src/fdi/core/agent_runtime.py` |
| `fdi.core.claims` | `fdi.modules.agents.domain.claims` | `src/fdi/core/claims.py` |
| `fdi.core.answer_policy` | `fdi.modules.agents.domain.answer_policy` | `src/fdi/core/answer_policy.py` |
| `fdi.core.research_chat` | `fdi.modules.agents.domain.conversations` | `src/fdi/core/research_chat.py` |
| `fdi.pipeline.agent` | `fdi.modules.agents.ports` | `src/fdi/pipeline/agent.py` |
| `fdi.platform.agent` | `fdi.modules.agents.infrastructure.azure_agent` | `src/fdi/platform/agent.py` |
| `fdi.platform.checkpoint` | `fdi.modules.agents.infrastructure.checkpointer` | `src/fdi/platform/checkpoint.py` |
| `fdi.platform.db.notify` | `fdi.modules.agents.infrastructure.notify` | `src/fdi/platform/db/notify.py` |
| `fdi.platform.obs.langfuse_api` | `fdi.modules.agents.infrastructure.langfuse_api` | `src/fdi/platform/obs/langfuse_api.py` |
| `fdi.pipeline.agent_runs` | `fdi.modules.agents.runtime.runs` | `src/fdi/pipeline/agent_runs.py` |
| `fdi.pipeline.agent_toolbox` | `fdi.modules.agents.runtime.toolbox` | `src/fdi/pipeline/agent_toolbox.py` |
| `fdi.pipeline.agent_ops` | `fdi.modules.agents.runtime.ops` | `src/fdi/pipeline/agent_ops.py` |
| `fdi.pipeline.ask` | `fdi.modules.agents.runtime.ask` | `src/fdi/pipeline/ask.py` |
| `fdi.pipeline.agent_tool_registry` | `fdi.modules.agents.tools.registry` | `src/fdi/pipeline/agent_tool_registry.py` |
| `fdi.pipeline.agent_tools` | `fdi.modules.agents.tools.retrieval` | `src/fdi/pipeline/agent_tools.py` |
| `fdi.pipeline.agent_tools_analytics` | `fdi.modules.agents.tools.analytics` | `src/fdi/pipeline/agent_tools_analytics.py` |
| `fdi.pipeline.agent_prompts` | `fdi.modules.agents.prompts` | `src/fdi/pipeline/agent_prompts.py` |
| `fdi.platform.db.agent_repository` | `fdi.modules.agents.repositories.runs` | `src/fdi/platform/db/agent_repository.py` |
| `fdi.platform.db.conversation_repository` | `fdi.modules.agents.repositories.conversations` | `src/fdi/platform/db/conversation_repository.py` |
| `fdi.api.v1.agent_runs` | `fdi.modules.agents.routers.runs` | `src/fdi/api/v1/agent_runs.py` |
| `fdi.api.v1.run_events` | `fdi.modules.agents.routers.events` | `src/fdi/api/v1/run_events.py` |
| `fdi.api.agents_deps` | `fdi.modules.agents.dependencies` | `src/fdi/api/agents_deps.py` |
| `fdi.core.research` | `fdi.modules.research.domain.findings` | `src/fdi/core/research.py` |
| `fdi.core.research_report` | `fdi.modules.research.domain.report` | `src/fdi/core/research_report.py` |
| `fdi.core.report_diff` | `fdi.modules.research.domain.report_diff` | `src/fdi/core/report_diff.py` |
| `fdi.pipeline.supervisor` | `fdi.modules.research.supervisor.graph` | `src/fdi/pipeline/supervisor.py` |
| `fdi.pipeline.verification` | `fdi.modules.research.supervisor.verification` | `src/fdi/pipeline/verification.py` |
| `fdi.pipeline.agent_graphs` | `fdi.modules.research.graphs` | `src/fdi/pipeline/agent_graphs.py` |
| `fdi.pipeline.agent_registry` | `fdi.modules.research.tools.specialists` | `src/fdi/pipeline/agent_registry.py` |
| `fdi.pipeline.agent_tools_extraction` | `fdi.modules.research.tools.extraction` | `src/fdi/pipeline/agent_tools_extraction.py` |
| `fdi.pipeline.research` | `fdi.modules.research.services.sessions` | `src/fdi/pipeline/research.py` |
| `fdi.pipeline.research_reports` | `fdi.modules.research.services.reports` | `src/fdi/pipeline/research_reports.py` |
| `fdi.pipeline.conversations` | `fdi.modules.research.services.conversations` | `src/fdi/pipeline/conversations.py` |
| `fdi.platform.db.research_repository` | `fdi.modules.research.repository` | `src/fdi/platform/db/research_repository.py` |
| `fdi.api.v1.research` | `fdi.modules.research.routers.research` | `src/fdi/api/v1/research.py` |
| `fdi.api.v1.reports` | `fdi.modules.research.routers.reports` | `src/fdi/api/v1/reports.py` |
| `fdi.api.v1.conversations` | `fdi.modules.research.routers.conversations` | `src/fdi/api/v1/conversations.py` |
| `fdi.core.benchmark` | `fdi.modules.evaluation.domain.benchmark` | `src/fdi/core/benchmark.py` |
| `fdi.core.answer_scoring` | `fdi.modules.evaluation.domain.answer_scoring` | `src/fdi/core/answer_scoring.py` |
| `fdi.core.ask_result` | `fdi.modules.evaluation.domain.ask_result` | `src/fdi/core/ask_result.py` |
| `fdi.core.judge` | `fdi.modules.evaluation.domain.judge` | `src/fdi/core/judge.py` |
| `fdi.core.scoring` | `fdi.modules.evaluation.domain.scoring` | `src/fdi/core/scoring.py` |
| `fdi.core.metrics` | `fdi.modules.evaluation.domain.metrics` | `src/fdi/core/metrics.py` |
| `fdi.core.eval_types` | `fdi.modules.evaluation.domain.types` | `src/fdi/core/eval_types.py` |
| `fdi.core.eval_cost` | `fdi.modules.evaluation.domain.cost` | `src/fdi/core/eval_cost.py` |
| `fdi.core.retrieval_scoring` | `fdi.modules.evaluation.domain.retrieval_scoring` | `src/fdi/core/retrieval_scoring.py` |
| `fdi.pipeline.candidates.uppercase` | `fdi.modules.evaluation.candidates.uppercase` | `src/fdi/pipeline/candidates/uppercase.py` |
| `fdi.pipeline.evaluation` | `fdi.modules.evaluation.services.runner` | `src/fdi/pipeline/evaluation.py` |
| `fdi.pipeline.eval_service` | `fdi.modules.evaluation.services.eval_run` | `src/fdi/pipeline/eval_service.py` |
| `fdi.pipeline.dataset_store` | `fdi.modules.evaluation.repositories.datasets` | `src/fdi/pipeline/dataset_store.py` |
| `fdi.pipeline.llm_eval` | `fdi.modules.evaluation.services.llm_eval` | `src/fdi/pipeline/llm_eval.py` |
| `fdi.api.v1.llm_registry_eval` | `fdi.modules.evaluation.routers.registry_eval` | `src/fdi/api/v1/llm_registry_eval.py` |
| `fdi.api.evaluation_deps` | `fdi.modules.evaluation.dependencies` | `src/fdi/api/evaluation_deps.py` |

## Split or moved by hand, and package markers (88 files)

| Old module | Where it goes |
|---|---|
| `fdi.platform.db.models` | Base -> fdi.infrastructure.db.base (Task 5); each module's ORM classes -> fdi.modules.<m>.models (module tasks; Task 10: StageStatus, Document, StageRun -> fdi.modules.documents.models; Task 11: Company, ReportLinkChange, CompanyIdentifier, CompanyChange, Workspace, WorkspaceCompany -> fdi.modules.companies.models; Task 12: ConceptRow, FinancialProjection, FinancialObservationRow, FinancialFactRow, FinancialValidationRow -> fdi.modules.facts.models; Task 14: GraphNodeRow, GraphEdgeRow -> fdi.modules.retrieval.models; Task 13: ExtractionSchema, ExtractionSchemaVersion, ExtractionField, ExtractionSchemaDraft, ExtractionRun, ExtractionRunReport, FieldRead, ValueReview, ExtractionRunItem and authoritative_read (a predicate over FieldRead/ExtractionRun/ExtractionRunItem, moved here in Task 22 for R3.5) -> fdi.modules.extraction.models; Task 16: AgentRunRow, AgentTaskRow, AgentEventRow, AgentApprovalRow, AgentToolInvocationRow, ConversationRow, ConversationMessageRow -> fdi.modules.agents.models; Task 17: ResearchSessionRow, ResearchFindingRow, EvidenceSnapshotRow, AnalyticsResultRow, ComparisonResultRow, ResearchReportRow, AgentWriteRow -> fdi.modules.research.models; Task 18: EvalRun, EvalCaseResult -> fdi.modules.evaluation.models. Nothing is left: the empty file is deleted in Task 19) |
| `fdi.platform.db.repository` | each module's repository classes -> fdi.modules.<m>.repository or repositories/ (module tasks); RegistryRepository.record_llm_usage -> usage (R3.3; done in Task 21: UsageRepository in db/usage_cost); Task 10: RegistryRepository (+ its usage-cost TypedDicts) -> fdi.modules.documents.repositories.registry, DocumentRepository (+ CorpusTotals) -> fdi.modules.documents.repositories.documents; Task 11: CompanyRepository (+ CompanySummaryRow) -> fdi.modules.companies.repositories.companies, its two UPDATEs of documents' rows (set_report_link, set_report_coverage) -> DocumentRepository, delegated to (R10.1); Task 18: EvalRepository -> fdi.modules.evaluation.repositories.eval_runs. Nothing is left: the empty file is deleted in Task 19 |
| `fdi.api.routes` | each module's handlers -> fdi.modules.<m>.router or routers/, included at their original position (module tasks). Task 15: `router` is split around /jobs -- head_router (/ping-job), then jobs' GET /jobs (fdi.modules.jobs.router), then fdi.api.routers.job_results, then `router`. Task 10: documents' routes leave in five routers of fdi.modules.documents.router -- ping_router (/ping-job, replacing head_router), jobs' GET /jobs, job_results, staleness_router, routes.eval_router (/eval, leaderboard), intake_router, routes.erase_router (DELETE /documents/{id}: companies' erase), documents' router (stage triggers/status, artifacts, costs, GET /jobs/{id}/usage (R15.3), file), routes.router (search .. analytics), costing_router (/costing). Task 11: routes.erase_router -> fdi.modules.companies.routers.erase (same position); routes.router is split around POST /entities/resolve -- routes.search_router (/search, /retrieve/vector), fdi.modules.companies.routers.entities (R11.2), then routes.router (/entities/{doc_key}/timeline .. analytics). Task 14: routes.search_router -> fdi.modules.retrieval.router.search_router (same position); routes.router is split -- fdi.modules.retrieval.router.rt_router (/entities/{doc_key}/timeline .. /documents/{doc_id}/graph/reading-order), routes.router (/ask .. /schema/validate), fdi.api.routers.analytics (/analytics, R15.1). Task 13: routes.router is split -- routes.router (/ask), fdi.modules.extraction.routers.schema_document (/extract/document, /factsheet/document, GET/PUT /schema, /schema/validate, with _require_indexed), then fdi.api.routers.analytics. Task 16: none -- POST /ask stays on routes.router: its body serves research's supervisor graph (SUPERVISOR_GRAPH), so Task 17 places it (research or app level, R15.1). Task 17: POST /ask -> fdi.modules.research.routers.ask (included where routes.router was; routes.router, then empty, is deleted -- what is left is public_router and eval_router). Task 18: routes.eval_router (/eval, /datasets/{name}/leaderboard) -> fdi.modules.evaluation.routers.evals (included where eval_router was); what is left is public_router (/health, /ready). Task 19: public_router (/health, /ready) -> fdi.api.routers.health; the include order -> fdi.api.router.include_routers; the file is deleted |
| `fdi.modules.research.models` | new in Task 17, cut out of fdi.platform.db.models: ResearchSessionRow, ResearchFindingRow, EvidenceSnapshotRow, AnalyticsResultRow, ComparisonResultRow, ResearchReportRow, AgentWriteRow (read by audit's repositories: Option 1) |
| `fdi.modules.research.schemas` | new in Task 17: the views of /api/v1/research and /research-reports (SessionIn .. ExportOut; ReportOut/ReportListOut keep `__module__ = fdi.api.v1.research`, R11.4), of /conversations (ConversationIn .. ConversationEventPageOut) and of /reports (CompanyLinkIn, FiscalYearIn), cut out of the three routers |
| `fdi.modules.research.presenters` | new in Task 17 (R11.5), cut out of the research and conversations routers: refused (the two routers' identical _refused), session_out, finding_out, snapshot_out, analytics_out, comparison_out, report_out, conversation_out, message_out (the routers' _-prefixed mappers) |
| `fdi.modules.research.routers.ask` | new in Task 17, cut out of fdi.api.routes: POST /ask (included where routes.router was) |
| `fdi.modules.research.supervisor.state` | new in Task 17, cut out of fdi.pipeline.supervisor: the graph and specialist names, sources and limits (SUPERVISOR_GRAPH .. _ENDING_STOPS), _Called, the state coercers and TaskState/SupervisorState |
| `fdi.modules.research.supervisor.output` | new in Task 17, cut out of fdi.pipeline.supervisor: the structured model output (_Lenient, Understanding) and _fiscal_years, _data_tool_message, _report_kind |
| `fdi.modules.research.supervisor.tasks` | new in Task 17, cut out of fdi.pipeline.supervisor: the plan/work helpers (_specialist_prompt, _defer_reporting, _unmade_tool_span, _in_task, _task_state) |
| `fdi.modules.research.supervisor.scope` | new in Task 17, cut out of fdi.pipeline.supervisor: the scope readers (_single_company .. _scope_line, _outside_scope) |
| `fdi.modules.companies.presenters` | new in Task 17 (R11.5), cut out of fdi.modules.companies.dependencies: refused, company_out (was _company_out), change_out, report_out |
| `fdi.modules.evaluation.models` | new in Task 18, cut out of fdi.platform.db.models: EvalRun, EvalCaseResult |
| `fdi.modules.evaluation.repositories.eval_runs` | new in Task 18, cut out of fdi.platform.db.repository: EvalRepository |
| `fdi.modules.evaluation.schemas` | new in Task 18: EvalRequest, EvalResultView, LeaderboardEntry, LeaderboardView (from fdi.api.schemas) and EvalIn, EvalAcceptedOut, EvalEstimateOut (inline in the registry_eval router) |
| `fdi.modules.evaluation.presenters` | new in Task 18 (R11.5), cut out of the registry_eval router: refused (was _refused) |
| `fdi.modules.evaluation.routers.evals` | new in Task 18, cut out of fdi.api.routes: POST /eval and GET /datasets/{name}/leaderboard (routes.eval_router; included at its position, same gate) |
| `fdi.modules.evaluation.services.llm_eval.common` | new in Task 18, cut out of fdi.pipeline.llm_eval (1,305 lines, split along its sections): log, the names and limits (EvalKind .. Publish), EvalRejected, EvalFailed, _LeaseGone, EvalServices, EvalStarted, RecentCosts, and the running eval's state (_Eval, _SideResult) |
| `fdi.modules.evaluation.services.llm_eval.start` | new in Task 18, cut out of fdi.pipeline.llm_eval: the 'Starting an eval' section (operation_of .. reap_abandoned) |
| `fdi.modules.evaluation.services.llm_eval.prepare` | new in Task 18, cut out of fdi.pipeline.llm_eval: _prepare, _side_versions, _versions |
| `fdi.modules.evaluation.services.llm_eval.s1` | new in Task 18, cut out of fdi.pipeline.llm_eval: the S1 section (_overrides_param .. _judge_json) |
| `fdi.modules.evaluation.services.llm_eval.fog` | new in Task 18, cut out of fdi.pipeline.llm_eval: the FOG section (_groundtruth .. _merged) |
| `fdi.modules.evaluation.services.llm_eval.finish` | new in Task 18, cut out of fdi.pipeline.llm_eval: the finishing section (_cost_inr .. _cell) |
| `fdi.modules.evaluation.services.llm_eval.run` | new in Task 18, cut out of fdi.pipeline.llm_eval: run_eval (the job body) |
| `fdi.modules.evaluation.services.llm_eval.job` | new in Task 18, cut out of fdi.pipeline.llm_eval: the llm_eval API job (LlmEvalJobServices, _llm_eval, register_job_handlers) |
| `fdi.modules.llmops.repository` | Task 18 (R10.1; fix round 1, R18.2): gains eval_past_deadline (from services.registry.gate) and LlmEvalRunRepository -- the llm_eval_run reads and writes the eval job ran inline (get, get FOR UPDATE, the in-flight id, the past-deadline lock, insert, and the status/versions/verdict/failure updates), same statements, same session and order. EVAL_DEADLINE_SECONDS, ABANDONED and UNFINISHED -> fdi.modules.llmops.domain.gate (gate re-imports them) |
| `fdi.modules.evaluation.repositories.llm_eval_reads` | new in Task 18 fix round 1: LlmEvalReadRepository (+ usage_of_agent_runs, usage_of_api_job) -- the llm_eval job's SELECTs of usage's ledger, jobs' child API jobs and agents' runs (Option 1), cut out of start.recent_costs, s1._require_exercised/_existing_child and finish._cost_inr; same statements, same session and order |
| `fdi.api.routers.job_results` | stays: fdi.api.routers.job_results (app-level composition router, R15.1; its package marker fdi.api.routers is new too) |
| `fdi.api.schemas` | each module's Pydantic models -> fdi.modules.<m>.schemas (module tasks). Task 11: EntityMemberView, QualityTrendPoint, EntityView, EntityResolveRequest, EntitiesView -> fdi.modules.companies.schemas. Task 12: none (facts' views were inline in fdi.api.v1.financial). Task 14: SearchRequest .. ConceptComparisonView (the search, vector, table, concept, keyword, hybrid, graph and entity timeline/comparison views, and the unused IndexFtsView) -> fdi.modules.retrieval.schemas; AnalyticsView, CorpusTotalsView, StageThroughputView stay (fdi.api.routers.analytics). Task 13: ExtractRequest .. SchemaValidationView (the /extract/document request and result views and the /schema views) -> fdi.modules.extraction.schemas. Task 16: AskRequest, AskCitationView, AskToolTraceEntryView, AskResponse (the /ask request and the ask job's result body) -> fdi.modules.agents.schemas. Task 18: EvalRequest, EvalResultView, LeaderboardEntry, LeaderboardView -> fdi.modules.evaluation.schemas; ReadyView and the /analytics views stay. Task 19: ReadyView -> fdi.api.routers.health, AnalyticsView/CorpusTotalsView/StageThroughputView -> fdi.api.routers.analytics; the file is deleted |
| `fdi.modules.companies.services.reports` | new in Task 11, cut out of fdi.pipeline.companies: the registry's views of Reports and Companies, the link statuses/methods and the issuer-artifact readings |
| `fdi.modules.companies.services.resolution` | new in Task 11, cut out of fdi.pipeline.companies: resolve_and_commit, backfill_companies |
| `fdi.modules.companies.erase` | new in Task 11, cut out of fdi.pipeline.filings: EraseContext, ReportEraseHook, ReportEraseHooks |
| `fdi.modules.companies.routers.erase` | new in Task 11, cut out of fdi.api.routes: DELETE /documents/{doc_id} |
| `fdi.modules.companies.routers.entities` | new in Task 11, cut out of fdi.api.routes: POST /entities/resolve |
| `fdi.modules.companies.schemas` | new in Task 11: CompanyOut, ChangeOut, CinCandidateOut, CandidatesOut, ReportOut, ReportListOut, ChangeListOut (from fdi.api.v1.companies) and the entity views (from fdi.api.schemas) |
| `fdi.modules.facts.models` | new in Task 12, cut out of fdi.platform.db.models: ConceptRow, FinancialProjection, FinancialObservationRow, FinancialFactRow, FinancialValidationRow |
| `fdi.modules.facts.schemas` | new in Task 12, cut out of fdi.api.v1.financial: the pattern/limit constants, BasisIn, FiscalYear, ConceptTag and every request/response view (UnitOut .. HistoryOut, MetricOut .. ComparisonOut) |
| `fdi.modules.retrieval.services.evidence` | new in Task 14, cut out of fdi.pipeline.retrieval_service: the request (Scope, StructuralTarget, RetrievalRequest and their constrained types) and the Evidence package (PathOutcome, EvidencePackage, InspectedEvidence, top_pages, package_body, inspected_body) |
| `fdi.modules.retrieval.services.legacy` | new in Task 14, cut out of fdi.pipeline.retrieval_service: the pre-S4 search surfaces (RetrievalUnavailable, legacy_search) |
| `fdi.modules.retrieval.models` | new in Task 14, cut out of fdi.platform.db.models: GraphNodeRow, GraphEdgeRow (read and written only by fdi.modules.retrieval.infrastructure.postgres_graph, the GraphStore adapter) |
| `fdi.modules.retrieval.schemas` | new in Task 14: SearchRequest .. ConceptComparisonView (from fdi.api.schemas) and the Evidence package views EvidenceOut .. InspectedEvidenceOut (inline in fdi.api.v1.retrieval) |
| `fdi.api.routers.analytics` | new in Task 14 (R15.1), cut out of fdi.api.routes: GET /analytics (documents' totals and throughput, usage's prices, retrieval's vector count) |
| `fdi.modules.extraction.models` | new in Task 13, cut out of fdi.platform.db.models: ExtractionSchema .. ExtractionRunItem and authoritative_read (read by facts' repository, R3.5, and audit's repositories: Option 1) |
| `fdi.modules.extraction.schemas` | new in Task 13, cut out of fdi.api.schemas: ExtractRequest, BoundingRegionView, BoundingRegionsView, ExtractSourceView, ExtractFieldView, ExtractDocumentView, SchemaView, SchemaWriteRequest, SchemaValidateRequest, SchemaValidationView |
| `fdi.modules.extraction.routers.schema_document` | new in Task 13, cut out of fdi.api.routes: POST /extract/document, POST /factsheet/document, GET/PUT /schema, POST /schema/validate (included right after routes.router) |
| `fdi.modules.extraction.services.extractor.prompting` | new in Task 13, cut out of fdi.pipeline.extractor: ExtractorClient, FakeExtractorClient, ExtractContext, _pinned_call, _record_llm_usage, _bill_call |
| `fdi.modules.extraction.services.extractor.batching` | new in Task 13, cut out of fdi.pipeline.extractor: the pool (_pool_for/_pool_checked/_pool_search), candidate/basis/note-follow filters, table-card rendering, extract_unit/_read_unit/extract_field, and the per-document artifact reads (_read_latest_artifact .. _basis_artifact_for) |
| `fdi.modules.extraction.services.extractor.orchestrator` | new in Task 13, cut out of fdi.pipeline.extractor: engine_versions, EngineField, FieldResult, extract_fields, extract_document, the extract/factsheet jobs and indexed_document |
| `fdi.modules.extraction.services.values` | new in Task 13, cut out of fdi.pipeline.extraction_runs: TERMINAL, NOT_EXTRACTED, the service's errors, the run/value/result/compare/plan views, EngineDeps and the helpers that build views (run_definition, _value_view, ...) |
| `fdi.modules.extraction.services.execution` | new in Task 13, cut out of fdi.pipeline.extraction_runs: execute_run (_execute_run, _execute_report) and the `extraction` API job |
| `fdi.modules.extraction.services.schema_values` | new in Task 13 (fix round 1), cut out of fdi.pipeline.extraction_schemas: STANDARD_KEY/NAME/DESCRIPTION, MAX_NOTES, the service's errors (SchemaNotFound .. NothingToPublish), the views (DraftStatus .. DraftView), is_editable_by and the view helpers, _default_for, and the draft-run snapshot (DRAFT_SNAPSHOT_FORMAT, draft_snapshot, snapshot_view) |
| `fdi.modules.extraction.domain.schema.definitions` | new in Task 13 (fix round 1), cut out of fdi.core.extraction_schema: the constants and limits, STANDARD_FIELD_NAMESPACE, DEFAULT_REVIEW_THRESHOLD, Derivation, GroupDefinition, FieldDefinition, SchemaInputError |
| `fdi.modules.extraction.domain.schema.parsing` | new in Task 13 (fix round 1), cut out of fdi.core.extraction_schema: its Parsing section (field/group from and to a mapping, default_instructions) |
| `fdi.modules.extraction.domain.schema.rules` | new in Task 13 (fix round 1), cut out of fdi.core.extraction_schema: its Whole-schema rules section (SchemaIssue, validate_fields, review_fields) |
| `fdi.modules.extraction.domain.schema.hashing` | new in Task 13 (fix round 1), cut out of fdi.core.extraction_schema: its Groups, hashing, engine specs section (resolve_group, definition_hash, schema_hash, to_field_spec) |
| `fdi.modules.extraction.domain.schema.diff` | new in Task 13 (fix round 1), cut out of fdi.core.extraction_schema: its Version diff section (FieldChange, FieldDiff, diff_fields) |
| `fdi.modules.extraction.domain.schema.standard` | new in Task 13 (fix round 1), cut out of fdi.core.extraction_schema: its FDI standard schema section (standard_field_id, CompiledSchema, compile_standard_schema) |
| `fdi.modules.agents.models` | new in Task 16, cut out of fdi.platform.db.models: AgentRunRow, AgentTaskRow, AgentEventRow, AgentApprovalRow, AgentToolInvocationRow, ConversationRow, ConversationMessageRow (read by usage's repository and audit's repositories: Option 1) |
| `fdi.modules.agents.schemas` | new in Task 16, cut out of fdi.api.schemas: AskRequest, AskCitationView, AskToolTraceEntryView, AskResponse |
| `fdi.modules.agents.runtime.specs` | new in Task 16, cut out of fdi.pipeline.agent_runs: code_versions, DURABILITY, the lifecycle errors (RunCancelled, RunRejected, RunNotFound, RunConflict) and the graph-spec section (ConversationReply, RunOutcome, GraphSpec, RuntimeDeps) |
| `fdi.modules.agents.runtime.execution` | new in Task 16, cut out of fdi.pipeline.agent_runs: the per-execution context section (NodeFn, traced_node, RunContext, task_started_event, task_completed_event) |
| `fdi.modules.agents.repositories.ops` | new in Task 16: AgentOpsRepository, the reads fdi.pipeline.agent_ops ran inline on other modules' tables (jobs' outbox backlog, usage's ledger sums and spend rows joined with agent runs, llmops' code-drafted prompt versions), statements unchanged (Option 1) |
| `fdi.api.v1` | package __init__ holding v1_router -> fdi.api.router (Task 19); done: fdi.api.router holds v1_router and include_routers(app) (the app's include order, from fdi.main) |
| `fdi.workers.tasks` | task bodies -> fdi.modules.<m>.tasks (Tasks 12, 16); the four pinned @app.task shims stay in fdi.workers.tasks. R15.2 (Task 15): fdi.run_job has no module task body -- its service wiring is composition and stays in fdi.workers; jobs owns execute_job (fdi.modules.jobs.service). Task 12 (R15.2 precedent): fdi.project_facts likewise -- _project_facts/_project_facts_async only load the schema, read settings and open task_runtime, then call facts' project_document; no facts/tasks.py. Task 16 (R15.2): fdi.run_agent likewise -- its RuntimeDeps wiring (checkpointer, clients, score sink, registry) is composition; agents owns AgentRunService.execute; no agents/tasks.py. Task 19: the stage registration import leaves for fdi.workers.composition; what is left is the four pinned shims and their composition glue (R15.2) |
| `fdi.workers.app` | stays: fdi.workers.app |
| `fdi.cli.admin` | console-script root (fdi-admin); body -> fdi.modules.identity.cli (Task 19, R19.1) |
| `fdi.cli.audit` | console-script root (fdi-audit); body -> fdi.modules.audit.cli (Task 19, R19.1) |
| `fdi.cli.companies` | console-script root (fdi-companies); body -> fdi.modules.companies.cli (Task 19, R19.1) |
| `fdi.cli.schemas` | console-script root (fdi-schemas); body -> fdi.modules.extraction.cli (Task 19, R19.1) |
| `fdi.cli.retrieval` | console-script root (fdi-retrieval); body -> fdi.modules.retrieval.cli main_retrieval; the root passes the fdi.run_stage task loader (a module may not import fdi.workers) (Task 19, R19.1) |
| `fdi.cli.retrieval_graph` | console-script root (fdi-graph); body -> fdi.modules.retrieval.cli main_graph; the root passes the fdi.run_stage task loader (Task 19, R19.1) |
| `fdi.core.exceptions` | not created (Task 19): the problem+json handlers (fdi.api.errors) key on Starlette's HTTPException, FastAPI's RequestValidationError, usage's DailySpendExceeded and Exception -- there is no app-owned base error type to move, and a new one would be a new hierarchy |
| `fdi.lifespan` | new in Task 19, cut out of fdi.api.app (fdi.main): the lifespan, body verbatim |
| `fdi.workers.composition` | stays: fdi.workers.composition (collects every module's stages, job handlers, outbox sweepers, erase hooks and prompts: R3.2-R3.4) |
| `fdi.pipeline.stages` | package __init__ (stage registration imports) -> each module's stages/__init__.py, collected by fdi.workers.composition (Tasks 10-14, 19). Task 10: fdi.modules.documents.stages registers documents' stages; this package imports it first (a transitional allowed importer) until Task 19. Task 11: likewise fdi.modules.companies.stages (the issuer stage). Task 12: likewise fdi.modules.facts.stages (fog_objects, fog_mapping, fog_reason, note_index, statement_index). Task 14: likewise fdi.modules.retrieval.stages (chunks, embedding, graphload, index); the package now registers no stage of its own. Task 19: fdi.workers.composition imports every module's stages package; this package is deleted |
| `fdi.api.errors` | stays: fdi.api.errors |
| `fdi.api.middleware` | stays: fdi.api.middleware |
| `fdi` | stays: package root |
| `fdi.api` | stays: package marker |
| `fdi.workers` | stays: package marker |
| `fdi.core` | old pure-domain package marker; deleted when empty, then re-created as app plumbing (Task 19) |
| `fdi.pipeline` | package marker; deleted when empty (done in Task 19) |
| `fdi.pipeline.candidates` | package marker; deleted when empty (done in Task 18) |
| `fdi.platform` | package marker; deleted when empty (done in Task 19) |
| `fdi.platform.db` | package marker; deleted when empty (done in Task 19) |
| `fdi.platform.obs` | package marker; deleted when empty (done in Task 19) |
| `fdi.platform.broker` | package marker; deleted when empty (Task 5) |
| `fdi.platform.storage` | package marker; deleted when empty (Task 5) |

## Hand-edit decouplings made before any move

| Old module | Change |
|---|---|
| `fdi.pipeline.jobs` | R3.2: every job kind registers its handler; JobServices leaves jobs (each handler gets its deps via composition) |
| `fdi.pipeline.outbox` | R3.2: the stale sweep calls per-topic sweepers; agents registers its run sweep |
| `fdi.pipeline.candidates.uppercase` | R3.2/spec: evaluation registers its candidates (done in Task 4); Task 23 maps the file itself to evaluation (fdi.modules.evaluation.candidates.uppercase), which removes its documents -> evaluation edge |
| `fdi.pipeline.llm_registry` | R3.3: seed_registry and fallback_versions take the prompt catalogue (no import of agent_prompts) |
| `fdi.pipeline.agent_ops` | Task 16: its reads of jobs', usage's and llmops' models (outbox backlog, ledger sums, spend rows, code drafts) -> fdi.modules.agents.repositories.ops (AgentOpsRepository, Option 1), same statements, same session and order; the llmops/usage/jobs models contracts' transitional agent_ops entries are deleted |
| `fdi.pipeline.conversations` | Task 16 (R10.1): the Company-exists check (session.get(Company, id)) -> CompanyRepository.get (the same session.get); the companies-models contract's transitional entry is deleted |
| `fdi.pipeline.research` | Task 17 (R10.1): ResearchService.create's Company-exists check (session.get(Company, id)) -> CompanyRepository.get (the same session.get); the companies-models contract's transitional entry is deleted |
| `fdi.pipeline.supervisor` | Task 17 (R10.1): _outside_scope's Report read (s.get(Document, id)) -> DocumentRepository.get (the same session.get); the documents-models contract's transitional entry is deleted. The graphs' and services' agents-row uses became named R11.1 entries (AgentToolInvocationRow is built only as the argument of agents' public RunContext.record_tool_call) |
| `fdi.pipeline.llm_eval` | Task 18 (R10.1): every read and write of llmops' llm_eval_run -> fdi.modules.llmops.repository (LlmEvalRunRepository, exported by llmops; fix round 1, R18.2), same statements, same session and order; start_eval's admin check (session.get(AppUser, id).is_admin) -> identity's is_admin (the same session.get). Its SELECTs of usage's ledger, jobs' child jobs and agents' runs -> fdi.modules.evaluation.repositories.llm_eval_reads (Option 1, fix round 1); its LlmEvalRun and AgentRunRow annotations are named R11.1 entries. The five transitional entries are deleted |
| `fdi.pipeline.agent_runs` | R3.3: code_versions takes the catalogue; R3.8 (done in Task 23): LLM_EVAL_JOB -> fdi.core.llm_gate (llmops domain) |
| `fdi.pipeline.agent_prompts` | R3.3: ALL_PROMPTS is built by composition from each module's prompts |
| `fdi.api.v1.llm_registry` | R3.3: POST /{kind}/{name}/draft/eval and GET .../estimate -> an evaluation router included at their original position; R3.10: _items_done's api_job count (used by GET /evals/{eval_id}) -> llmops' repository (Option 1; Task 21) |
| `fdi.pipeline.filings` | R3.4 (done in Task 22): ReportEraseHook registry (register_erase_hook); retrieval (fdi.pipeline.vector_erase: vector delete) and facts (rebuild_after_erase) register at boot from fdi.workers.composition, same call order; the erase routes pass EraseServicesDep (app glue) instead of the vector store |
| `fdi.pipeline.financial_facts` | R3.5 (done in Task 22): the reviewed-value reads (FieldRead/ValueReview/ExtractionField, authoritative_read) -> facts' repository fdi.platform.db.facts_repository (Option 1); authoritative_read itself -> fdi.platform.db.models (extraction's models; Task 13 moved them, with authoritative_read, to fdi.modules.extraction.models). Task 12 (R10.1): the Company row lock -> CompanyRepository.lock_for_update and the Report read -> RegistryRepository.get_document (the same statements, session and order); facts' router checks a Company exists through CompanyRepository.get |
| `fdi.pipeline.spend` | R3.6: the AgentRunRow/ApiJob joins -> usage's repository (Option 1) |
| `fdi.platform.db.agent_repository` | R3.2 (done in Task 4): JobLeaseRepository, OutboxRepository, LeaseLost -> fdi.platform.db.job_repository (jobs' repository) |
| `fdi.core.agent_plan` | R3.8 (done in Task 23): json_object -> fdi.core.llm_call (fdi.shared.llm.call) |
| `fdi.platform.agent` | R3.8 (done in Task 23): chat_reply, effective_model, call_usage -> fdi.platform.model_policy (fdi.infrastructure.llm.model_policy) |
| `fdi.pipeline.agent` | R3.8 (done in Task 23): require_meta -> fdi.core.llm_call (fdi.shared.llm.call) |
| `fdi.pipeline.crossdoc` | R3.8 (done in Task 23): read_artifact -> fdi.pipeline.artifacts (fdi.modules.documents.services.artifacts) |
| `fdi.api.auth` | R3.11 (done in Task 23): CurrentUserDep and the auth gate -> fdi.api.auth_gate (fdi.modules.identity.dependencies); the login/token routes stay (fdi.modules.identity.routers.auth) |
| `fdi.api.deps` | R3.7 (done in Task 23; the file is gone): the auth gate -> fdi.api.auth_gate; SessionDep/SessionFactoryDep -> fdi.platform.db.engine; store/client deps -> fdi.api.<module>_deps (each module's dependencies); usage's spend cap and llmops' model probe read app.state themselves; no composition glue was left |
| `fdi.modules.companies.services.registry` | R11.1: row-type use of documents' Document (named allowed importer on fdi-public-api-documents-models, with services.filings and routers.companies) -- candidates for a later DTO pass that returns documents-owned read models instead of ORM rows |
| `fdi.pipeline.candidates` | Task 23: the dead side-effect import of uppercase is gone (candidates register from fdi.workers.composition) |
