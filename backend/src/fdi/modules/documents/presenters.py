"""What a Retry that cannot be made answers, on the Report's page and in a Batch."""

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException

from fdi.modules.documents.services.processing import HeldByBatch, ReportBusy
from fdi.modules.documents.services.report_retry import CostNotAccepted, NothingToRetry


def no_report(doc_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"report {doc_id} not found")


@contextmanager
def retry_refusals(
    doc_id: str, *, passing: tuple[type[Exception], ...] = ()
) -> Iterator[None]:
    """409 with a `reason`, or 404. `passing`: what somebody else answers."""
    try:
        yield
    except passing:
        raise
    except CostNotAccepted as exc:
        raise _conflict("cost_not_accepted", "the cost of this Retry has to be accepted first",
                        processing=exc.processing) from exc
    except HeldByBatch as exc:
        raise _conflict("in_batch", str(exc)) from exc
    except ReportBusy as exc:
        raise _conflict("being_processed", "this Report is being processed already") from exc
    except NothingToRetry as exc:
        raise _conflict(
            "nothing_to_retry", "nothing in this Report needs to be retried") from exc
    except ValueError as exc:  # the Report, or the run to retry, was deleted
        raise no_report(doc_id) from exc


def _conflict(reason: str, message: str, **more: object) -> HTTPException:
    return HTTPException(
        status_code=409, detail={"message": message, "reason": reason} | more)
