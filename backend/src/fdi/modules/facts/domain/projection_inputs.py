"""Which results of a Report one projection is made from. Pure."""

from collections.abc import Mapping, Sequence
from typing import Final

from fdi.modules.documents.domain.run_facts import CompletedRun

# The artifacts a projection reads.
PROJECTION_STAGES: Final = ("fog_objects", "fog_mapping", "fog_reason", "ocr")


def projection_runs(
    history: Mapping[str, Sequence[CompletedRun]]
) -> dict[str, CompletedRun | None]:
    """The latest reasoning, and the results it was made from. Newer ones may be there
    while the Report is being read again (#175), and mixed with the older reasoning they
    would give figures that no reading ever had."""
    reasonings = history.get("fog_reason")
    reasoning = reasonings[-1] if reasonings else None
    objects = _read_by(reasoning, history.get("fog_objects"))
    return {
        "fog_objects": objects,
        "fog_mapping": _read_by(reasoning, history.get("fog_mapping")),
        "fog_reason": reasoning,
        "ocr": _read_by(objects, history.get("ocr")),
    }


def _read_by(
    reader: CompletedRun | None, runs: Sequence[CompletedRun] | None
) -> CompletedRun | None:
    if not runs or reader is None:
        return runs[-1] if runs else None
    return next((r for r in reversed(runs) if r.finished_at <= reader.began_at), runs[0])
