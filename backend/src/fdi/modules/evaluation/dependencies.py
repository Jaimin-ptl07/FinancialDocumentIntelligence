"""Evaluation's request-scoped dependencies (ruling R3.7). Moved out of
`fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.modules.evaluation.services.runner import CandidateRegistry


def get_candidates(request: Request) -> CandidateRegistry:
    """The eval candidate registry lifespan put on `app.state`; it is filled
    at boot by `fdi.workers.composition` (`register_candidates`)."""
    candidates: CandidateRegistry = request.app.state.candidates
    return candidates


CandidatesDep = Annotated[CandidateRegistry, Depends(get_candidates)]
