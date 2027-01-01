"""The lanes steps run in: which queue a step goes to, and how many may be at work there
(E2 spec §4.5). Pure.

Everything uses one lane unless `FDI_SPLIT_LANES` is on. Then the steps that wait for
Azure have a lane of their own, and a long one never keeps a short one out."""

from dataclasses import dataclass
from typing import Final

from fdi.modules.documents.domain.batch import batch_share
from fdi.modules.documents.domain.health import PAID_STAGES

# The queue of the one lane. It carries API jobs too, and so is read in any case.
SHARED_QUEUE: Final = "celery"
AZURE_QUEUE: Final = "fdi.azure"
STEPS_QUEUE: Final = "fdi.steps"

# The name of the two locks that dispatchers and claims take, one for all lanes: processes
# that do not agree on the setting, as while it is being changed, must still wait for each
# other.
EVERY_LANE: Final = SHARED_QUEUE


@dataclass(frozen=True)
class Lane:
    """`limit`: how many steps may run or be on their way to a worker, over every Report
    and worker. `azure`: whether it takes the steps Azure charges for, or only the others;
    None for a lane that takes both."""

    queue: str
    limit: int
    azure: bool | None = None

    def takes(self, stage: str) -> bool:
        return self.azure is None or self.azure == (stage in PAID_STAGES)

    @property
    def for_batches(self) -> int:
        return batch_share(self.limit)


@dataclass(frozen=True)
class Lanes:
    """`total` is the limit of the one lane, `azure` and `steps` those of the two."""

    total: int = 2
    split: bool = False
    azure: int = 2
    steps: int = 2

    def all(self) -> tuple[Lane, ...]:
        if not self.split:
            return (Lane(SHARED_QUEUE, self.total),)
        return (Lane(AZURE_QUEUE, self.azure, azure=True),
                Lane(STEPS_QUEUE, self.steps, azure=False))

    def of(self, stage: str) -> Lane:
        """It goes by the step alone, not by the queue its message is in: one sent before the
        setting was changed counts in the lane it belongs to now."""
        return next(lane for lane in self.all() if lane.takes(stage))


def queues_beside_jobs(*, split: bool) -> tuple[str, ...]:
    """What the worker of `SHARED_QUEUE` reads as well. Without lanes that is every queue:
    messages may be left from when there were."""
    return (STEPS_QUEUE,) if split else (AZURE_QUEUE, STEPS_QUEUE)
