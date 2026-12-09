"""evaluation: measuring FDI. The T5 eval runner (candidates scored over a
ground-truth dataset version, its `eval` job, `/eval` and the leaderboard), the
registry's `llm_eval` job (a draft prompt or model against live, over the S1
benchmark or the FOG mapping, with its draft-eval routes), and the pure scoring
in `domain/` (benchmark, answer and retrieval scoring, the LLM judge, ground-truth
scoring, eval cost).

evaluation is the highest module: it runs the supervisor, the stages and the
scoring, and no module imports it. So its public API is the composition root's
boot surface, nothing more: the built-in candidate registry (`CANDIDATES`,
`CandidateRegistry`, `register_candidates`, which `fdi.workers.composition`
fills and the API puts on `app.state`) and `EvalServices` (what the worker
builds for an `llm_eval` job) -- as retrieval and facts export their
`register_erase_hooks`. Never ORM models, never routers (the composition root
imports `routers.*` directly). The pure domain is public through
`fdi.modules.evaluation.domain`.

The names load on first use (PEP 562, the default template since R12.1), not
when the package is imported: importing any `fdi.modules.evaluation.domain`
module runs this `__init__` first, and loading the `llm_eval` job eagerly would
make every pure scoring import pull in sqlalchemy and every lower module's
services. No lower module reads evaluation's models.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # What an `llm_eval` job runs with (built by the worker).
    from fdi.modules.evaluation.services.llm_eval.common import EvalServices

    # The built-in eval candidates' registry and its boot registration.
    from fdi.modules.evaluation.services.runner import (
        CANDIDATES,
        CandidateRegistry,
        register_candidates,
    )

_EXPORTS: dict[str, str] = {
    "CANDIDATES": "fdi.modules.evaluation.services.runner",
    "CandidateRegistry": "fdi.modules.evaluation.services.runner",
    "register_candidates": "fdi.modules.evaluation.services.runner",
    "EvalServices": "fdi.modules.evaluation.services.llm_eval.common",
}


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """The public names even before first use (`dir()` would otherwise miss them)."""
    return sorted(set(globals()) | set(__all__))


__all__ = [
    # the built-in eval candidates' registry and its boot registration
    "CANDIDATES",
    "CandidateRegistry",
    "register_candidates",
    # what an `llm_eval` job runs with
    "EvalServices",
]
