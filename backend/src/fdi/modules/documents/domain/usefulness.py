"""Whether a Report is of any use as it is now (E2 spec §4.2, §9). One rule: for the
outcome of a Processing run, and for what a person is told."""

from collections.abc import Mapping
from typing import Final

# The last step of search and of the figures. Each says so as a gap when it gave none.
SEARCH: Final = "index"
FIGURES: Final = "facts"

# The Company is not settled, so the Report has no figures (`facts` stores none).
UNCONFIRMED: Final = frozenset({"awaiting_confirmation", "unidentified"})


def came_to_nothing(
    results: Mapping[str, Mapping[str, object] | None], *, link_status: str | None,
    unfinished: bool,
) -> bool:
    """`results`: the gaps of each step that has one. `unfinished`: a step stopped or was
    not made. It came to nothing when it can neither be searched nor has figures, nor gets
    them once its Company is confirmed."""
    if link_status in UNCONFIRMED and FIGURES in results:
        return False
    if any(name in results and not results[name] for name in (SEARCH, FIGURES)):
        return False
    return unfinished or (SEARCH in results and FIGURES in results)
