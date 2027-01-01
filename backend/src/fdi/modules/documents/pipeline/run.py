"""The framework around a Stage: hashing, the content-addressed cache, persistence,
and successor scheduling. A stage stays a pure transform; all of that lives here.

When a stage may run (#175). A multi-dep stage is delivered once per dependency
that finishes, so most deliveries come too early. One that finds a dependency not
current (`DagResolver.unsettled`) exits, and nothing polls for it later, so each
such exit relies on another delivery following. One always does:

1. Every run that finishes, cache hits included, dispatches all its successors.
2. A stage D is unsettled only because some dependency U finished after D's last
   run read its inputs or finished. By (1) that finish dispatched D. The delivery
   either runs D; or exits because D's own dependencies are unsettled, and this
   argument applies to them (the DAG is finite); or exits as a duplicate, but only
   while an identical run is D's newest and still going, whose finish does as well.
3. So D finishes again after U and, by (1), dispatches every stage waiting on it.
   A finish unsettles everything below it, so the last thing a stage waits for is
   always the finish of a direct dependency: the one that delivers the stage.

The chain breaks where D's run fails, which its `failed` stage_run shows, or where
a delivery was lost. An explicit request (`requested`) therefore also dispatches
the unsettled stages its plan needs but would not run (`DagResolver.repairs`).

`run_step` (step.py) runs the same bodies under a lease, for the steps of a
Processing run. What the two share is here: what a run is keyed on (`stage_input`),
its body (`execute_body`) and its charges (`record_usage`)."""

import asyncio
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
from fdi.modules.documents.pipeline.effects import EffectAccess, is_effect, stage_gaps
from fdi.modules.documents.pipeline.filling import result_key
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory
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

# The stages that Azure charges for.
PAID_STAGES: Final = LLM_STAGES | {"ocr"}

# Those that save every answer as it arrives (`services/paid_calls.py`), so their result
# can be made again from these at no cost. A stage belongs here only if each of its paid
# calls goes through `services["paid_calls"]`.
SAVED_ANSWER_STAGES: Final = frozenset({"semantic", "fog_mapping"})

# How often a delivery looks again at a claim that is about to be released.
CLAIM_POLL_SECONDS: Final = 0.05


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
        svcs["llm_pinned"] = await llm_registry.pin()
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


async def run_stage(
    *, doc_id: str, stage_name: str, run_id: str, correlation_id: str | None,
    session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    registry: StageRegistry, resolver: DagResolver,
    services: Mapping[str, object] | None = None,
    azure_model: str = "",
    requested: bool = False,
) -> list[str]:
    """Deliver one stage; returns the stages to dispatch next. `requested`: this
    delivery starts a chain (an Invitee's reprocess, a CLI) rather than
    following from a finished dependency."""
    stage = registry.get(stage_name)
    usage = BodyUsage()
    svcs = await body_services(stage_name, services, usage)
    if is_effect(stage):
        svcs |= EffectAccess(session_factory, store).as_services()

    while True:
        async with session_factory() as claim:
            # 1. One short transaction under the document's lock: no run of this
            # document can start or finish between the check, the key and the row.
            async with session_factory() as s:
                repo = RegistryRepository(s)
                await repo.lock_document(doc_id)
                history = await repo.completed_history(doc_id)
                repairs = resolver.repairs(history, stage_name) if requested else []
                unsettled = resolver.unsettled(history)
                waiting = [d for d in stage.deps if d in unsettled]
                if waiting:
                    # No run, no successors: see the module docstring for why
                    # this stage is delivered again.
                    log.info("stage.waiting_on_dependencies", doc_id=doc_id,
                             stage=stage_name, waiting_on=waiting, repairs=repairs)
                    return repairs
                source = await stage_input(s, stage, doc_id, history, svcs, run_id=run_id)

                # 2. claim the run. A fan-in stage is dispatched once per dependency
                # edge, and a cache hit re-dispatches its successors, so two
                # deliveries of the same stage for the same document routinely
                # arrive together (#59: tcs-2024-25 ran `ast` twice, `graph` three
                # times and `graph_load` twice, the two graph_loads side by side for
                # 22 minutes each, writing duplicate graph nodes into the Neo4j
                # store of the time). Only one may work on a given artifact key at a
                # time; a delivery that finds the key claimed exits -- no run row, no
                # successors -- because the holder dispatches them when it finishes.
                # The claim is a transaction-scoped advisory lock held by `claim` for
                # the whole run, so a worker that dies releases it with its
                # connection: nothing to go stale.
                claimed = await RegistryRepository(claim).try_claim_artifact(source.key)
                if claimed:
                    await repo.start_run(
                        run_id, doc_id, stage_name, stage.version, source.input_hash,
                        correlation_id,
                    )
                    await s.commit()
                else:
                    newest = await repo.latest_run(doc_id, stage_name)
                    if (newest is not None and newest.status == "running"
                            and newest.stage_version == stage.version
                            and newest.input_hash == source.input_hash):
                        log.info(
                            "stage.duplicate_in_flight",
                            doc_id=doc_id, stage=stage_name, artifact_key=source.key,
                        )
                        return repairs
            if claimed:
                return [*repairs, *await _run_claimed(
                    stage, source, doc_id=doc_id, run_id=run_id, correlation_id=correlation_id,
                    session_factory=session_factory, store=store, resolver=resolver,
                    services=svcs, usage=usage, azure_model=azure_model,
                )]
        # The holder has recorded its result and is letting go of the claim (or a
        # later run has overtaken it). Its finish may be older than the one that
        # dispatched this delivery, so exiting could lose the wake-up: look again.
        await asyncio.sleep(CLAIM_POLL_SECONDS)


async def _run_claimed(
    stage: Stage, source: StageInput, *, doc_id: str, run_id: str, correlation_id: str | None,
    session_factory: async_sessionmaker[AsyncSession], store: ArtifactStore,
    resolver: DagResolver, services: Mapping[str, object], usage: BodyUsage, azure_model: str,
) -> list[str]:
    async def save_usage() -> None:
        async with session_factory() as s:
            await record_usage(s, usage, doc_id=doc_id, run_id=run_id,
                               correlation_id=correlation_id, azure_model=azure_model)
            await s.commit()

    # 3. cache hit: record and skip the body. Cache miss: run, validate, store, record.
    output = await stored_output(store, stage, source.key)
    if output is None:
        try:
            output = await execute_body(
                stage, source, doc_id=doc_id, run_id=run_id, correlation_id=correlation_id,
                session_factory=session_factory, store=store, services=services, usage=usage,
            )
        except Exception as exc:
            await save_usage()
            async with session_factory() as s:
                await RegistryRepository(s).fail_run(run_id, repr(exc))
                await s.commit()
            raise
        await save_usage()
    async with session_factory() as s:
        await RegistryRepository(s).finish_run(run_id, output.output_hash, source.key)
        await s.commit()
    return resolver.successors(stage.name)
