"""Refusal mapping for the registry's draft-eval routes (R11.5), cut out of
their router (`_refused`)."""

from fastapi import HTTPException, status

from fdi.modules.evaluation.services.llm_eval.common import EvalRejected
from fdi.modules.llmops import registry_refused


def refused(exc: Exception) -> HTTPException:
    if isinstance(exc, EvalRejected):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return registry_refused(exc)
