"""llmops: the prompt and model registry (seed, resolver, gate, promotion), its
admin API's shared request glue, and the pure LLM-ops rules in `domain` (the
eval gate, model list prices, run quality).

The public API of this module: what other modules use, and nothing more. Never
ORM models, never routers (the composition root imports `router` directly).
`fdi.modules.llmops.domain` is public too.
"""

from fdi.modules.llmops.dependencies import (
    REGISTRY_REFUSALS,
    KindPath,
    LlmRegistryDep,
    draft_of,
    refuse_drafting_in_prod,
    registry_refused,
)
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.registry.eval_runs import LlmEvalRunRepository
from fdi.modules.llmops.services.registry.gate import (
    ABANDONED,
    EVAL_DEADLINE_SECONDS,
    UNFINISHED,
    GateRefused,
    NotAdmin,
    eval_past_deadline,
)
from fdi.modules.llmops.services.registry.promotion import (
    PromotionRefused,
    export_approved,
    import_approved,
)
from fdi.modules.llmops.services.registry.resolver import (
    RETIRED_PRICE_WINDOW_SECONDS,
    LlmRegistry,
    Overrides,
    PinnedVersions,
    fallback_versions,
    raw_dsn,
)
from fdi.modules.llmops.services.registry.rules import (
    MODEL_SUBJECT,
    PROMPT_SUBJECT,
    draft_fingerprint,
    live_model_prices,
    operation_for,
)
from fdi.modules.llmops.services.registry.seed import resolve_code_revision, seed_registry

__all__ = [
    "ABANDONED",
    "EVAL_DEADLINE_SECONDS",
    "MODEL_SUBJECT",
    "PROMPT_SUBJECT",
    "REGISTRY_REFUSALS",
    "RETIRED_PRICE_WINDOW_SECONDS",
    "UNFINISHED",
    "GateRefused",
    "KindPath",
    "LlmRegistry",
    "LlmRegistryDep",
    "LlmEvalRunRepository",
    "LlmRegistryRepository",
    "NotAdmin",
    "Overrides",
    "PinnedVersions",
    "PromotionRefused",
    "draft_fingerprint",
    "draft_of",
    "eval_past_deadline",
    "export_approved",
    "fallback_versions",
    "import_approved",
    "live_model_prices",
    "operation_for",
    "raw_dsn",
    "refuse_drafting_in_prod",
    "registry_refused",
    "resolve_code_revision",
    "seed_registry",
]
