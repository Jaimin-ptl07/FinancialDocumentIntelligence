"""Making a stored result again that has gone (E2 spec §5.1, `missing_input`).

Only a step that costs nothing is made again, and once in a Processing run: a local one,
or one whose paid answers are all saved, which then cannot pay (`PaidCalls`). The failed
attempt that noticed keeps which ones were (`StageRun.gaps`), so neither a restart nor the
success of the step that was made again allows it a second time.

What follows such a step runs again too, and finds its own result stored. Should that have
gone as well, or its input come out different, a paid step uses the answers it has saved,
and stops instead of paying for another: nobody asked for it. Until somebody does, the
same rows say which steps those are."""

from collections.abc import Collection, Mapping
from typing import Final, cast

from sqlalchemy.ext.asyncio import AsyncSession

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.domain.health import PAID_STAGES
from fdi.modules.documents.models import ProcessingRun, StageRun
from fdi.modules.documents.pipeline.failures import FailureKind, missing_object
from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory
from fdi.modules.documents.pipeline.run import SAVED_ANSWER_STAGES
from fdi.modules.documents.repositories.paid import PaidAnswerRepository
from fdi.modules.documents.repositories.registry import RegistryRepository
from fdi.modules.documents.repositories.steps import StepRepository

_MADE_AGAIN: Final = "made_again"
_NOT_PAID_AGAIN: Final = "not_paid_again"
_TO_PAY_FOR: Final = "to_pay_for"


async def lost_results(
    store: ArtifactStore, history: RunHistory, inputs: Mapping[str, str], error: Exception
) -> frozenset[str]:
    """The stages whose result is not in the store: of the `inputs` a step was given, and
    the one that `error` names."""
    lost = {stage for stage, key in inputs.items() if not await store.exists(key)}
    if named := missing_object(error):
        lost.update(stage for stage, runs in history.items()
                    if runs[-1].artifact_key == named)
    return frozenset(lost)


async def free_from_answers(
    s: AsyncSession, doc_id: str, lost: Collection[str], history: RunHistory
) -> frozenset[str]:
    """Those of the `lost` paid results that the Report's saved answers cover. One that had
    gaps is not covered: what was missing in it has no answer."""
    covered: set[str] = set()
    for stage in SAVED_ANSWER_STAGES.intersection(lost):
        runs = history.get(stage)
        if not runs or runs[-1].gaps:
            continue
        answers = await PaidAnswerRepository(s).count(doc_id, stage)
        if answers and answers >= await RegistryRepository(s).calls_behind_result(doc_id, stage):
            covered.add(stage)
    return frozenset(covered)


async def make_again(
    steps: StepRepository, resolver: DagResolver, run: ProcessingRun, noticed_by: StageRun,
    lost: Collection[str], *, history: RunHistory, due: Collection[str],
    free: Collection[str] = (),
) -> None:
    """Have `run` make the `lost` results again, if it may. `settle_run` queues them, and
    then the step that needed them, which has a newer input. `due`: the steps the run would
    have made without this, besides `noticed_by`, which has failed by now. `free`: the paid
    results that cost nothing this time."""
    earlier = await _noted(steps, run.id, _MADE_AGAIN)
    again = set(lost) - earlier
    unsettled = resolver.unsettled(history)
    if to_pay := PAID_STAGES.intersection(lost).difference(free):
        # Only a person may ask for these, and is told first what they cost.
        noticed_by.gaps = {_TO_PAY_FOR: sorted(to_pay)}
        return
    if not again or any(
            not unsettled.isdisjoint(resolver.dependencies(name)) for name in again):
        return
    # With them goes what leads to the step, and what was current and is overtaken now.
    # Not what the Report never had: nobody asked for that.
    after = {step for name in again for step in resolver.plan(name)}
    added = {step for step in after
             if step in again or noticed_by.stage_name in resolver.plan(step)
             or step not in unsettled}
    run.plan = resolver.ordered(added.union(run.plan))
    run.requested_steps = resolver.ordered(again.union(run.requested_steps))
    noticed_by.gaps = {_MADE_AGAIN: sorted(again),
                       _NOT_PAID_AGAIN: sorted(
                           (after & PAID_STAGES) - {noticed_by.stage_name, *due})}


async def not_paid_again(steps: StepRepository, run_id: str) -> frozenset[str]:
    """The paid steps this run may only take from the store, or make from saved answers."""
    return frozenset(await _noted(steps, run_id, _NOT_PAID_AGAIN))


async def allow_paying(steps: StepRepository, run_id: str, asked_for: Collection[str]) -> None:
    """Somebody asked for these steps, whatever they cost."""
    for row in await steps.failures(run_id, FailureKind.MISSING_INPUT):
        if held := set(_names(row, _NOT_PAID_AGAIN)):
            row.gaps = {**(row.gaps or {}), _NOT_PAID_AGAIN: sorted(held - set(asked_for))}


async def _noted(steps: StepRepository, run_id: str, what: str) -> set[str]:
    return {name for row in await steps.failures(run_id, FailureKind.MISSING_INPUT)
            for name in _names(row, what)}


def to_pay_for(gaps: Mapping[str, object] | None) -> frozenset[str]:
    """Of a step that stopped: the results it has lost that cost money to make again."""
    return frozenset(cast("list[str]", (gaps or {}).get(_TO_PAY_FOR, [])))


def _names(row: StageRun, what: str) -> list[str]:
    return cast("list[str]", (row.gaps or {}).get(what, []))
