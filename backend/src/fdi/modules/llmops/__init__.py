"""llmops: the prompt and model registry (seed, resolver, gate, promotion), its
admin API's shared request glue, and the pure LLM-ops rules in `domain` (the
eval gate, model list prices, run quality).

The public API of this module: what other modules use, and nothing more. Never
ORM models, never routers (the composition root imports `router` directly).
`fdi.modules.llmops.domain` is public too.

The names load on first use (PEP 562, the default template since R12.1; retrofitted
in Task 19), not when the package is imported, so importing a submodule (its
`domain`, its `models`) never pulls in the whole module.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fdi.modules.llmops.dependencies import (
        REGISTRY_REFUSALS,
        KindPath,
        LlmRegistryDep,
        draft_of,
        refuse_drafting_in_prod,
        registry_refused,
    )
    from fdi.modules.llmops.domain.gate import (
        ABANDONED,
        EVAL_DEADLINE_SECONDS,
        UNFINISHED,
    )
    from fdi.modules.llmops.repository import (
        LlmEvalRunRepository,
        LlmRegistryRepository,
        eval_past_deadline,
    )
    from fdi.modules.llmops.services.registry.gate import (
        GateRefused,
        NotAdmin,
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
    from fdi.modules.llmops.services.registry.seed import (
        resolve_code_revision,
        seed_registry,
    )

_EXPORTS: dict[str, str] = {
    "REGISTRY_REFUSALS": "fdi.modules.llmops.dependencies",
    "KindPath": "fdi.modules.llmops.dependencies",
    "LlmRegistryDep": "fdi.modules.llmops.dependencies",
    "draft_of": "fdi.modules.llmops.dependencies",
    "refuse_drafting_in_prod": "fdi.modules.llmops.dependencies",
    "registry_refused": "fdi.modules.llmops.dependencies",
    "ABANDONED": "fdi.modules.llmops.domain.gate",
    "EVAL_DEADLINE_SECONDS": "fdi.modules.llmops.domain.gate",
    "UNFINISHED": "fdi.modules.llmops.domain.gate",
    "LlmEvalRunRepository": "fdi.modules.llmops.repository",
    "LlmRegistryRepository": "fdi.modules.llmops.repository",
    "eval_past_deadline": "fdi.modules.llmops.repository",
    "GateRefused": "fdi.modules.llmops.services.registry.gate",
    "NotAdmin": "fdi.modules.llmops.services.registry.gate",
    "PromotionRefused": "fdi.modules.llmops.services.registry.promotion",
    "export_approved": "fdi.modules.llmops.services.registry.promotion",
    "import_approved": "fdi.modules.llmops.services.registry.promotion",
    "RETIRED_PRICE_WINDOW_SECONDS": "fdi.modules.llmops.services.registry.resolver",
    "LlmRegistry": "fdi.modules.llmops.services.registry.resolver",
    "Overrides": "fdi.modules.llmops.services.registry.resolver",
    "PinnedVersions": "fdi.modules.llmops.services.registry.resolver",
    "fallback_versions": "fdi.modules.llmops.services.registry.resolver",
    "raw_dsn": "fdi.modules.llmops.services.registry.resolver",
    "MODEL_SUBJECT": "fdi.modules.llmops.services.registry.rules",
    "PROMPT_SUBJECT": "fdi.modules.llmops.services.registry.rules",
    "draft_fingerprint": "fdi.modules.llmops.services.registry.rules",
    "live_model_prices": "fdi.modules.llmops.services.registry.rules",
    "operation_for": "fdi.modules.llmops.services.registry.rules",
    "resolve_code_revision": "fdi.modules.llmops.services.registry.seed",
    "seed_registry": "fdi.modules.llmops.services.registry.seed",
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
