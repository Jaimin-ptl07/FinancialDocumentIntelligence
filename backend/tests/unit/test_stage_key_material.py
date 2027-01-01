"""A stage whose behaviour depends on an injected SERVICE must fold that service
into its cache key, or the framework serves a stale artifact forever."""

import inspect
import re

import pytest

from fdi.modules.documents import REGISTRY, is_effect
from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT
from fdi.modules.documents.stages.semantic import SemanticStage
from fdi.modules.facts import FogMappingStage, FogReasonStage
from fdi.modules.facts.domain.fog.mapping import MAP_PROMPT
from fdi.modules.llmops.services.resolver import PinnedVersions
from fdi.shared.llm.call import ModelChoice, Operation, Prompt

SCHEMA_READERS = (FogMappingStage, FogReasonStage)


@pytest.mark.parametrize("cls", SCHEMA_READERS)
def test_a_schema_change_changes_the_key_material(cls):
    stage = cls()
    a = stage.key_material({"schema": {"modules": [{"module_id": "pl"}]}})
    b = stage.key_material({"schema": {"modules": [{"module_id": "bs"}]}})
    assert a and b and a != b


@pytest.mark.parametrize("cls", SCHEMA_READERS)
def test_the_same_schema_yields_identical_key_material(cls):
    """Otherwise every run misses the cache and re-bills the only paid stage."""
    stage = cls()
    schema = {"modules": [{"module_id": "pl", "retrieval_units": []}]}
    assert stage.key_material({"schema": schema}) == stage.key_material({"schema": schema})


@pytest.mark.parametrize("cls", SCHEMA_READERS)
def test_key_material_does_not_depend_on_dict_ordering(cls):
    stage = cls()
    a = stage.key_material({"schema": {"a": 1, "b": 2}})
    b = stage.key_material({"schema": {"b": 2, "a": 1}})
    assert a == b


@pytest.mark.parametrize("cls", SCHEMA_READERS)
def test_an_absent_schema_yields_stable_empty_material(cls):
    assert cls().key_material({}) == cls().key_material({})


@pytest.mark.parametrize("cls", SCHEMA_READERS)
def test_key_material_never_raises_on_a_junk_service_bag(cls):
    for bag in ({}, {"schema": None}, {"schema": "not a mapping"}, {"schema": [1, 2]}):
        assert isinstance(cls().key_material(bag), str)


def test_both_schema_readers_agree_on_the_same_schema():
    """They read ONE service, so they must invalidate on the SAME edit. If they
    ever disagree, one of them can be re-keyed by a schema change while the
    other keeps serving output computed under the previous taxonomy."""
    schema = {"modules": [{"module_id": "pl"}]}
    assert FogMappingStage().key_material({"schema": schema}) == (
        FogReasonStage().key_material({"schema": schema})
    )


# Services that are CONNECTIONS or SINKS, not data. Their identity is a live
# client object or an accumulator, and hashing it would mean either a constant
# (useless) or an address (a cache miss every run). A stage reading only these
# is correctly exempt from key_material.
#
# `still_ours` is a CONTROL CALLBACK: it raises if the worker has lost its step,
# and returns nothing. It can stop a stage, not change what it makes.
#
# Known residual risk, recorded rather than hidden: `embedder` and `ocr` carry
# a MODEL choice that does change their stage's output. That choice comes from
# Settings and changes only on redeploy, so it is not per-run cache poisoning,
# but swapping the embedding model without bumping EmbeddingStage.version WOULD
# serve vectors from the old model. Out of scope here; see the FOG review list.
NON_DATA_SERVICES = frozenset(
    {"embedder", "extractor", "graph_store", "ocr", "semantic", "still_ours", "usage",
     "vector_store"}
)

_SERVICE_READ = re.compile(r"""services(?:\.get\(|\[)["']([a-z_]+)["']""")


def test_every_stage_reading_a_DATA_service_declares_key_material():
    """The rule, enforced over the WHOLE registry rather than the one stage
    that happened to break it.

    `run.py` derives input_hash from each dependency's OUTPUT hash, so a
    service is invisible to the cache key unless the stage names it. A stage
    reading a data-valued service without a key_material serves output computed
    under the old data forever -- `fog_reason` did exactly this with the
    taxonomy schema, while its own module docstring stated the principle.

    Failing here means one of two things, and BOTH need a human decision: the
    stage reads new data and must declare it, or the service is a client/sink
    and belongs in NON_DATA_SERVICES with a reason."""
    offenders = {}
    for stage in REGISTRY.all().values():
        if is_effect(stage):
            continue  # it always runs: no stored result of it is ever used
        try:
            source = inspect.getsource(type(stage).run)
        except (OSError, TypeError):  # pragma: no cover - defensive
            continue
        data_services = set(_SERVICE_READ.findall(source)) - NON_DATA_SERVICES
        if data_services and not callable(getattr(stage, "key_material", None)):
            offenders[stage.name] = sorted(data_services)
    assert offenders == {}


# --- registry R2 (#118, spec sec 5.3): the pinned prompt and model --------
#
# A model-calling stage's key must move when its pinned prompt or model
# config does -- but stay byte-identical for the seeded versions, so deploying
# the registry re-pays nothing.

LLM_STAGES = [(SemanticStage, CLASSIFY_PROMPT, Operation.SEMANTIC_CLASSIFY),
              (FogMappingStage, MAP_PROMPT, Operation.FOG_MAPPING)]
_SCHEMA = {"modules": [{"module_id": "pl"}]}


def _pin(prompt: Prompt, op: Operation, model_version: int | None = 1, *,
         prompt_seed: bool = True, model_seed: bool = True) -> PinnedVersions:
    """A pin as the resolver builds it: whether each entry's row is a seed
    row is the row's origin, not a comparison with the code."""
    models = {} if model_version is None else {op.value: ModelChoice(
        model_version, "dep", "gpt", 0.0, 2.0, 8.0)}
    return PinnedVersions(
        prompts={prompt.name: prompt}, models=models,
        off_seed_prompts=frozenset() if prompt_seed else frozenset({prompt.name}),
        off_seed_models=frozenset() if model_seed else frozenset({op.value}))


@pytest.mark.parametrize(("cls", "code", "op"), LLM_STAGES)
def test_seeded_versions_leave_the_key_material_unchanged(cls, code, op):
    stage = cls()
    today = stage.key_material({"schema": _SCHEMA})
    for pinned in (_pin(code, op), _pin(code, op, model_version=None)):
        assert stage.key_material({"schema": _SCHEMA, "llm_pinned": pinned}) == today


@pytest.mark.parametrize(("cls", "code", "op"), LLM_STAGES)
def test_an_off_seed_prompt_or_model_changes_the_key_material(cls, code, op):
    stage = cls()
    today = stage.key_material({"schema": _SCHEMA})
    newer = Prompt(code.name, code.version + 1, code.text + "\nA newer rule.")
    by_prompt = stage.key_material({"schema": _SCHEMA,
                                    "llm_pinned": _pin(newer, op, prompt_seed=False)})
    by_model = stage.key_material({"schema": _SCHEMA, "llm_pinned": _pin(
        code, op, model_version=2, model_seed=False)})
    assert len({today, by_prompt, by_model}) == 3
    assert f"{newer.hash}:1" in by_prompt and f"{code.hash}:2" in by_model


@pytest.mark.parametrize(("cls", "code", "op"), LLM_STAGES)
def test_an_approved_version_the_code_caught_up_with_still_rekeys(cls, code, op):
    """The default code-change path: the code bumps to v1, its code draft is
    approved. The pin now EQUALS the code, yet it is not the seed row -- the
    v0 key must not serve it."""
    stage = cls()
    today = stage.key_material({"schema": _SCHEMA})
    caught_up = Prompt(code.name, code.version, code.text)  # identical to the code
    material = stage.key_material({"schema": _SCHEMA,
                                   "llm_pinned": _pin(caught_up, op, prompt_seed=False)})
    assert material != today and f"{caught_up.hash}:1" in material


@pytest.mark.parametrize(("cls", "code", "op"), LLM_STAGES)
def test_a_seed_row_the_code_drifted_from_keeps_the_seed_key(cls, code, op):
    """Prod after a prompt-editing deploy: live is still the seed row, whose
    text the code no longer has. Nothing re-pays."""
    stage = cls()
    old_seed = Prompt(code.name, code.version, code.text + "\nThe text before the deploy.")
    pinned = _pin(old_seed, op)
    assert stage.key_material({"schema": _SCHEMA, "llm_pinned": pinned}) == (
        stage.key_material({"schema": _SCHEMA}))


@pytest.mark.parametrize(("cls", "code", "op"), LLM_STAGES)
def test_an_outage_fallback_never_writes_under_the_seed_key(cls, code, op):
    """The resolver's outage fallback serves the CODE text, which may not be
    what the seed row holds (prod drift, a pending code draft): it is keyed
    off-seed. A runtime with no registry at all keeps today's key."""
    from fdi.core.config import Settings
    from fdi.modules.agents.runtime.specs import code_versions
    from fdi.modules.llmops.services.resolver import degraded_versions, fallback_versions
    from fdi.workers.composition import ALL_PROMPTS

    settings = Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db",
        broker_url="amqp://guest:guest@h:5672/%2F", result_backend="redis://h:6379/0",
        s3_endpoint="h:9000", s3_access_key="ak", s3_secret_key="sk", auth_secret="x" * 40)
    stage = cls()
    today = stage.key_material({"schema": _SCHEMA})
    degraded = degraded_versions(fallback_versions(settings, ALL_PROMPTS))
    material = stage.key_material({"schema": _SCHEMA, "llm_pinned": degraded})
    assert material != today and f"{code.hash}:0" in material
    assert stage.key_material({"schema": _SCHEMA,
                               "llm_pinned": code_versions(ALL_PROMPTS)}) == today
    assert stage.key_material({"schema": _SCHEMA,
                               "llm_pinned": fallback_versions(settings, ALL_PROMPTS)}) == today
