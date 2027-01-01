"""Publishing seam for the Financial facts task.

`api` and `workers` are independent siblings, so a route cannot import a task. It
depends on this, and `fdi.lifespan`, the composition root, puts the task in: the single
edge `.importlinter` exempts.

Celery ships no types, so a task is `Any` to mypy and satisfies every Protocol: the one
below states what the seam needs, and the tests, not mypy, check that a task has it.
`args` and `kwargs` are `Task.apply_async`'s own parameter names. It takes `**options`
too, so a misspelled one would be accepted in silence, and the task published with no
arguments.

The steps of a Report are sent from Postgres instead:
`fdi.modules.documents.services.dispatching`.
"""

from typing import Protocol


class TaskSender(Protocol):
    """The slice of a Celery task this seam needs: publish, ignore the handle.

    The return is `object`, not Celery's `AsyncResult`, so that this module states
    no dependency on Celery's result API -- and so that a caller cannot start
    reaching through the dispatcher for one.
    """

    def apply_async(self, args: list[str], kwargs: dict[str, str]) -> object: ...


class FactProjectionDispatcher:
    """Publishes a Financial fact re-projection of one Report (S5): after an
    Invitee re-files it under another Company or corrects its Fiscal year,
    its Observations carry the old Company and Fiscal year until it runs."""

    def __init__(self, task: TaskSender) -> None:
        self._task = task

    def dispatch(self, doc_id: str, correlation_id: str) -> None:
        self._task.apply_async(args=[doc_id], kwargs={"correlation_id": correlation_id})
