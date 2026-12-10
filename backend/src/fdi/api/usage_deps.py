"""Usage's request-scoped dependencies (ruling R3.7). Moved out of
`fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.pipeline.spend import SpendCap


def get_spend_cap(request: Request) -> SpendCap | None:
    """The per-Invitee daily spend cap (S10) of the limits lifespan built
    (`app.state.rate_limits.spend`). None: no cap. Read off the limits
    without naming them: they are jobs' admission rules, above usage in
    the module order."""
    cap: SpendCap | None = request.app.state.rate_limits.spend
    return cap


SpendCapDep = Annotated[SpendCap | None, Depends(get_spend_cap)]
