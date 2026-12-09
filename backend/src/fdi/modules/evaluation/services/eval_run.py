"""End-to-end eval glue: load dataset -> run candidate -> persist -> aggregate.

The only orchestration layer that touches both the object store (dataset
artifacts) and Postgres (run + case-result persistence) for a single eval
run. Everything it calls is pure or already transaction-scoped; this module
owns the one `commit()`.
"""

import uuid
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.evaluation.domain.metrics import ExactMatch, Metric
from fdi.modules.evaluation.repositories.datasets import get_dataset
from fdi.modules.evaluation.repositories.eval_runs import EvalRepository
from fdi.modules.evaluation.services.runner import CANDIDATES, CandidateRegistry, run_eval
from fdi.modules.jobs import JobHandlerRegistry, JobRef, JobRejected


async def run_evaluation(
    *,
    run_id: str,
    candidate_name: str,
    dataset_name: str,
    dataset_version: int,
    session_factory: async_sessionmaker[AsyncSession],
    store: ArtifactStore,
    candidates: CandidateRegistry = CANDIDATES,
    metric: Metric | None = None,
) -> float:
    ds = await get_dataset(store, dataset_name, dataset_version)
    candidate = candidates.get(candidate_name)
    m = metric or ExactMatch()
    outcome = run_eval(candidate, ds, m)
    async with session_factory() as s:
        await EvalRepository(s).record_run(
            run_id,
            candidate.name,
            candidate.version,
            ds.name,
            ds.version,
            m.name,
            outcome,
        )
        await s.commit()
    return outcome.aggregate


# --------------------------------------------------------------------------
# The `eval` API job (T5, R3.2: registered with the generic job runner).
# --------------------------------------------------------------------------


class EvalJobServices(Protocol):
    """The slice of a job's services an `eval` job reads."""

    @property
    def session_factory(self) -> "async_sessionmaker[AsyncSession]": ...
    @property
    def store(self) -> ArtifactStore: ...
    @property
    def candidates(self) -> CandidateRegistry: ...


async def _eval(params: dict[str, object], services: EvalJobServices, ref: JobRef) -> object:
    candidate = str(params["candidate"])
    if candidate not in services.candidates.all():
        raise JobRejected(f"candidate {candidate!r} not found")
    dataset_version = params["dataset_version"]
    if not isinstance(dataset_version, int):
        raise JobRejected(f"dataset_version must be an integer, got {dataset_version!r}")
    run_id = str(uuid.uuid4())
    aggregate = await run_evaluation(
        run_id=run_id, candidate_name=candidate, dataset_name=str(params["dataset"]),
        dataset_version=dataset_version, session_factory=services.session_factory,
        store=services.store, candidates=services.candidates,
    )
    return {"run_id": run_id, "aggregate": aggregate}


def register_job_handlers(registry: JobHandlerRegistry) -> None:
    registry.register("eval", _eval)
