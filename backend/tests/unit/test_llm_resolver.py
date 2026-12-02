"""The registry resolver (registry R2, #118; spec sec 5.2): cached live
versions, a code fallback that is never a draft, overrides only on request."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

from fdi.core.llm_call import ModelChoice, Operation, Prompt
from fdi.pipeline.agent_prompts import ALL_PROMPTS
from fdi.pipeline.llm_registry import (
    LlmRegistry,
    Overrides,
    PinnedVersions,
    fallback_versions,
)
from fdi.platform.config import Settings

NAME = ALL_PROMPTS[0].name


def _settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db",
        broker_url="amqp://guest:guest@h:5672/%2F", result_backend="redis://h:6379/0",
        s3_endpoint="h:9000", s3_access_key="ak", s3_secret_key="sk",
        auth_secret="x" * 40,
    )


def _prompt_row(name: str, version: int, text: str, status: str = "live",
                origin: str = "seed", id_: str | None = None) -> Any:
    return SimpleNamespace(id=id_ or f"{name}-{version}", prompt_name=name, version=version,
                           text=text, hash=Prompt(name, version, text).hash, status=status,
                           origin=origin)


def _model_row(op: str, version: int, status: str = "live", id_: str | None = None,
               input_price: float | None = 1.0, output_price: float | None = 2.0) -> Any:
    return SimpleNamespace(id=id_ or f"{op}-{version}", operation=op, version=version,
                           deployment="dep-x", model="m-x", temperature=0.3,
                           input_usd_per_mtok=input_price, output_usd_per_mtok=output_price,
                           status=status, origin="screen")


class FakeSource:
    """Stands in for LlmRegistryRepository; `state` is shared and mutable."""

    def __init__(self, state: SimpleNamespace) -> None:
        self.s = state

    async def live_prompts(self) -> dict[str, Any]:
        self.s.reads += 1
        if self.s.fail:
            raise ConnectionError("registry down")
        return {r.prompt_name: r for r in self.s.prompts if r.status == "live"}

    async def live_models(self) -> dict[str, Any]:
        return {r.operation: r for r in self.s.models if r.status == "live"}

    async def prompt_by_id(self, row_id: str) -> Any:
        return next((r for r in self.s.prompts if r.id == row_id), None)

    async def model_by_id(self, row_id: str) -> Any:
        return next((r for r in self.s.models if r.id == row_id), None)

    async def code_draft_prompt_names(self) -> list[str]:
        return [r.prompt_name for r in self.s.prompts
                if r.status == "draft" and r.origin == "code"]


def _make(refresh: float = 30.0) -> tuple[LlmRegistry, SimpleNamespace]:
    state = SimpleNamespace(
        reads=0, fail=False,
        prompts=[_prompt_row(NAME, 3, "live text"),
                 _prompt_row(NAME, 4, "draft text", status="draft", id_="d-prompt")],
        models=[_model_row(Operation.ASK_TURN.value, 2),
                _model_row(Operation.ASK_TURN.value, 3, status="draft", id_="d-model")],
    )

    @asynccontextmanager
    async def factory() -> AsyncIterator[Any]:
        yield object()

    reg = LlmRegistry(factory, refresh_seconds=refresh,
                      fallback=fallback_versions(_settings()),
                      source_factory=lambda _s: FakeSource(state))
    return reg, state


def test_fallback_versions_match_the_seed() -> None:
    fb = fallback_versions(_settings())
    assert {p.name: p for p in ALL_PROMPTS} == dict(fb.prompts)
    assert set(fb.models) == {op.value for op in Operation}
    choice = fb.models[Operation.ASK_TURN.value]
    assert (choice.version, choice.temperature) == (1, 0.0)


async def test_resolver_caches_until_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("fdi.pipeline.llm_registry.time.monotonic", lambda: clock[0])
    reg, state = _make(refresh=30.0)
    first = await reg.pin()
    assert first.prompt(NAME).text == "live text"
    assert first.model(Operation.ASK_TURN) == ModelChoice(2, "dep-x", "m-x", 0.3, 1.0, 2.0)
    await reg.pin()
    assert state.reads == 1
    clock[0] += 31
    await reg.pin()
    assert state.reads == 2
    reg.on_notify()
    await reg.pin()
    assert state.reads == 3
    record = first.as_record()
    assert record["prompts"][NAME] == 3  # type: ignore[index]


async def test_missing_live_rows_use_the_code_fallback() -> None:
    reg, state = _make()
    state.prompts = []
    state.models = []
    pinned = await reg.pin()
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    assert pinned.prompt(NAME) == code
    assert pinned.model(Operation.PLAN) is not None


async def test_resolver_falls_back_to_code_never_draft() -> None:
    reg, state = _make()
    state.fail = True
    with capture_logs() as logs:
        pinned = await reg.pin()
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    assert pinned.prompt(NAME) == code
    assert pinned.prompt(NAME).text != "draft text"
    warn = [e for e in logs if e["log_level"] == "warning"]
    assert warn and warn[0]["hashes"][NAME]["code"] == code.hash


async def test_failure_serves_a_recent_cache_then_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr("fdi.pipeline.llm_registry.time.monotonic", lambda: clock[0])
    reg, state = _make(refresh=30.0)
    good = await reg.pin()
    state.fail = True
    clock[0] += 31
    with capture_logs() as logs:
        assert await reg.pin() == good  # within 10x refresh: the cache
    assert any(e["log_level"] == "warning" for e in logs)
    clock[0] += 400  # older than 10x refresh
    with capture_logs() as logs:
        stale = await reg.pin()
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    assert stale.prompt(NAME) == code
    warn = next(e for e in logs if e["log_level"] == "warning")
    assert warn["hashes"][NAME] == {"code": code.hash, "live": good.prompt(NAME).hash}


async def test_overrides_only_via_pin_with_overrides() -> None:
    reg, state = _make()
    live = await reg.pin()
    assert live.prompt(NAME).text == "live text"
    pinned = await reg.pin_with_overrides(
        Overrides(prompt_ids={NAME: "d-prompt"},
                  model_ids={Operation.ASK_TURN.value: "d-model"}))
    assert pinned.prompt(NAME).text == "draft text"
    choice = pinned.model(Operation.ASK_TURN)
    assert choice is not None and choice.version == 3
    again = await reg.pin()  # the override never reaches the shared cache
    assert again.prompt(NAME).text == "live text"
    assert state.reads == 2  # pin + the override's own live read, cache untouched


async def test_overrides_must_be_matching_drafts() -> None:
    reg, state = _make()
    other = ALL_PROMPTS[1].name
    with pytest.raises(ValueError):  # a live row, not a draft
        await reg.pin_with_overrides(Overrides({NAME: f"{NAME}-3"}, {}))
    with pytest.raises(ValueError):  # a draft of another name
        await reg.pin_with_overrides(Overrides({other: "d-prompt"}, {}))
    with pytest.raises(ValueError):  # unknown id
        await reg.pin_with_overrides(Overrides({}, {Operation.ASK_TURN.value: "nope"}))
    state.models.append(_model_row(Operation.PLAN.value, 2, status="draft", id_="d2",
                                   input_price=None, output_price=None))
    with capture_logs() as logs:
        pinned = await reg.pin_with_overrides(Overrides({}, {Operation.PLAN.value: "d2"}))
    choice = pinned.model(Operation.PLAN)
    fb = fallback_versions(_settings()).models[Operation.PLAN.value]
    assert choice is not None and choice.input_usd_per_mtok == fb.input_usd_per_mtok
    assert any(e["log_level"] == "warning" for e in logs)


async def test_pending_code_draft_is_warned_once_per_instance() -> None:
    reg, state = _make(refresh=0.0)
    state.prompts.append(_prompt_row("other", 1, "t", status="draft", origin="code"))
    with capture_logs() as logs:
        await reg.pin()
        await reg.pin()
    hits = [e for e in logs if e["event"] == "llm_registry.pending_code_drafts"]
    assert len(hits) == 1 and hits[0]["prompts"] == ["other"]


def test_pinned_versions_model_none_when_absent() -> None:
    assert PinnedVersions({}, {}).model(Operation.PLAN) is None
