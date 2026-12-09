"""The `llm_eval` API job, registered with the generic job runner."""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from fdi.modules.evaluation.services.llm_eval.common import EvalServices
from fdi.modules.evaluation.services.llm_eval.run import run_eval
from fdi.modules.jobs import (
    JobHandlerRegistry,
    JobRef,
    JobRejected,
)
from fdi.modules.llmops import LlmEvalRunRepository

# --------------------------------------------------------------------------
# The `llm_eval` API job (registry R4; R3.2: registered with the generic job
# runner).
# --------------------------------------------------------------------------


class LlmEvalJobServices(Protocol):
    """The slice of a job's services an `llm_eval` job reads."""

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]: ...
    # What an `llm_eval` job runs with; None fails such a job.
    @property
    def llm_eval(self) -> EvalServices | None: ...


async def _llm_eval(params: dict[str, object], services: LlmEvalJobServices,
                    ref: JobRef) -> object:
    """An eval of a registry draft (registry R4, `fdi.modules.evaluation.services.llm_eval`).
    The eval's outcome -- passed, a regression, or no verdict -- is on its
    `llm_eval_run` row; the job succeeds once that is recorded. A child job
    (one side of one S1 item) is finished by its Agent run, never here."""
    if "side" in params:  # a child job: {eval_id, parent_job_id, side, item_id}
        raise JobRejected("an llm_eval child job is executed by its Agent run")
    if services.llm_eval is None:
        raise JobRejected("llm_eval is not configured on this worker")
    eval_id = str(params["eval_id"])
    await run_eval(eval_id, services.llm_eval, lease=ref.lease)
    async with services.session_factory() as s:
        row = await LlmEvalRunRepository(s).get(eval_id)
        status, error = (row.status, row.error) if row is not None else (None, None)
        await s.rollback()
    return {"eval_id": eval_id, "status": status, "error": error}


def register_job_handlers(registry: JobHandlerRegistry) -> None:
    registry.register("llm_eval", _llm_eval)
