"""What one run of a Stage is: what its key is made of (`stage_input`), its body
(`execute_body`), and what it was charged for (`record_usage`). A stage stays a pure
transform; `run_step` (step.py) runs it under a lease, as a step of a Processing run."""

import contextlib
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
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
from fdi.modules.documents.pipeline.effects import is_effect, stage_gaps
from fdi.modules.documents.pipeline.failures import FailureKind, StepFailure
from fdi.modules.documents.pipeline.filling import result_key
from fdi.modules.documents.pipeline.resolver import RunHistory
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

# Those that save every answer as it arrives (`services/paid_calls.py`), so their result
# can be made again from these at no cost. A stage belongs here only if each of its paid
# calls goes through `services["paid_calls"]`.
SAVED_ANSWER_STAGES: Final = frozenset({"semantic", "fog_mapping"})


@contextlib.contextmanager
def _stage_root(stage_name: str, doc_id: str, run_id: str,
                correlation_id: str | None) -> Iterator[None]:
    if stage_name not in LLM_STAGES:
        yield
        return
    with (tracing.bind(correlation_id=correlation_id, doc_id=doc_id, stage_run_id=run_id),
          tracing.span("stage.run", {"fdi.stage": stage_name})):
        yield


@dataclass(frozen=True)
class StageInput:
    """What one run is made from. `artifacts` are the results of its dependencies, by
    stage: one of them may finish again before the body reads it, and the body must
    not see that newer result."""

    input_hash: str
    key: str  # where its own result is stored
    artifacts: Mapping[str, str]


@dataclass(frozen=True)
class StageOutput:
    """`gaps`: what the result is missing, when the stage can tell."""

    output_hash: str
    gaps: Mapping[str, object] | None = None

    @classmethod
    def of(cls, stage: Stage, body: object) -> "StageOutput":
        return cls(output_hash(body), stage_gaps(stage, body))


@dataclass
class BodyUsage:
    """What one run of a body was charged for."""

    llm: UsageAccumulator = field(default_factory=UsageAccumulator)
    # None: no OCR was done, or its charge is counted with its operation (`run_step`).
    ocr_pages: int | None = None
    counts_ocr: bool = True
    duration_ms: int = 0


async def body_services(
    stage_name: str, services: Mapping[str, object] | None, usage: BodyUsage
) -> dict[str, object]:
    svcs: dict[str, object] = {**(services or {}), "usage": usage.llm}
    # Registry R2 (spec sec 5.2): a model-calling stage pins its prompt and
    # model versions ONCE, before its key is computed -- the key and every
    # call of the body then agree on them. No registry wired: no pin, and the
    # stage uses its in-code prompt and the client's own model, as before.
    llm_registry = cast("LlmRegistry | None", svcs.get("llm_registry"))
    if stage_name in LLM_STAGES and llm_registry is not None:
        pinned = await llm_registry.pin()
        if pinned.source == "code_fallback":
            # It could not be read, and what this process read last, if anything, is much
            # too old. The key and the saved answers go by what it says, so with the prompts
            # in the code a step that is paid for would be paid for again.
            raise StepFailure(FailureKind.UNAVAILABLE, "the prompt registry could not be read")
        svcs["llm_pinned"] = pinned
    return svcs


async def stage_input(
    s: AsyncSession, stage: Stage, doc_id: str, history: RunHistory,
    services: Mapping[str, object], *, run_id: str, retry_run: str | None = None,
) -> StageInput:
    """Every dependency must have a completed run in `history`. Only an effect may lack
    one, of another effect, and the result of each of its runs is stored apart.
    `retry_run`: see `result_key`."""
    artifacts: dict[str, str] = {}
    effect = is_effect(stage)
    if stage.deps:
        current = {d: history[d][-1] for d in stage.deps if not effect or history.get(d)}
        artifacts = {d: r.artifact_key for d, r in current.items()}
        input_hash = derived_input_hash([r.output_hash for r in current.values()])
    else:
        doc = await s.get(Document, doc_id)
        checksum = doc.checksum.encode() if doc and doc.checksum else None
        input_hash = root_input_hash(checksum)

    material = ""
    try:
        material = stage.key_material(services)
    except Exception as exc:  # noqa: BLE001 - a key is never worth failing a run
        log.warning("stage.key_material_failed", doc_id=doc_id, stage=stage.name,
                    error=repr(exc))
    if material:
        input_hash = derived_input_hash([input_hash, material])
    if stage.name in SAVED_ANSWER_STAGES:
        return StageInput(input_hash, result_key(
            doc_id, stage.name, stage.version, input_hash, history.get(stage.name, ()),
            retry_run=retry_run), artifacts)
    stored_as = derived_input_hash([input_hash, run_id]) if effect else input_hash
    return StageInput(
        input_hash, artifact_key(doc_id, stage.name, stage.version, stored_as), artifacts)


async def stored_output(store: ArtifactStore, stage: Stage, key: str) -> StageOutput | None:
    """The result already stored under `key`, if there is one."""
    return StageOutput.of(stage, await store.get_json(key)) if await store.exists(key) else None


async def execute_body(
    stage: Stage, source: StageInput, *, doc_id: str, run_id: str, correlation_id: str | None,
    session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    services: Mapping[str, object], usage: BodyUsage,
    before_store: Callable[[], Awaitable[None]] | None = None,
) -> StageOutput:
    """Run the stage and store its result. `before_store`
    may raise to keep the result from being stored. What the body was charged for is in
    `usage` even when storing its result fails."""

    async def read_artifact(d: str, upstream: str) -> object:
        if d == doc_id and upstream in source.artifacts:
            return await store.get_json(source.artifacts[upstream])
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
                f"{stage.name} for document {d} needs {upstream}, "
                f"which has no completed run"
            )
        return await store.get_json(run.artifact_key)

    async def read_source() -> bytes:
        async with session_factory() as s:
            d = await RegistryRepository(s).get_document(doc_id)
        if d is None or d.checksum is None:
            raise ValueError(f"document {doc_id} has no source")
        return await store.get_bytes(document_key(d.checksum))

    start = time.perf_counter()

    def elapsed_ms() -> int:
        return int((time.perf_counter() - start) * 1000)

    with _stage_root(stage.name, doc_id, run_id, correlation_id):
        body = await stage.run(
            StageContext(
                doc_id=doc_id, read_artifact=read_artifact,
                read_source=read_source, services=services,
            )
        )
    # OCR bills 1 real Azure DI call per stage execution -- page count is
    # already present in the artifact body (fdi.modules.documents.domain.ocr_schema.normalize_
    # ocr's "pages" list), so no change to AzureOcrClient/OcrStage is
    # needed. Costing feature (docs/superpowers/specs/2026-07-28-costing-
    # feature-design.md sec 3.3).
    if stage.name == "ocr" and usage.counts_ocr and isinstance(body, Mapping):
        pages = body.get("pages")
        usage.ocr_pages = len(pages) if isinstance(pages, list) else 0
    usage.duration_ms = elapsed_ms()
    validate_finite(body)
    if before_store is not None:
        await before_store()
    await store.put_json(source.key, body)
    usage.duration_ms = elapsed_ms()  # with the storing, once that is done
    return StageOutput.of(stage, body)


async def record_usage(
    s: AsyncSession, usage: BodyUsage, *, doc_id: str, run_id: str,
    correlation_id: str | None, azure_model: str,
) -> None:
    """Record what a body was charged for, attributed to this run: its OCR pages, and
    one row per model call. Called on BOTH the success and the failure path -- a stage
    that made 3 real calls before erroring on a 4th still billed for those
    3 (spec decision 4/9).

    `azure_model` arrives as a parameter, not via get_settings(): this is the pure
    stage-execution framework, called directly with no Settings in scope by a large
    fraction of the integration suite. The worker supplies the model name; every other
    caller's default ("") is a legitimate "unknown" for a purely descriptive field."""
    repo = RegistryRepository(s)
    if usage.ocr_pages is not None:
        await repo.record_ocr_usage(
            str(uuid.uuid4()), doc_id=doc_id, stage_run_id=run_id,
            correlation_id=correlation_id, page_count=usage.ocr_pages,
            azure_model=azure_model, duration_ms=usage.duration_ms,
        )
    for call in usage.llm.llm_calls:
        await repo.record_llm_call(
            str(uuid.uuid4()), usage=call.usage, meta=call.meta, source=call.source,
            doc_id=doc_id, stage_run_id=run_id, correlation_id=correlation_id,
            error_kind=call.error_kind,
        )
