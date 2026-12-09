"""What every part of the `llm_eval` job shares: its names, limits and
errors, the services it runs with, and the state of one running eval.
Cut out of the single `llm_eval` module (Task 18); see the package
docstring."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.agents import (
    AgentClient,
    GraphSpec,
)
from fdi.modules.agents.domain.runtime import Budget
from fdi.modules.jobs import LeaseKeeper
from fdi.modules.llmops import (
    EVAL_DEADLINE_SECONDS,
    LlmRegistry,
    Overrides,
    PinnedVersions,
)
from fdi.modules.llmops.domain.gate import EvalSide
from fdi.modules.llmops.models import LlmEvalRun
from fdi.modules.usage import (
    SpendCap,
    UsagePrices,
)
from fdi.shared.llm.call import Operation

log = structlog.get_logger(__name__)

EvalKind = Literal["prompt", "model"]
Side = Literal["live", "draft"]
SIDES: Final[tuple[Side, Side]] = ("live", "draft")

EVAL_KEY_PREFIX: Final = "eval/"
EVAL_STARTED: Final = "llm_registry.eval_started"
EVAL_FINISHED: Final = "llm_registry.eval_finished"
JUDGE_SOURCE: Final = "eval_judge"
FOG_STAGE: Final = "fog_mapping"
# How many recent runs (or Reports, or judge calls) the estimate averages.
RECENT: Final = 20
# `start_eval`'s transaction-scoped advisory lock (Task 5.0): two admins
# starting an eval at once both read "no eval in flight" without it. Any
# fixed bigint; "FDIEVAD" in ASCII.
EVAL_START_LOCK: Final = 0x46444945564144
NEVER_EXERCISED: Final = "the draft was never exercised by the eval's items"
SPEND_CAP_REACHED: Final = "spend cap reached during eval"
LIVE_MOVED: Final = "live moved during eval"
# Ground-truth issuer -> the doc_key of its Report (docs/groundtruth/README.md:
# REMC's Report is historically keyed `rites-2024-25`).
ISSUER_DOC_KEYS: Final[Mapping[str, str]] = MappingProxyType(
    {"TCS": "tcs-2025-26", "RIL": "ril-2025-26", "REMC": "rites-2024-25"})

Publish = Callable[[Sequence[str]], Awaitable[None]]


class EvalRejected(ValueError):
    """The eval cannot be started; the message says why (the route's 4xx)."""


class EvalFailed(Exception):
    """The eval could not produce a verdict; the message is its `error`."""


class _LeaseGone(Exception):
    """The job's lease was lost: another worker runs this eval now, so this
    one stops and writes nothing more."""


@dataclass(frozen=True)
class EvalServices:
    """What the job body needs. The worker builds it from Settings
    (`fdi.workers.tasks`); tests from fakes.

    `publish(outbox_ids)` hands the child runs' outbox rows to the broker
    once committed (the outbox fast path); None leaves them to the relay.
    `schema` None loads the taxonomy schema as the stage worker does.
    `fog_reports` maps a ground-truth issuer to its Report's doc_key."""

    session_factory: async_sessionmaker[AsyncSession]
    store: ArtifactStore
    registry: LlmRegistry
    benchmark_dir: Path
    supervisor: GraphSpec
    base_budget: Budget
    spend_cap: SpendCap | None
    publish: Publish | None
    extractor: object | None
    judge_client: AgentClient | None
    schema: Mapping[str, object] | None
    extraction_schema_path: str
    prices: UsagePrices
    usd_to_inr: float
    code_revision: str | None
    poll_interval: float = 5.0
    child_timeout_seconds: float = 1_800.0
    fog_reports: Mapping[str, str] = field(default_factory=lambda: dict(ISSUER_DOC_KEYS))


@dataclass(frozen=True)
class EvalStarted:
    """What `start_eval` queued: the run row, and its job's outbox row id
    for the caller to publish after commit (`OutboxDispatcher.flush`)."""

    run: LlmEvalRun
    outbox_id: str


@dataclass(frozen=True)
class RecentCosts:
    """INR history the estimate averages: `item_inr` per S1 run (one side of
    one item) or per Report mapped by `fog_mapping`; `judge_inr` per judge
    call."""

    item_inr: Sequence[float]
    judge_inr: Sequence[float] = ()



@dataclass
class _Eval:
    """One run of `run_eval`: the row's facts, both pins and what it spent."""

    id: str
    kind: EvalKind
    operation: Operation
    plan: Mapping[str, object]
    include_judge: bool
    owner: str
    api_job_id: str | None
    draft: Any
    live: PinnedVersions
    draft_pin: PinnedVersions
    overrides: Overrides
    lease: LeaseKeeper | None = None
    deadline: datetime | None = None
    job_ids: list[str] = field(default_factory=list)

    def check_lease(self) -> None:
        if self.lease is not None and self.lease.lost:
            raise _LeaseGone(self.id)

    def check_deadline(self) -> None:
        if self.deadline is not None and datetime.now(UTC) >= self.deadline:
            raise EvalFailed(f"the eval ran past its {EVAL_DEADLINE_SECONDS:g}s deadline")


@dataclass
class _SideResult:
    side: EvalSide
    detail: dict[str, object]
