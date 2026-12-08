"""The framework around a Stage: hashing, the content-addressed cache, persistence,
and successor scheduling. A stage stays a pure transform; all of that lives here."""

import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Final, cast

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.keys import (
    artifact_key,
    derived_input_hash,
    output_hash,
    root_input_hash,
)
from fdi.modules.documents.domain.schema import validate_finite
from fdi.modules.documents.models import Document
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver
from fdi.modules.documents.pipeline.stage import Stage, StageContext
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.services.intake import document_key
from fdi.observability import tracing
from fdi.shared.llm.usage import UsageAccumulator

if TYPE_CHECKING:
    from fdi.modules.llmops import LlmRegistry

log = structlog.get_logger(__name__)

# The stages that call a model (LLM observability O4, spec §5.6). Each run of
# one is a `stage.run` trace root -- `stage.<name>` in Langfuse, its session
# the Report -- so its model calls are a complete trace, not orphan spans.
# Other stages get no root: a trace per OCR or chunking run would be noise.
LLM_STAGES: Final = frozenset({"semantic", "fog_mapping"})


@contextlib.contextmanager
def _stage_root(stage_name: str, doc_id: str, run_id: str,
                correlation_id: str | None) -> Iterator[None]:
    if stage_name not in LLM_STAGES:
        yield
        return
    with (tracing.bind(correlation_id=correlation_id, doc_id=doc_id, stage_run_id=run_id),
          tracing.span("stage.run", {"fdi.stage": stage_name})):
        yield


async def run_stage(
    *, doc_id: str, stage_name: str, run_id: str, correlation_id: str | None,
    session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    registry: StageRegistry, resolver: DagResolver,
    services: Mapping[str, object] | None = None,
    azure_model: str = "",
) -> list[str]:
    stage = registry.get(stage_name)
    usage = UsageAccumulator()
    svcs: dict[str, object] = {**(services or {}), "usage": usage}
    # Registry R2 (spec sec 5.2): a model-calling stage pins its prompt and
    # model versions ONCE, before its key is computed -- the key and every
    # call of the body then agree on them. No registry wired: no pin, and the
    # stage uses its in-code prompt and the client's own model, as before.
    llm_registry = cast("LlmRegistry | None", svcs.get("llm_registry"))
    if stage_name in LLM_STAGES and llm_registry is not None:
        svcs["llm_pinned"] = await llm_registry.pin()

    async def read_artifact(d: str, upstream: str) -> object:
        async with session_factory() as s:
            run = await RegistryRepository(s).latest_completed_run(d, upstream)
        if run is None or run.artifact_key is None:
            # NOT an assert. A missing dependency artifact is a reachable
            # state -- an upstream stage that failed, or was never run -- so
            # it deserves a named error, not "impossible". The bare
            # `AssertionError()` this replaces reported no doc, no stage and
            # no dependency, and `python -O` would have removed the check
            # entirely, leaving `store.get_json(None)` to fail instead.
            raise ValueError(
                f"{stage_name} for document {d} needs {upstream}, "
                f"which has no completed run"
            )
        return await store.get_json(run.artifact_key)

    async def read_source() -> bytes:
        async with session_factory() as s:
            d = await RegistryRepository(s).get_document(doc_id)
        if d is None or d.checksum is None:
            raise ValueError(f"document {doc_id} has no source")
        return await store.get_bytes(document_key(d.checksum))

    # 1. input_hash from recorded upstream output_hashes (root: document checksum).
    async with session_factory() as s:
        repo = RegistryRepository(s)
        facts = await repo.runs_for_document(doc_id)
        if stage.deps:
            # A multi-dep stage is dispatched once per dependency edge (each
            # predecessor calls resolver.successors() independently on finish),
            # so this call can arrive after only SOME of its deps are done --
            # not a bug in the caller, just a race this stage must tolerate.
            # Skipping (no run, no successors) here is safe: whichever
            # dependency finishes LAST will re-dispatch this same stage, and
            # that call will see every dep in `facts` and proceed normally.
            if not all(d in facts for d in stage.deps):
                return []
            input_hash = derived_input_hash([facts[d].output_hash for d in stage.deps])
        else:
            doc = await s.get(Document, doc_id)
            checksum = doc.checksum.encode() if doc and doc.checksum else None
            input_hash = root_input_hash(checksum)

        material = ""
        try:
            material = stage.key_material(svcs)
        except Exception as exc:  # noqa: BLE001 - a key is never worth failing a run
            log.warning("stage.key_material_failed", doc_id=doc_id, stage=stage_name,
                        error=repr(exc))
        if material:
            input_hash = derived_input_hash([input_hash, material])

    key = artifact_key(doc_id, stage_name, stage.version, input_hash)

    # 2. claim the run. A fan-in stage is dispatched once per dependency edge,
    # and a cache hit re-dispatches its successors, so two deliveries of the
    # same stage for the same document routinely arrive together (#59:
    # tcs-2024-25 ran `ast` twice, `graph` three times and `graph_load` twice,
    # the two graph_loads side by side for 22 minutes each, writing duplicate
    # graph nodes into the Neo4j store of the time). Only one may work on a
    # given artifact key at a time; a
    # delivery that finds the key claimed exits -- no run row, no successors --
    # because the holder dispatches them when it finishes. The claim is a
    # transaction-scoped advisory lock held by `claim` for the whole run, so a
    # worker that dies releases it with its connection: nothing to go stale.
    async with session_factory() as claim:
        if not await RegistryRepository(claim).try_claim_artifact(key):
            log.info(
                "stage.duplicate_in_flight",
                doc_id=doc_id, stage=stage_name, artifact_key=key,
            )
            return []
        return await _run_claimed(
            stage=stage, key=key, input_hash=input_hash, doc_id=doc_id,
            stage_name=stage_name, run_id=run_id, correlation_id=correlation_id,
            session_factory=session_factory, store=store, resolver=resolver,
            svcs=svcs, usage=usage, read_artifact=read_artifact,
            read_source=read_source, azure_model=azure_model,
        )


async def _run_claimed(
    *, stage: Stage, key: str, input_hash: str, doc_id: str, stage_name: str,
    run_id: str, correlation_id: str | None,
    session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    resolver: DagResolver, svcs: dict[str, object], usage: UsageAccumulator,
    read_artifact: Callable[[str, str], Awaitable[object]],
    read_source: Callable[[], Awaitable[bytes]], azure_model: str,
) -> list[str]:
    async with session_factory() as s:
        await RegistryRepository(s).start_run(
            run_id, doc_id, stage_name, stage.version, input_hash, correlation_id
        )
        await s.commit()

    # 3. cache hit: record and skip the body.
    if await store.exists(key):
        existing = await store.get_json(key)
        async with session_factory() as s:
            await RegistryRepository(s).finish_run(run_id, output_hash(existing), key)
            await s.commit()
        return resolver.successors(stage_name)

    # 4. cache miss: run, validate, store, record.
    start = time.perf_counter()
    try:
        with _stage_root(stage_name, doc_id, run_id, correlation_id):
            body = await stage.run(
                StageContext(
                    doc_id=doc_id, read_artifact=read_artifact,
                    read_source=read_source, services=svcs,
                )
            )
        validate_finite(body)
        await store.put_json(key, body)
    except Exception as exc:
        await _flush_llm_usage(
            usage, session_factory=session_factory, doc_id=doc_id,
            run_id=run_id, correlation_id=correlation_id,
        )
        async with session_factory() as s:
            await RegistryRepository(s).fail_run(run_id, repr(exc))
            await s.commit()
        raise
    duration_ms = int((time.perf_counter() - start) * 1000)
    # OCR bills 1 real Azure DI call per stage execution -- page count is
    # already present in the artifact body (fdi.modules.documents.domain.ocr_schema.normalize_
    # ocr's "pages" list), so no change to AzureOcrClient/OcrStage is
    # needed. Costing feature (docs/superpowers/specs/2026-07-28-costing-
    # feature-design.md sec 3.3). `azure_model` arrives as a parameter,
    # not via get_settings() here: this function is the pure stage-
    # execution framework and is called directly (no Settings in scope)
    # by a large fraction of the integration suite, which fakes out
    # services instead of configuring a real app. A get_settings() call
    # here would require every one of those callers to also stub a full
    # Settings() environment just to bill a page count -- tasks.py is the
    # one real caller that already has Settings in scope; it supplies the
    # model name, and every other caller's default ("") is a legitimate
    # "unknown" for a purely descriptive metadata field.
    if stage_name == "ocr" and isinstance(body, Mapping):
        pages = body.get("pages")
        page_count = len(pages) if isinstance(pages, list) else 0
        async with session_factory() as s:
            await RegistryRepository(s).record_ocr_usage(
                str(uuid.uuid4()), doc_id=doc_id, stage_run_id=run_id,
                correlation_id=correlation_id, page_count=page_count,
                azure_model=azure_model, duration_ms=duration_ms,
            )
            await s.commit()
    await _flush_llm_usage(
        usage, session_factory=session_factory, doc_id=doc_id,
        run_id=run_id, correlation_id=correlation_id,
    )
    async with session_factory() as s:
        await RegistryRepository(s).finish_run(run_id, output_hash(body), key)
        await s.commit()
    return resolver.successors(stage_name)


async def _flush_llm_usage(
    usage: UsageAccumulator,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    doc_id: str,
    run_id: str,
    correlation_id: str | None,
) -> None:
    """Persist every LLM call a stage reported to its UsageAccumulator, as
    one llm_usage_event row each, attributed to this stage execution's
    run_id. Called on BOTH the success and the failure path -- a stage
    that made 3 real calls before erroring on a 4th still billed for those
    3 (spec decision 4/9)."""
    if not usage.llm_calls:
        return
    async with session_factory() as s:
        repo = RegistryRepository(s)
        for call in usage.llm_calls:
            await repo.record_llm_call(
                str(uuid.uuid4()), usage=call.usage, meta=call.meta, source=call.source,
                doc_id=doc_id, stage_run_id=run_id, correlation_id=correlation_id,
                error_kind=call.error_kind,
            )
        await s.commit()
