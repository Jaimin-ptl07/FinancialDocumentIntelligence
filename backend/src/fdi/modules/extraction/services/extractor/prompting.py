"""The extractor's model-call seam: the `ExtractorClient` protocol (and the scripted
`FakeExtractorClient` tests use), the `ExtractContext` every read threads through,
the pinned prompt/model of one `extract.field` call, and its billing in the usage
ledger. Cut out of the extractor module; bodies verbatim."""

import asyncio
import contextlib
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents import RegistryRepository
from fdi.modules.extraction.domain.extractor import ExtractResult
from fdi.modules.retrieval import EmbeddingClient, VectorStore
from fdi.shared.llm.call import CallMeta, Operation, Prompt, require_meta
from fdi.shared.llm.pricing import LlmCallUsage

if TYPE_CHECKING:
    from fdi.modules.llmops import PinnedVersions

log = structlog.get_logger(__name__)


@runtime_checkable
class ExtractorClient(Protocol):
    def extract(self, *, system: str, user: str, meta: CallMeta) -> ExtractResult: ...


class FakeExtractorClient:
    """Replays scripted {value, source, confidence}-shaped dicts, one per
    call, in order -- mirrors fdi.modules.agents.ports.FakeAgentClient exactly
    (same AssertionError-on-overcall posture, a loud test-diagnosable
    failure rather than a confusing IndexError deep inside extract_field).
    Constructor is unchanged (still `list[Mapping[str, object]]`) -- each
    scripted mapping is wrapped into an ExtractResult with usage=None
    internally, so no existing FakeExtractorClient(...) construction site
    needs updating for the costing feature."""

    def __init__(self, results: list[Mapping[str, object]]) -> None:
        self._results = results
        self._next = 0
        self.calls: list[tuple[str, str]] = []
        self.metas: list[CallMeta] = []

    model_id = "fake"

    def extract(self, *, system: str, user: str,
                meta: CallMeta | None = None) -> ExtractResult:
        self.metas.append(require_meta(meta))
        self.calls.append((system, user))
        if self._next >= len(self._results):
            raise AssertionError(
                f"FakeExtractorClient exhausted: {len(self._results)} scripted "
                f"result(s), call {len(self.calls)} requested"
            )
        result = self._results[self._next]
        self._next += 1
        return ExtractResult(data=result)


async def call_client(
    client: ExtractorClient, *, system: str, user: str, meta: CallMeta
) -> ExtractResult:
    """`client.extract` in a thread. It is synchronous and can take minutes
    (the policy's timeouts, retries and waits); on the event loop it would
    stop the job's lease heartbeat, and a job whose lease goes stale is run a
    second time -- and paid for again."""
    return await asyncio.to_thread(client.extract, system=system, user=user, meta=meta)


def _nothing() -> None:
    return None


@dataclass
class ExtractContext:
    session: AsyncSession
    store: ArtifactStore
    embedder: EmbeddingClient | None
    vector_store: VectorStore | None
    doc_id: str
    doc_key: str
    version: int
    # Costing feature (docs/superpowers/specs/2026-07-28-costing-feature-
    # design.md): threaded through to _record_llm_usage's llm_usage_event
    # rows. Optional, appended last -- every existing keyword-only
    # ExtractContext(...) construction site is unaffected.
    correlation_id: str | None = None
    # The API job these calls are spent for, when there is one: what
    # GET /jobs/{job_id}/usage reads by, since correlation_id is caller-
    # supplied and cannot prove whose job a usage row belongs to.
    api_job_id: str | None = None
    # The Invitee the calls are spent for (S10): what the daily spend cap
    # sums. None for work done for nobody.
    user_id: str | None = None
    # The prompt and model versions the run pinned at start (registry R2,
    # spec sec 5.2). None: the in-code prompts and the client's own model.
    pinned: "PinnedVersions | None" = None
    # Registry R4: prepended to the ledger source (`eval_` in an eval).
    usage_source_prefix: str = ""
    # Called before every model call; raises `LeaseLost` once another worker
    # has taken the job over, so this one stops paying.
    still_ours: Callable[[], None] = _nothing


def pinned_call(ctx: ExtractContext, code: Prompt) -> tuple[Prompt, CallMeta]:
    """The prompt an `extract.field` call sends and its CallMeta: the run's
    pinned version of `code` and its pinned model config, else `code` as is."""
    pinned = ctx.pinned
    if pinned is None:
        return code, code.meta(Operation.EXTRACT_FIELD)
    prompt = pinned.prompt_or(code)
    return prompt, prompt.meta(Operation.EXTRACT_FIELD,
                               model=pinned.model(Operation.EXTRACT_FIELD))


async def _record_llm_usage(
    *, ctx: ExtractContext, source: str, usage: LlmCallUsage, meta: CallMeta,
    error_kind: str | None = None,
) -> None:
    """Persist one real ExtractorClient.extract() call's usage -- or, with
    `error_kind`, a call the model-call policy gave up on (a `failed` row,
    no tokens). stage_run_id is always None here -- extract_document runs
    outside run_stage entirely (it is a synchronous route, not a
    Celery-dispatched stage)."""
    await RegistryRepository(ctx.session).record_llm_call(
        str(uuid.uuid4()), usage=usage, meta=meta,
        source=f"{ctx.usage_source_prefix}{source}", doc_id=ctx.doc_id,
        correlation_id=ctx.correlation_id, api_job_id=ctx.api_job_id, user_id=ctx.user_id,
        error_kind=error_kind,
    )


async def bill_call(*, ctx: ExtractContext, meta: CallMeta, usage: LlmCallUsage | None,
                    failure: ModelCallFailed | None) -> None:
    """Record one extract() call -- spent, or failed -- in the usage ledger.

    Usage bookkeeping gets its own guard AND its own rollback, deliberately.
    A failed write here does not lose the call's result (the caller already
    holds it) -- it poisons ctx.SESSION, and hybrid_search shares that
    session. So one failed telemetry insert silently killed retrieval for
    every LATER unit in the document. Measured with llm_usage_event absent:
    TCS fell 125 -> 71 fields filled and 19 -> 9 correct, deterministically,
    with the early units fine and the rest empty. Costing is bookkeeping; it
    must never be able to take extraction down with it."""
    if usage is None and failure is None:
        return
    try:
        if usage is not None:
            await _record_llm_usage(ctx=ctx, source="extract_document", usage=usage,
                                    meta=meta)
        elif failure is not None:
            await _record_llm_usage(ctx=ctx, source="extract_document",
                                    usage=failure.usage(), meta=meta,
                                    error_kind=failure.reason)
    except Exception:  # noqa: BLE001 - decision 10
        log.info("extractor.usage_record_failed", doc_id=getattr(ctx, "doc_id", ""))
        with contextlib.suppress(Exception):
            await ctx.session.rollback()
