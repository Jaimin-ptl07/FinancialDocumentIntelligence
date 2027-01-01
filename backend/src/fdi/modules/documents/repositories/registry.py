"""Stage-run registry and usage-cost reads (`RegistryRepository`): a Report's
stage_run history, its billed OCR/LLM usage and the corpus cost summaries. The
caller owns the transaction — commit is theirs, not ours."""

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, TypedDict

import sqlalchemy
from sqlalchemy import ColumnElement, Float, case, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.db.bounded import IDLE_LIMIT
from fdi.modules.documents.domain.run_facts import CompletedRun, RunFacts
from fdi.modules.documents.models import Document, ProcessingRun, StageRun
from fdi.modules.usage import (
    CALL_FAILED,
    CALL_OK,
    UsagePrices,
    UsageRepository,
    usage_cost_usd,
)
from fdi.modules.usage.models import LlmUsageEvent, OcrUsageEvent
from fdi.shared.llm.call import CallMeta
from fdi.shared.llm.pricing import LlmCallUsage


class StageThroughput(TypedDict):
    """One row of the per-stage pipeline summary. `median_seconds` is None
    when the stage has no `done` runs to take a median over."""

    name: str
    done: int
    running: int
    queued: int
    failed: int
    median_seconds: float | None


class CostBySource(TypedDict):
    """One usage source's raw totals for one document (costing feature).
    `source` is "ocr" or one of the llm_usage_event.source values.
    page_count is 0 for every LLM source; input_tokens/output_tokens are 0
    for "ocr". `cost_usd` is the LLM rows' cost (registry R3:
    `usage_cost_usd`, each row at its model config's price, a legacy row at
    the caller's settings prices); 0 for "ocr". INR conversion happens at the
    API layer."""

    source: str
    call_count: int
    page_count: int
    input_tokens: int
    output_tokens: int
    duration_ms: int
    cost_usd: float


class CorpusCostTotals(TypedDict):
    """Raw usage totals, corpus-wide or per-stage (costing feature). Every
    real billable event counts -- unlike stage_throughput/document_outcome_
    counts this is NOT latest-per-stage: a document reprocessed for real
    (checksum unchanged, stage version bumped) contributes both charges,
    matching actual money spent."""

    ocr_page_count: int
    llm_input_tokens: int
    llm_output_tokens: int
    llm_cost_usd: float  # registry R3: priced by `usage_cost_usd`


class UsageEventRecord(TypedDict):
    """One real OCR or LLM call for a document (costing feature) -- the
    finest-grained record the schema keeps; document_cost_by_source's
    per-source totals are an aggregate over exactly these rows. `kind` is
    "ocr" or "llm"; `source` is "ocr" for an OCR event or the
    llm_usage_event.source value for an LLM event. page_count is 0 for
    every LLM event; input_tokens/output_tokens are 0 for an OCR event."""

    id: str
    kind: str
    source: str
    model: str
    page_count: int
    input_tokens: int
    output_tokens: int
    duration_ms: int
    stage_run_id: str | None
    correlation_id: str | None
    created_at: datetime
    cost_usd: float  # registry R3: an LLM row's `usage_cost_usd`; 0 for OCR


class DocumentCostSummary(TypedDict):
    """Raw usage totals for one document, as one row of a corpus-wide
    "which filings cost the most" listing (costing feature). Only
    documents with at least one billable OCR/LLM event appear -- /ask's
    doc_id=NULL rows belong to no single document and are excluded here
    (they still count in corpus_cost_totals/corpus_cost_by_source)."""

    doc_id: str
    doc_key: str | None
    filename: str | None
    ocr_page_count: int
    llm_input_tokens: int
    llm_output_tokens: int
    llm_cost_usd: float  # registry R3: priced by `usage_cost_usd`


class CallCost(TypedDict):
    """The model calls for one step of a Report, on one input, and what they cost when they
    were made."""

    calls: int
    cost_usd: float
    input_tokens: int
    output_tokens: int


class StepCallCost(CallCost):
    """`in_run`: made in a Processing run, whose `cost_inr` has them too."""

    stage: str
    in_run: bool


def _call_cost(prices: UsagePrices) -> tuple[ColumnElement[Any], ...]:
    """The columns of a `CallCost`, in its order."""
    e = LlmUsageEvent
    return (func.count(), func.coalesce(func.sum(usage_cost_usd(e, prices)), 0),
            func.coalesce(func.sum(e.input_tokens), 0),
            func.coalesce(func.sum(e.output_tokens), 0))


# What the steps' model calls are recorded as. Nothing else uses these sources.
_STAGE_OF_SOURCE = {"semantic_classify": "semantic", "fog_mapping": "fog_mapping"}


def _began_at() -> sqlalchemy.ColumnElement[datetime]:
    """When a run read its inputs. `created_at` is when it was asked for, which
    for a queued step is earlier; rows from before leases have only that."""
    return func.coalesce(StageRun.started_at, StageRun.created_at)


def _latest_stage_runs() -> sqlalchemy.Subquery:
    """Every `stage_run` tagged with its rank within (doc_id, stage_name),
    newest first, plus its wall-clock duration in seconds.

    Callers filter on `rn == 1` to get the LATEST run per (doc_id,
    stage_name) -- the same rule as `RegistryRepository.latest_run_status_counts`,
    and for the same reason: a document whose `ocr` was retried three times
    must contribute one `ocr` to any summary, not three, or a flaky stage
    looks like a bigger pipeline than it is.

    `seconds` is cast to float8 rather than left as the `numeric` that
    `extract(epoch from interval)` yields: `percentile_cont` is declared over
    double precision, and the cast keeps the median a Python `float` instead
    of a `Decimal` that would need converting at every call site.
    """
    return select(
        StageRun.doc_id.label("doc_id"),
        StageRun.stage_name.label("stage_name"),
        StageRun.status.label("status"),
        sqlalchemy.cast(
            func.extract("epoch", StageRun.updated_at - _began_at()), Float
        ).label("seconds"),
        func.row_number()
        .over(
            partition_by=(StageRun.doc_id, StageRun.stage_name),
            order_by=(StageRun.created_at.desc(), StageRun.id.desc()),
        )
        .label("rn"),
    ).subquery()


def _document_lock(doc_id: str) -> ColumnElement[int]:
    return func.hashtextextended(f"stage_runs:{doc_id}", 0)


class RegistryRepository:
    """Document + stage_run persistence. The caller owns the transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def page_count(self, doc_id: str) -> int | None:
        """The Report's page count as OCR read it -- the largest billed call,
        since a forced re-read records another event for the same pages.
        None before OCR has run (or when every read was a cache hit)."""
        count: int | None = await self._s.scalar(
            select(func.max(OcrUsageEvent.page_count)).where(
                OcrUsageEvent.doc_id == doc_id, OcrUsageEvent.uncertain.is_(False))
        )
        return count

    async def page_counts(self, doc_ids: Collection[str]) -> dict[str, int]:
        """`page_count` of each, without those that have none."""
        return (await self.ocr_pages(doc_ids))[0]

    async def create_document(self, doc_id: str, checksum: str | None = None) -> None:
        self._s.add(Document(id=doc_id, checksum=checksum))
        await self._s.flush()

    async def get_document(self, doc_id: str, *, fresh: bool = False) -> Document | None:
        """`fresh`: as committed now, not as this session first saw it."""
        return await self._s.get(Document, doc_id, populate_existing=fresh)

    async def lock_document(self, doc_id: str) -> None:
        """Order this transaction against every other start and finish of a
        stage run of `doc_id` (#175), until it ends. Held only around short
        bookkeeping, never while a stage works.

        `DagResolver.unsettled` compares when runs began and finished. Under
        this lock those times (`clock_timestamp()`, read while holding it) are
        the order the transactions really happened in: a run that began after
        another finished did see its output, and one that began before did not.

        The transaction may not stand idle for longer than `IDLE_LIMIT` from here on: a
        worker frozen while it holds the lock would stop every other step of the Report."""
        await self.limit_idling()
        await self._s.execute(select(func.pg_advisory_xact_lock(_document_lock(doc_id))))

    async def try_lock_document(self, doc_id: str) -> bool:
        """`lock_document` without waiting. False if another transaction holds it."""
        await self.limit_idling()
        return bool(await self._s.scalar(
            select(func.pg_try_advisory_xact_lock(_document_lock(doc_id)))))

    async def hold_document(self, doc_id: str) -> bool:
        """Keep the Report from being deleted until the transaction ends, for a write
        about it without its lock. Waits for a deletion under way; False if it is gone."""
        return await self._s.scalar(
            select(Document.id).where(Document.id == doc_id)
            .with_for_update(read=True, key_share=True)) is not None

    async def limit_idling(self) -> None:
        """From here on Postgres ends this transaction once it has stood idle for
        `IDLE_LIMIT`. Ask for it before the first lock that others wait for."""
        await self._s.execute(select(
            func.set_config("idle_in_transaction_session_timeout", IDLE_LIMIT, True)))

    async def start_run(
        self,
        run_id: str,
        doc_id: str,
        stage_name: str,
        stage_version: int,
        input_hash: str,
        correlation_id: str | None,
    ) -> None:
        await self.lock_document(doc_id)
        self._s.add(
            StageRun(
                id=run_id,
                doc_id=doc_id,
                stage_name=stage_name,
                stage_version=stage_version,
                input_hash=input_hash,
                status="running",
                correlation_id=correlation_id,
                created_at=func.clock_timestamp(),
            )
        )
        await self._s.flush()

    async def try_claim_artifact(self, artifact_key: str) -> bool:
        """Claim the right to build `artifact_key` until this session's
        transaction ends; False if another transaction already holds it.

        A transaction-scoped advisory lock (#59), never a status row: the
        commit, rollback or closed connection that ends the transaction --
        including a worker killed mid-run -- releases it, so it cannot go
        stale. The caller must keep the session open, and must not commit
        it, for as long as the work it guards runs."""
        return bool(
            await self._s.scalar(
                select(func.pg_try_advisory_xact_lock(
                    func.hashtextextended(f"stage_run:{artifact_key}", 0)
                ))
            )
        )

    async def finish_run(self, run_id: str, output_hash: str, artifact_key: str) -> None:
        run = await self._s.get(StageRun, run_id)
        assert run is not None
        await self.lock_document(run.doc_id)
        run.status, run.output_hash, run.artifact_key = "done", output_hash, artifact_key
        run.updated_at = func.clock_timestamp()
        await self._s.flush()

    async def fail_run(self, run_id: str, error: str) -> None:
        run = await self._s.get(StageRun, run_id)
        assert run is not None
        run.status, run.error = "failed", error
        await self._s.flush()

    async def record_ocr_usage(
        self,
        id: str,
        *,
        doc_id: str,
        stage_run_id: str,
        correlation_id: str | None,
        page_count: int,
        azure_model: str,
        duration_ms: int,
    ) -> None:
        """Usage's ledger writes the row (R10.1): same statement, same flush,
        on this session."""
        await UsageRepository(self._s).record_ocr_usage(
            id, doc_id=doc_id, stage_run_id=stage_run_id, correlation_id=correlation_id,
            page_count=page_count, azure_model=azure_model, duration_ms=duration_ms,
        )

    async def record_llm_call(
        self,
        id: str,
        *,
        usage: LlmCallUsage,
        meta: CallMeta,
        source: str,
        doc_id: str | None = None,
        stage_run_id: str | None = None,
        correlation_id: str | None = None,
        api_job_id: str | None = None,
        agent_run_id: str | None = None,
        user_id: str | None = None,
        error_kind: str | None = None,
    ) -> None:
        """One model call as a client reported it (`usage`) and its caller
        described it (`meta`). With `error_kind` it is a `failed` row: the
        policy gave up, `usage` is `ModelCallFailed.usage()` (no tokens).

        A call made outside the steps may be for a Report that was deleted meanwhile: it
        was paid for, so it is recorded without the Report."""
        if doc_id is not None and stage_run_id is None and not await self.hold_document(doc_id):
            doc_id = None
        await UsageRepository(self._s).record_llm_usage(
            id, doc_id=doc_id, stage_run_id=stage_run_id, source=source,
            correlation_id=correlation_id, model=usage.model,
            input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
            duration_ms=usage.duration_ms, api_job_id=api_job_id,
            agent_run_id=agent_run_id, user_id=user_id, attempts=usage.attempts, meta=meta,
            deployment=usage.deployment, model_version=usage.model_version,
            finish_reason=usage.finish_reason, tool_calls=usage.tool_calls,
            status=CALL_FAILED if error_kind else CALL_OK, error_kind=error_kind,
            trace_id=usage.trace_id, span_id=usage.span_id,
            # A failed call carries no usage version but its caller's meta
            # knows the pin; its cost stays None (nothing was billed).
            model_config_version=(usage.model_config_version if usage.model_config_version
                                  is not None else meta.model.version if meta.model else None),
            cost_usd=usage.cost_usd,
        )

    async def recent_llm_cost_usd(
        self, source: str, *, limit: int, prices: UsagePrices
    ) -> list[float]:
        """The USD cost (`usage_cost_usd`) of the latest `limit` calls billed
        under `source`, newest first (failed calls, which bill nothing, are
        not calls to estimate from)."""
        rows = await self._s.execute(
            select(usage_cost_usd(LlmUsageEvent, prices))
            .where(LlmUsageEvent.source == source, LlmUsageEvent.status == CALL_OK)
            .order_by(LlmUsageEvent.created_at.desc())
            .limit(limit)
        )
        return [float(usd) for usd in rows.scalars().all()]

    async def runs_for_document(self, doc_id: str) -> dict[str, RunFacts]:
        rows = (
            await self._s.execute(
                sqlalchemy.select(StageRun)
                .where(StageRun.doc_id == doc_id, StageRun.status == "done")
                .order_by(_began_at())
            )
        ).scalars().all()
        facts: dict[str, RunFacts] = {}
        for r in rows:  # later done-run for a stage overwrites the earlier
            facts[r.stage_name] = RunFacts(
                r.stage_version or 0, r.input_hash or "", r.output_hash or "")
        return facts

    async def completed_history(self, doc_id: str) -> dict[str, list[CompletedRun]]:
        """Every completed run of every stage of `doc_id`, oldest first."""
        return (await self.completed_histories([doc_id])).get(doc_id, {})

    async def completed_histories(
        self, doc_ids: Collection[str]
    ) -> dict[str, dict[str, list[CompletedRun]]]:
        """`completed_history` of each, without those that have none."""
        rows = await self._s.execute(
            select(StageRun.doc_id, StageRun.stage_name, StageRun.output_hash,
                   StageRun.artifact_key,
                   _began_at(), StageRun.updated_at, StageRun.gaps, StageRun.input_hash,
                   StageRun.stage_version, StageRun.processing_run_id)
            .where(StageRun.doc_id.in_(list(doc_ids)), StageRun.status == "done",
                   StageRun.artifact_key.is_not(None))
            .order_by(_began_at())
        )
        found: dict[str, dict[str, list[CompletedRun]]] = {}
        for (doc_id, stage, output, key, began, finished, gaps, input_hash, version,
             run_id) in rows:
            found.setdefault(doc_id, {}).setdefault(stage, []).append(
                CompletedRun(output or "", key, began, finished, gaps, input_hash or "",
                             version or 0, run_id))
        return found

    async def has_llm_call(self, id: str) -> bool:
        return await self._s.scalar(
            select(LlmUsageEvent.id).where(LlmUsageEvent.id == id)) is not None

    async def calls_behind_result(self, doc_id: str, stage_name: str) -> int:
        """How many model calls were paid for to make the latest completed result of a
        stage: those of every attempt on the same input, as one goes on where another
        stopped."""
        last = (
            select(StageRun.input_hash, StageRun.stage_version)
            .where(StageRun.doc_id == doc_id, StageRun.stage_name == stage_name,
                   StageRun.status == "done", StageRun.artifact_key.is_not(None))
            .order_by(_began_at().desc()).limit(1).subquery())
        return await self._s.scalar(
            select(func.count(LlmUsageEvent.id))
            .join(StageRun, StageRun.id == LlmUsageEvent.stage_run_id)
            .join(last, (last.c.input_hash == StageRun.input_hash)
                  & (last.c.stage_version == StageRun.stage_version))
            .where(StageRun.doc_id == doc_id, StageRun.stage_name == stage_name,
                   LlmUsageEvent.status == CALL_OK)) or 0

    async def processing_plans(self, doc_ids: Collection[str]) -> dict[str, list[list[str]]]:
        """The steps each Processing run covers, by Report."""
        if not doc_ids:
            return {}
        plans: dict[str, list[list[str]]] = {}
        for doc_id, plan in await self._s.execute(
                select(ProcessingRun.doc_id, ProcessingRun.plan)
                .where(ProcessingRun.doc_id.in_(list(doc_ids)))):
            plans.setdefault(doc_id, []).append(plan)
        return plans

    async def latest_run(self, doc_id: str, stage_name: str) -> StageRun | None:
        """The most recent run of `stage_name`, WHATEVER its status.

        Use this to answer "what is this stage doing?". To answer "give me
        this stage's output", use `latest_completed_run` -- see its docstring
        for what taking the newest row instead actually costs."""
        return (
            await self._s.execute(
                sqlalchemy.select(StageRun)
                .where(StageRun.doc_id == doc_id, StageRun.stage_name == stage_name)
                .order_by(StageRun.created_at.desc())
                .limit(1)
            )
        ).scalars().first()

    async def latest_completed_run(self, doc_id: str, stage_name: str) -> StageRun | None:
        """The most recent run of `stage_name` that PRODUCED AN ARTIFACT.

        A stage can hold several runs at once: an older `done` one with a real
        `artifact_key`, and a newer `running` or `failed` one with NULL. Asking
        for the newest row and then testing its `artifact_key` reports "no
        artifact" whenever a re-run is in flight -- even though a perfectly good
        artifact is sitting in the store, and even though the re-run may be
        about to fail and leave that artifact the only answer there is.

        MEASURED: reprocessing RIL from `basis` left `fog_mapping` with a `done`
        run and a newer `running` one. `run_stage`'s dependency read took the
        newer row, found a NULL key, and `fog_reason` died with a bare
        `AssertionError()`. The same lookup backs
        `GET /documents/{id}/artifacts/{stage}`, so the UI simultaneously showed
        "not built yet" for stages whose artifacts existed.

        Filtering on `artifact_key IS NOT NULL` as well as `status` is
        deliberate belt-and-braces: the key is what the caller actually needs,
        and a `done` row without one would be a broken invariant rather than a
        reason to hand back None from a different code path."""
        return (
            await self._s.execute(
                sqlalchemy.select(StageRun)
                .where(
                    StageRun.doc_id == doc_id,
                    StageRun.stage_name == stage_name,
                    StageRun.status == "done",
                    StageRun.artifact_key.is_not(None),
                )
                .order_by(_began_at().desc())
                .limit(1)
            )
        ).scalars().first()

    async def latest_results(
        self, doc_ids: Collection[str], stages: Collection[str]
    ) -> dict[tuple[str, str], str]:
        """By (Report, stage): where the result of `latest_completed_run` is."""
        if not doc_ids:
            return {}
        rank = func.row_number().over(
            partition_by=(StageRun.doc_id, StageRun.stage_name),
            order_by=_began_at().desc()).label("rn")
        ranked = (
            select(StageRun.doc_id, StageRun.stage_name, StageRun.artifact_key, rank)
            .where(StageRun.doc_id.in_(list(doc_ids)), StageRun.stage_name.in_(list(stages)),
                   StageRun.status == "done", StageRun.artifact_key.is_not(None)).subquery())
        rows = await self._s.execute(
            select(ranked.c.doc_id, ranked.c.stage_name, ranked.c.artifact_key)
            .where(ranked.c.rn == 1))
        return {(doc_id, stage): key for doc_id, stage, key in rows}

    async def latest_statuses(
        self, doc_ids: Collection[str]
    ) -> tuple[dict[str, dict[str, str]], set[tuple[str, str]]]:
        """By Report: the status of each stage's latest run, as `latest_runs`. And each
        (Report, stage) that has ever succeeded."""
        if not doc_ids:
            return {}, set()
        rows = await self._s.execute(
            select(StageRun.doc_id, StageRun.stage_name, StageRun.status)
            .where(StageRun.doc_id.in_(list(doc_ids)))
            .order_by(StageRun.created_at, StageRun.id))
        latest: dict[str, dict[str, str]] = {}
        succeeded: set[tuple[str, str]] = set()
        for doc_id, stage, status in rows:  # the later row wins
            latest.setdefault(doc_id, {})[stage] = status
            if status == "done":
                succeeded.add((doc_id, stage))
        return latest, succeeded

    async def completed_runs(self) -> list[StageRun]:
        """Every run, corpus-wide, that recorded an artifact -- the set of
        objects the store must hold for this database to be consistent with it
        (`fdi-mirror check`). Ordered for a deterministic report."""
        rows = (
            await self._s.execute(
                sqlalchemy.select(StageRun)
                .where(StageRun.status == "done", StageRun.artifact_key.is_not(None))
                .order_by(StageRun.doc_id, StageRun.stage_name, StageRun.created_at)
            )
        ).scalars().all()
        return list(rows)

    async def list_documents(self) -> list[Document]:
        """Every document in the corpus, ordered by id (deterministic).

        Corpus-scale note (SP-16): this materializes all documents; at 5000+ docs
        a streamed/paginated variant is the scale path, deferred with on-demand
        entity resolution (spec §6)."""
        rows = (
            await self._s.execute(sqlalchemy.select(Document).order_by(Document.id))
        ).scalars().all()
        return list(rows)

    async def latest_runs(self, doc_id: str) -> dict[str, StageRun]:
        """The latest `stage_run` per `stage_name` for this document, any status."""
        rows = (
            await self._s.execute(
                sqlalchemy.select(StageRun)
                .where(StageRun.doc_id == doc_id)
                .order_by(StageRun.created_at)
            )
        ).scalars().all()
        latest: dict[str, StageRun] = {}
        for r in rows:  # later row (by created_at) wins per stage_name
            latest[r.stage_name] = r
        return latest

    async def latest_run_status_counts(
        self, doc_ids: Sequence[str]
    ) -> dict[str, dict[str, int]]:
        """{doc_id: {status: count}} over the LATEST `stage_run` per
        (doc_id, stage_name), for every id in `doc_ids`.

        Latest-per-stage, not all-runs: a document whose `ocr` was retried
        three times must contribute one `ocr` to the summary, not three --
        otherwise a flaky stage looks like a bigger pipeline. Statuses with
        no rows are simply absent from the inner dict.

        ONE query for the whole page of documents (a `row_number()` window
        partitioned by (doc_id, stage_name)), not one per document: the
        caller is a paginated list route, and N+1 there is the difference
        between one round trip and fifty. An empty `doc_ids` short-circuits
        to `{}` without a query, same posture as `DocumentRepository.get_many`.
        """
        if not doc_ids:
            return {}
        ranked = (
            select(
                StageRun.doc_id.label("doc_id"),
                StageRun.status.label("status"),
                func.row_number()
                .over(
                    partition_by=(StageRun.doc_id, StageRun.stage_name),
                    order_by=(StageRun.created_at.desc(), StageRun.id.desc()),
                )
                .label("rn"),
            )
            .where(StageRun.doc_id.in_(list(doc_ids)))
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(ranked.c.doc_id, ranked.c.status, func.count())
                .where(ranked.c.rn == 1)
                .group_by(ranked.c.doc_id, ranked.c.status)
            )
        ).all()
        counts: dict[str, dict[str, int]] = {}
        for doc_id, status, n in rows:
            counts.setdefault(str(doc_id), {})[str(status)] = int(n)
        return counts

    async def stage_throughput(self) -> list[StageThroughput]:
        """One row per distinct `stage_name`, over the LATEST run per
        (doc_id, stage_name), ordered by name.

        The corpus-wide counterpart of `latest_run_status_counts`, which is
        keyed by document and takes a page of ids; this one has no id filter
        because `GET /analytics` is not paginated. Same latest-per-stage rule
        (see `_latest_stage_runs`).

        `median_seconds` is `percentile_cont(0.5)` over the duration of the
        runs counted as `done` ONLY -- a failed run's duration is the time it
        took to give up, which is not throughput, and a `running` run's
        `updated_at` is just "now" and would drag the median toward wall-clock
        age. The `FILTER` is what keeps those out of the ordered set; with no
        `done` runs the aggregate returns NULL, which is the contract's
        `median_seconds: null` rather than a zero that would read as "instant".

        One query with a window function, not one per stage: the number of
        distinct stages is a property of the pipeline, but the number of
        round trips should not be.
        """
        ranked = _latest_stage_runs()

        def _count(status: str) -> sqlalchemy.sql.elements.ColumnElement[int]:
            return func.count().filter(ranked.c.status == status)

        rows = (
            await self._s.execute(
                select(
                    ranked.c.stage_name,
                    _count("done"),
                    _count("running"),
                    _count("queued"),
                    _count("failed"),
                    func.percentile_cont(0.5)
                    .within_group(ranked.c.seconds)
                    .filter(ranked.c.status == "done"),
                )
                .where(ranked.c.rn == 1)
                .group_by(ranked.c.stage_name)
                .order_by(ranked.c.stage_name)
            )
        ).all()
        return [
            StageThroughput(
                name=str(name),
                done=int(done),
                running=int(running),
                queued=int(queued),
                failed=int(failed),
                median_seconds=None if median is None else float(median),
            )
            for name, done, running, queued, failed, median in rows
        ]

    async def document_outcome_counts(self) -> dict[str, int]:
        """{"complete": n, "failed": n} over the whole corpus.

        `complete` is documents whose latest `index` run is `done`: `index`
        is the pipeline's terminal stage and nothing depends on it, so it is
        the only stage whose success means the document is finished. Counting
        "all stages done" instead would mark a document complete the moment
        its first stage succeeded, since absent stages have no rows.

        `failed` is documents with at least one latest-per-stage run in
        `failed` -- latest-per-stage so a stage that failed and was
        successfully retried does not keep the document marked failed
        forever.

        `count(distinct case(...))` rather than two queries: the CASE yields
        NULL for non-matching rows and `count` ignores NULLs, so both figures
        fall out of one scan of the same ranked set. A document can be in
        both counts (a failed `ocr` retry alongside a done `index`); they are
        two independent questions, not a partition.
        """
        ranked = _latest_stage_runs()
        complete = func.count(
            distinct(
                case(
                    (
                        (ranked.c.stage_name == "index") & (ranked.c.status == "done"),
                        ranked.c.doc_id,
                    ),
                    else_=None,
                )
            )
        )
        failed = func.count(
            distinct(case((ranked.c.status == "failed", ranked.c.doc_id), else_=None))
        )
        row = (
            await self._s.execute(select(complete, failed).where(ranked.c.rn == 1))
        ).one()
        return {"complete": int(row[0]), "failed": int(row[1])}

    async def _llm_cost_by_source(
        self, prices: UsagePrices, *where: sqlalchemy.ColumnElement[bool]
    ) -> list[CostBySource]:
        """The LLM ledger rows matching `where`, totalled per `source`."""
        e = LlmUsageEvent
        rows = (
            await self._s.execute(
                select(
                    e.source,
                    func.count(),
                    func.coalesce(func.sum(e.input_tokens), 0),
                    func.coalesce(func.sum(e.output_tokens), 0),
                    func.coalesce(func.sum(e.duration_ms), 0),
                    func.coalesce(func.sum(usage_cost_usd(e, prices)), 0),
                )
                .where(*where)
                .group_by(e.source)
                .order_by(e.source)
            )
        ).all()
        return [
            CostBySource(
                source=str(source), call_count=int(count), page_count=0,
                input_tokens=int(in_tok), output_tokens=int(out_tok),
                duration_ms=int(dur), cost_usd=float(usd),
            )
            for source, count, in_tok, out_tok, dur, usd in rows
        ]

    async def _ocr_cost_source(
        self, *where: sqlalchemy.ColumnElement[bool]
    ) -> list[CostBySource]:
        """The OCR rows matching `where` as one "ocr" source, if any."""
        ocr_row = (
            await self._s.execute(
                select(
                    func.count(),
                    func.coalesce(func.sum(OcrUsageEvent.page_count), 0),
                    func.coalesce(func.sum(OcrUsageEvent.duration_ms), 0),
                ).where(*where)
            )
        ).one()
        if not ocr_row[0]:
            return []
        return [
            CostBySource(
                source="ocr", call_count=int(ocr_row[0]),
                page_count=int(ocr_row[1]), input_tokens=0, output_tokens=0,
                duration_ms=int(ocr_row[2]), cost_usd=0.0,
            )
        ]

    async def document_cost_by_source(
        self, doc_id: str, *, prices: UsagePrices
    ) -> list[CostBySource]:
        """Every source of billable usage for one document: "ocr" (if any
        ocr_usage_event rows exist) plus each distinct llm_usage_event
        `source` that has at least one row for this doc_id. `prices` price
        the LLM rows written before registry R3 (`usage_cost_usd`)."""
        return [
            *await self._ocr_cost_source(OcrUsageEvent.doc_id == doc_id),
            *await self._llm_cost_by_source(prices, LlmUsageEvent.doc_id == doc_id),
        ]

    async def step_costs(
        self, doc_ids: Collection[str], *, prices: UsagePrices
    ) -> dict[str, list[StepCallCost]]:
        """By Report: what each step's model calls cost, one entry per input."""
        if not doc_ids:
            return {}
        in_run = StageRun.processing_run_id.is_not(None)
        rows = await self._s.execute(
            select(LlmUsageEvent.doc_id, StageRun.stage_name, in_run, *_call_cost(prices))
            .join(StageRun, StageRun.id == LlmUsageEvent.stage_run_id)
            .where(LlmUsageEvent.doc_id.in_(list(doc_ids)), LlmUsageEvent.status == CALL_OK)
            .group_by(LlmUsageEvent.doc_id, StageRun.stage_name, in_run, StageRun.input_hash))
        costs: dict[str, list[StepCallCost]] = {}
        for doc_id, stage, owned, calls, usd, tokens_in, tokens_out in rows:
            costs.setdefault(str(doc_id), []).append(StepCallCost(
                stage=stage, in_run=bool(owned), calls=int(calls), cost_usd=float(usd),
                input_tokens=int(tokens_in), output_tokens=int(tokens_out)))
        return costs

    async def usual_step_costs(self, *, prices: UsagePrices) -> dict[str, list[CallCost]]:
        """By step, an entry for each result of every Report there is. Reads the whole
        ledger."""
        rows = await self._s.execute(
            select(StageRun.stage_name, *_call_cost(prices))
            .join(StageRun, StageRun.id == LlmUsageEvent.stage_run_id)
            .where(LlmUsageEvent.doc_id.is_not(None), LlmUsageEvent.status == CALL_OK)
            .group_by(LlmUsageEvent.doc_id, StageRun.stage_name, StageRun.input_hash))
        costs: dict[str, list[CallCost]] = {}
        for stage, calls, usd, tokens_in, tokens_out in rows:
            costs.setdefault(stage, []).append(CallCost(
                calls=int(calls), cost_usd=float(usd),
                input_tokens=int(tokens_in), output_tokens=int(tokens_out)))
        return costs

    async def ocr_pages(
        self, doc_ids: Collection[str]
    ) -> tuple[dict[str, int], dict[str, int]]:
        """By Report: its pages as OCR read them (as `page_count`), and the pages that were
        paid for before there were Processing runs."""
        if not doc_ids:
            return {}, {}
        rows = (await self._s.execute(
            select(OcrUsageEvent.doc_id,
                   func.max(OcrUsageEvent.page_count).filter(OcrUsageEvent.uncertain.is_(False)),
                   func.sum(OcrUsageEvent.page_count).filter(
                       StageRun.processing_run_id.is_(None)))
            .outerjoin(StageRun, StageRun.id == OcrUsageEvent.stage_run_id)
            .where(OcrUsageEvent.doc_id.in_(list(doc_ids))).group_by(OcrUsageEvent.doc_id))).all()
        return ({str(doc_id): int(read) for doc_id, read, _ in rows if read is not None},
                {str(doc_id): int(paid) for doc_id, _, paid in rows if paid is not None})

    async def document_usage_events(
        self, doc_id: str, *, prices: UsagePrices
    ) -> list[UsageEventRecord]:
        """Every individual OCR/LLM call for one document, newest first --
        the raw per-call detail document_cost_by_source aggregates over.
        Costing feature drill-down (spec sec 6's deferred "raw per-call
        event listing endpoint")."""
        ocr_rows = (
            await self._s.execute(
                select(OcrUsageEvent).where(OcrUsageEvent.doc_id == doc_id)
            )
        ).scalars().all()
        llm_rows = (
            await self._s.execute(
                select(LlmUsageEvent, usage_cost_usd(LlmUsageEvent, prices))
                .where(LlmUsageEvent.doc_id == doc_id)
            )
        ).all()
        events: list[UsageEventRecord] = [
            UsageEventRecord(
                id=r.id, kind="ocr", source="ocr", model=r.azure_model,
                page_count=r.page_count, input_tokens=0, output_tokens=0,
                duration_ms=r.duration_ms, stage_run_id=r.stage_run_id,
                correlation_id=r.correlation_id, created_at=r.created_at,
                cost_usd=0.0,
            )
            for r in ocr_rows
        ] + [
            UsageEventRecord(
                id=r.id, kind="llm", source=r.source, model=r.model,
                page_count=0, input_tokens=r.input_tokens,
                output_tokens=r.output_tokens, duration_ms=r.duration_ms,
                stage_run_id=r.stage_run_id, correlation_id=r.correlation_id,
                created_at=r.created_at, cost_usd=float(usd),
            )
            for r, usd in llm_rows
        ]
        events.sort(key=lambda e: e["created_at"], reverse=True)
        return events

    async def job_cost_by_source(
        self, api_job_id: str, *, prices: UsagePrices
    ) -> list[CostBySource]:
        """Every LLM usage source one API job spent on, whatever document (or
        none, for /ask) it touched. Keyed by the job, never its correlation
        id: that is caller-supplied, so two Invitees' jobs can share one. OCR
        is not included: no API job runs OCR inline."""
        return await self._llm_cost_by_source(prices, LlmUsageEvent.api_job_id == api_job_id)

    async def run_cost_by_source(
        self, agent_run_id: str, *, prices: UsagePrices
    ) -> list[CostBySource]:
        """Every LLM usage source one Agent run spent on (S6) -- the same
        shape as `job_cost_by_source`, keyed by the run."""
        return await self._llm_cost_by_source(
            prices, LlmUsageEvent.agent_run_id == agent_run_id)

    async def corpus_cost_totals(self, *, prices: UsagePrices) -> CorpusCostTotals:
        """Every billable event corpus-wide, including /ask's doc_id=NULL
        rows -- the "grand total" figure for GET /analytics."""
        ocr_total = (
            await self._s.execute(
                select(func.coalesce(func.sum(OcrUsageEvent.page_count), 0))
            )
        ).scalar_one()
        llm_totals = (
            await self._s.execute(
                select(
                    func.coalesce(func.sum(LlmUsageEvent.input_tokens), 0),
                    func.coalesce(func.sum(LlmUsageEvent.output_tokens), 0),
                    func.coalesce(func.sum(usage_cost_usd(LlmUsageEvent, prices)), 0),
                )
            )
        ).one()
        return CorpusCostTotals(
            ocr_page_count=int(ocr_total),
            llm_input_tokens=int(llm_totals[0]),
            llm_output_tokens=int(llm_totals[1]),
            llm_cost_usd=float(llm_totals[2]),
        )

    async def corpus_cost_by_source(self, *, prices: UsagePrices) -> list[CostBySource]:
        """Every source of billable usage corpus-wide (costing feature) --
        "ocr" plus each distinct llm_usage_event source, across every
        document AND /ask's doc_id=NULL rows. The corpus-wide sibling of
        document_cost_by_source (same shape, no doc_id filter)."""
        return [*await self._ocr_cost_source(), *await self._llm_cost_by_source(prices)]

    async def corpus_cost_by_document(
        self, *, prices: UsagePrices
    ) -> list[DocumentCostSummary]:
        """Raw usage totals per document, corpus-wide (costing feature) --
        the "which filings cost the most" listing. /ask's doc_id=NULL rows
        belong to no document and are excluded (they still count in
        corpus_cost_totals/corpus_cost_by_source), as do those of
        deleted Reports. Two grouped queries
        (ocr, llm) merged in Python rather than a SQL UNION, since the two
        tables measure different things (pages vs tokens) -- matches
        document_cost_by_source's own per-source merge shape, one level up."""
        ocr_totals: dict[str, int] = {
            str(doc_id): int(count)
            for doc_id, count in (
                await self._s.execute(
                    select(OcrUsageEvent.doc_id, func.sum(OcrUsageEvent.page_count))
                    .where(OcrUsageEvent.doc_id.is_not(None))
                    .group_by(OcrUsageEvent.doc_id)
                )
            ).all()
        }
        llm_totals: dict[str, tuple[int, int, float]] = {
            str(doc_id): (int(inp), int(out), float(usd))
            for doc_id, inp, out, usd in (
                await self._s.execute(
                    select(
                        LlmUsageEvent.doc_id,
                        func.sum(LlmUsageEvent.input_tokens),
                        func.sum(LlmUsageEvent.output_tokens),
                        func.sum(usage_cost_usd(LlmUsageEvent, prices)),
                    )
                    .where(LlmUsageEvent.doc_id.is_not(None))
                    .group_by(LlmUsageEvent.doc_id)
                )
            ).all()
        }
        doc_ids = set(ocr_totals) | set(llm_totals)
        if not doc_ids:
            return []
        docs = (
            await self._s.execute(select(Document).where(Document.id.in_(doc_ids)))
        ).scalars().all()
        doc_by_id = {d.id: d for d in docs}
        result: list[DocumentCostSummary] = []
        for doc_id in doc_ids:
            doc = doc_by_id.get(doc_id)
            in_tok, out_tok, usd = llm_totals.get(doc_id, (0, 0, 0.0))
            result.append(
                DocumentCostSummary(
                    doc_id=doc_id,
                    doc_key=doc.doc_key if doc else None,
                    filename=doc.filename if doc else None,
                    ocr_page_count=int(ocr_totals.get(doc_id) or 0),
                    llm_input_tokens=in_tok,
                    llm_output_tokens=out_tok,
                    llm_cost_usd=usd,
                )
            )
        return result

    async def stage_cost_totals(self, *, prices: UsagePrices) -> dict[str, CorpusCostTotals]:
        """{stage_name: totals} for every stage that cost anything: "ocr"
        (page charges) plus each stage whose LLM calls carry a stage_run_id.
        /ask and field extraction run outside run_stage, so they have no
        stage_run_id and no stage entry here -- they only ever appear in
        corpus_cost_totals. A stage with zero billable events is simply
        absent from the returned dict.

        The stage name is JOINED from stage_run rather than inferred from
        `source`. The previous version filtered on source == 'semantic_
        classify' and hardcoded the key "semantic", which reported every
        other stage's spend as zero -- and `fog_mapping`, the only stage in
        the FOG pipeline that spends money at all, is exactly such a stage.
        Joining means a new billed stage appears here on its own. Only the rows of
        a deleted Report, whose steps are gone, are told by their `source`."""
        result: dict[str, CorpusCostTotals] = {}
        ocr_total = (
            await self._s.execute(
                select(func.coalesce(func.sum(OcrUsageEvent.page_count), 0))
            )
        ).scalar_one()
        if ocr_total:
            result["ocr"] = CorpusCostTotals(
                ocr_page_count=int(ocr_total), llm_input_tokens=0, llm_output_tokens=0,
                llm_cost_usd=0.0,
            )
        stage = func.coalesce(
            StageRun.stage_name, case(_STAGE_OF_SOURCE, value=LlmUsageEvent.source))
        by_stage = (
            await self._s.execute(
                select(
                    stage,
                    func.coalesce(func.sum(LlmUsageEvent.input_tokens), 0),
                    func.coalesce(func.sum(LlmUsageEvent.output_tokens), 0),
                    func.coalesce(func.sum(usage_cost_usd(LlmUsageEvent, prices)), 0),
                )
                .outerjoin(StageRun, LlmUsageEvent.stage_run_id == StageRun.id)
                .where(stage.is_not(None))
                .group_by(stage)
            )
        ).all()
        for stage_name, in_tok, out_tok, usd in by_stage:
            if not in_tok and not out_tok:
                continue
            prior = result.get(stage_name)
            result[stage_name] = CorpusCostTotals(
                ocr_page_count=prior["ocr_page_count"] if prior else 0,
                llm_input_tokens=int(in_tok),
                llm_output_tokens=int(out_tok),
                llm_cost_usd=float(usd),
            )
        return result
