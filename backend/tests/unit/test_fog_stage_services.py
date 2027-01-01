"""Both new stages read ctx.services. If nothing supplies those keys they
degrade to mapping NOTHING -- silently, which is the failure mode this whole
architecture exists to eliminate."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from fdi.core.config import get_settings
from fdi.modules.facts.stages.fog_mapping import build_mapping
from tests.conftest import TEST_SIGNING_SECRET

# Registry R2: these reach fdi.workers.tasks' per-process registry resolver.
pytestmark = pytest.mark.usefixtures("reset_llm_registry")

_FOG = {
    "doc_id": "d",
    "bases": {"consolidated": {
        "statements": [], "notes": [
            {"id": "nt:consolidated:1", "ref": "1", "title": "Other expenses"}],
        "line_items": [{"id": "li:a", "parent": "nt:consolidated:1",
                        "origin": "note", "label": "Travel expenses",
                        "current": 1.0}],
        "edges": [],
    }},
}


def test_an_absent_schema_maps_nothing_and_says_so():
    """Degrading is correct; degrading INVISIBLY is not."""
    body = build_mapping(_FOG, {}, client=None, store=None)
    d = body["diagnostics"]["consolidated"]
    assert d["by_lexical"] == 0
    assert d["by_llm"] == 0
    assert d["unmapped"] == 1


def test_an_absent_client_still_runs_the_free_tiers():
    schema = {"modules": [{
        "module_id": "profit_and_loss", "statement": "profit_and_loss",
        "retrieval_units": [{"unit_id": "RU", "fields": [
            {"tag": "TCEXP", "field_name": "Travel and conveyance",
             "origin": "extracted", "aliases": ["travel expenses"]},
        ]}],
    }]}
    body = build_mapping(_FOG, schema, client=None, store=None)
    assert body["diagnostics"]["consolidated"]["by_lexical"] == 1
    assert body["diagnostics"]["consolidated"]["llm_calls"] == 0


class _FakeEngine:
    """Stands in for the real AsyncEngine `_run_step_async` builds. Never
    connects -- `dispose()` is the only thing called on it in this test, since
    `run_step` itself is monkeypatched away below."""

    async def dispose(self) -> None:
        return None


class _FakeMinio:
    """Duck-types just the two Minio calls `ArtifactStore.ensure_bucket` makes,
    so the test never opens a real socket."""

    def bucket_exists(self, bucket: str) -> bool:
        return True

    def make_bucket(self, bucket: str) -> None:
        return None


async def test_services_carry_schema_and_extractor_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proves the WIRING, not the degradation contract above: when
    `load_schema` succeeds and a configured GPT endpoint/key is available,
    `services` (the dict `_run_step_async` hands to `run_step`) carries
    both "schema" and "extractor" keys.

    `load_schema` itself is mocked -- Task 4/schema_store's own I/O
    (store-vs-seed fallback) is not this test's concern, only that
    `_run_step_async` calls it and threads its result through under the
    "schema" key `fog_mapping`/`fog_reason` read."""
    for key, value in {
        "FDI_DATABASE_URL": "postgresql+asyncpg://stub:stub@127.0.0.1:1/stub",
        "FDI_BROKER_URL": "amqp://guest:guest@localhost:5672/%2F",
        "FDI_RESULT_BACKEND": "redis://localhost:6379/0",
        "FDI_S3_ENDPOINT": "localhost:9000",
        "FDI_S3_ACCESS_KEY": "minioadmin",
        "FDI_S3_SECRET_KEY": "minioadmin",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        "FDI_GPT_ENDPOINT": "https://example.invalid",
        "FDI_GPT_KEY": "key",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()

    # Imported HERE, after the env above exists, not at module level. The
    # module-level import this replaces only ever worked by accident: it
    # builds Settings inside fdi.workers.app's module body, and the one thing
    # that satisfied Settings at COLLECTION time was pymilvus's import-time
    # load_dotenv() picking up the developer's repo-root .env -- absent on CI,
    # and insufficient the moment auth_secret became required. Same pattern
    # tests/integration/conftest.py's stub_fdi_env documents.
    import fdi.workers.composition as composition_mod
    import fdi.workers.tasks as tasks_mod

    # The engine is built by the shared composition seam (S6), not tasks.py.
    monkeypatch.setattr(composition_mod, "make_engine", lambda url: _FakeEngine())
    monkeypatch.setattr(composition_mod, "make_session_factory", lambda engine: nullcontext)

    schema_doc = {"modules": []}

    async def fake_load_schema(*, store: object, seed_path: str) -> tuple[dict, str]:
        return schema_doc, "seed"

    monkeypatch.setattr(tasks_mod, "load_schema", fake_load_schema)

    captured: dict[str, object] = {}

    async def fake_run_step(step_id: str, **kwargs: object) -> tuple[str, ...]:
        captured.update(kwargs)
        captured["bound_sessions"] = tasks_mod._TASK_SESSIONS.get()
        return ()

    class _Steps:
        def __init__(self, _session: object) -> None: ...

        async def get_step(self, step_id: str) -> object:
            return SimpleNamespace(doc_id="doc1", stage_name="fog_mapping", status="queued")

    async def nothing_to_send(self: object, *, wait: bool) -> None: ...

    monkeypatch.setattr(tasks_mod, "run_step", fake_run_step)
    monkeypatch.setattr(tasks_mod, "StepRepository", _Steps)
    monkeypatch.setattr(tasks_mod.StepDispatcher, "flush", nothing_to_send)

    try:
        await tasks_mod._run_step_async("step1", client=_FakeMinio())
    finally:
        get_settings.cache_clear()

    services = captured["services"]
    assert isinstance(services, dict)
    assert services["schema"] == schema_doc
    assert "extractor" in services
    assert services["standard_schema_path"] == get_settings().standard_schema_path
    # Registry R2: the stage pins from the process's resolver, which reads
    # through THIS task's session factory (bound before run_step runs).
    assert services["llm_registry"] is tasks_mod.llm_registry(get_settings())
    assert captured["bound_sessions"] is captured["session_factory"]


async def test_a_job_binds_its_sessions_for_the_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registry R2: an API job (an Extraction run pins at start) gets the
    process's resolver, reading through this task's session factory -- an
    unbound one would count as an outage and degrade later tasks' pins."""
    for key, value in {
        "FDI_DATABASE_URL": "postgresql+asyncpg://stub:stub@127.0.0.1:1/stub",
        "FDI_BROKER_URL": "amqp://guest:guest@localhost:5672/%2F",
        "FDI_RESULT_BACKEND": "redis://localhost:6379/0",
        "FDI_S3_ENDPOINT": "localhost:9000",
        "FDI_S3_ACCESS_KEY": "minioadmin",
        "FDI_S3_SECRET_KEY": "minioadmin",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    import fdi.workers.composition as composition_mod
    import fdi.workers.tasks as tasks_mod

    factory = object()
    monkeypatch.setattr(composition_mod, "make_engine", lambda url: _FakeEngine())
    monkeypatch.setattr(composition_mod, "make_session_factory", lambda engine: factory)
    monkeypatch.setattr(composition_mod, "make_minio", lambda settings: _FakeMinio())
    captured: dict[str, object] = {}

    async def fake_execute_job(job_id: str, services: object) -> None:
        captured["registry"] = getattr(services, "llm_registry", None)
        captured["bound_sessions"] = tasks_mod._TASK_SESSIONS.get()

    monkeypatch.setattr(tasks_mod, "execute_job", fake_execute_job)
    try:
        await tasks_mod._run_job_async("job1")
        assert captured["registry"] is tasks_mod.llm_registry(get_settings())
    finally:
        get_settings.cache_clear()
    assert captured["bound_sessions"] is factory
