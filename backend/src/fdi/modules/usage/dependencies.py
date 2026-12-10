"""Usage's request-scoped dependencies (ruling R3.7). Moved out of
`fdi.api.deps`."""

from typing import Annotated

from fastapi import Depends, Request

from fdi.modules.usage.service import SpendCap


def get_spend_cap(request: Request) -> SpendCap | None:
    """The per-Invitee daily spend cap (S10), `app.state.spend_cap`, which the
    composition root sets from the limits it builds (R23.1). None: no cap."""
    cap: SpendCap | None = request.app.state.spend_cap
    return cap


SpendCapDep = Annotated[SpendCap | None, Depends(get_spend_cap)]
