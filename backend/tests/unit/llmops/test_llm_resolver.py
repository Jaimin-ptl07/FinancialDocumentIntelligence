"""The registry resolver (registry R2, #118; spec sec 5.2): cached live
versions, a code fallback that is never a draft, overrides only on request."""

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

from fdi.core.config import Settings
from fdi.modules.llmops.services.resolver import (
    LlmRegistry,
    Overrides,
    PinnedVersions,
    fallback_versions,
    raw_dsn,
)
from fdi.shared.llm.call import ModelChoice, Operation, Prompt
from fdi.workers.composition import ALL_PROMPTS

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

    async def prompt_version(self, name: str, version: int) -> Any:
        return next((r for r in self.s.prompts
                     if r.prompt_name == name and r.version == version), None)

    async def model_version(self, op: str, version: int) -> Any:
        return next((r for r in self.s.models
                     if r.operation == op and r.version == version), None)


_ORIG_LIVE_PROMPTS = FakeSource.live_prompts


def _make(refresh: float = 30.0, read_timeout: float = 10.0
          ) -> tuple[LlmRegistry, SimpleNamespace]:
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

    reg = LlmRegistry(factory, refresh_seconds=refresh, read_timeout=read_timeout,
                      fallback=fallback_versions(_settings(), ALL_PROMPTS),
                      source_factory=lambda _s: FakeSource(state))
    return reg, state


def test_fallback_versions_match_the_seed() -> None:
    fb = fallback_versions(_settings(), ALL_PROMPTS)
    assert {p.name: p for p in ALL_PROMPTS} == dict(fb.prompts)
    assert set(fb.models) == {op.value for op in Operation}
    choice = fb.models[Operation.ASK_TURN.value]
    assert (choice.version, choice.temperature) == (1, 0.0)


async def test_resolver_caches_until_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("fdi.modules.llmops.services.resolver.time.monotonic",
                        lambda: clock[0])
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
    monkeypatch.setattr("fdi.modules.llmops.services.resolver.time.monotonic",
                        lambda: clock[0])
    reg, state = _make(refresh=30.0)
    good = await reg.pin()
    state.fail = True
    clock[0] += 31
    with capture_logs() as logs:
        assert await reg.pin() == good  # within 10x refresh: the cache
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    warn = next(e for e in logs if e["log_level"] == "warning")
    assert warn["hashes"][NAME] == {"code": code.hash, "live": good.prompt(NAME).hash}
    clock[0] += 400  # older than 10x refresh
    with capture_logs() as logs:
        stale = await reg.pin()
        await reg.pin()
        clock[0] += 31
        await reg.pin()
    assert stale.prompt(NAME) == code
    switch = [e for e in logs if e["log_level"] == "warning"]
    assert len(switch) == 1  # once, on the cache -> fallback switch
    assert switch[0]["event"] == "llm_registry.unreadable_using_code_fallback"
    assert switch[0]["hashes"][NAME]["live"] == good.prompt(NAME).hash


async def test_outage_is_remembered_for_one_refresh_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr("fdi.modules.llmops.services.resolver.time.monotonic",
                        lambda: clock[0])
    reg, state = _make(refresh=30.0)
    state.fail = True
    with capture_logs() as logs:
        for _ in range(10):
            await reg.pin()
        assert state.reads == 1
        clock[0] += 31
        for _ in range(10):
            await reg.pin()
        assert state.reads == 2
        state.fail = False
        clock[0] += 31
        assert (await reg.pin()).prompt(NAME).text == "live text"
    assert len([e for e in logs if e["log_level"] == "warning"
                and str(e["event"]).startswith("llm_registry.unreadable")]) == 1  # one per episode
    assert any(e["event"] == "llm_registry.recovered" for e in logs)


async def test_only_draft_rows_never_served() -> None:
    reg, state = _make()

    async def drafts_as_live(self: FakeSource) -> dict[str, Any]:
        return {r.prompt_name: r for r in self.s.prompts if r.status == "draft"}

    FakeSource.live_prompts = drafts_as_live  # type: ignore[method-assign]
    try:
        pinned = await reg.pin()
    finally:
        FakeSource.live_prompts = _ORIG_LIVE_PROMPTS  # type: ignore[method-assign]
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    assert pinned.prompt(NAME) == code


def test_raw_dsn_is_the_url_with_the_plain_driver() -> None:
    """Rendered by SQLAlchemy with its password, not a string replace."""
    assert (raw_dsn("postgresql+asyncpg://u:p%40ss@h:5432/db?ssl=require")
            == "postgresql://u:p%40ss@h:5432/db?ssl=require")
    assert raw_dsn("postgresql+psycopg://u:secret@h/db") == "postgresql://u:secret@h/db"


def test_pinned_versions_are_read_only() -> None:
    fb = fallback_versions(_settings(), ALL_PROMPTS)
    with pytest.raises(TypeError):
        fb.prompts["x"] = ALL_PROMPTS[0]  # type: ignore[index]


def _listening_registry(refresh: float = 30.0) -> LlmRegistry:
    reg, _ = _make(refresh)
    reg._listen_dsn = "postgresql://x/y"
    return reg


async def test_hanging_listen_connect_never_blocks_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    async def hang(*_a: object, **_k: object) -> None:
        calls.append(1)
        await asyncio.Event().wait()

    monkeypatch.setattr("fdi.infrastructure.db.listener.asyncpg.connect", hang)
    reg = _listening_registry()
    await asyncio.wait_for(reg.pin(), 1.0)
    await asyncio.wait_for(asyncio.gather(*(reg.pin() for _ in range(5))), 1.0)
    await asyncio.sleep(0)
    assert len(calls) == 1  # one start at a time
    await reg.close()


async def test_failing_listen_connect_retries_once_per_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr("fdi.modules.llmops.services.resolver.time.monotonic",
                        lambda: clock[0])
    calls = []

    async def boom(*_a: object, **_k: object) -> None:
        calls.append(1)
        raise OSError("refused")

    monkeypatch.setattr("fdi.infrastructure.db.listener.asyncpg.connect", boom)
    reg = _listening_registry(refresh=30.0)
    for _ in range(5):
        await reg.pin()
        await asyncio.sleep(0)
    assert len(calls) == 1
    clock[0] += 31
    await reg.pin()
    await asyncio.sleep(0)
    assert len(calls) == 2
    await reg.close()


async def test_close_stops_the_registry_quietly(monkeypatch: pytest.MonkeyPatch) -> None:
    closed = []

    class Conn:
        async def add_listener(self, *_a: object) -> None: ...
        def add_termination_listener(self, cb: Any) -> None:
            self.cb = cb
        def is_closed(self) -> bool:
            return False
        async def close(self) -> None:
            closed.append(1)
            self.cb(self)

    async def connect(*_a: object, **_k: object) -> Conn:
        return Conn()

    monkeypatch.setattr("fdi.infrastructure.db.listener.asyncpg.connect", connect)
    reg = _listening_registry()
    await reg.pin()
    await asyncio.sleep(0.01)
    with capture_logs() as logs:
        await reg.close()
        await reg.pin()
        await asyncio.sleep(0.01)
    assert closed == [1]
    assert not any(e["event"] == "llm_registry.listen_dropped" for e in logs)


async def test_polling_only_is_logged_once() -> None:
    reg, _ = _make()
    with capture_logs() as logs:
        await reg.pin()
        await reg.pin()
    assert len([e for e in logs if e["event"] == "llm_registry.polling_only"]) == 1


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
    fb = fallback_versions(_settings(), ALL_PROMPTS).models[Operation.PLAN.value]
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


def test_registry_survives_per_task_event_loops(monkeypatch: pytest.MonkeyPatch) -> None:
    """The workers run `asyncio.run` per stage task: one registry, many loops,
    and no LISTEN connection outlives its loop."""
    conns: list[Any] = []

    class Conn:
        def __init__(self) -> None:
            self.loop = asyncio.get_running_loop()
            self.closed = False
            self.terminated = False

        async def add_listener(self, *_a: object) -> None: ...
        def add_termination_listener(self, _cb: Any) -> None: ...
        def is_closed(self) -> bool:
            return self.closed
        async def close(self) -> None:
            assert asyncio.get_running_loop() is self.loop
            self.closed = True

        def terminate(self) -> None:
            self.terminated = True

    async def connect(*_a: object, **_k: object) -> Conn:
        conn = Conn()
        conns.append(conn)
        return conn

    monkeypatch.setattr("fdi.infrastructure.db.listener.asyncpg.connect", connect)
    reg = _listening_registry(refresh=0.0)  # every pin reads: the lock is contended

    async def one_loop() -> None:
        await asyncio.gather(reg.pin(), reg.pin())
        await asyncio.sleep(0.01)

    asyncio.run(one_loop())
    assert len(conns) == 1 and conns[0].closed  # released when its loop ended
    asyncio.run(one_loop())  # no RuntimeError from a lock bound to loop 1
    assert len(conns) == 2 and conns[1].closed
    assert conns[0].loop is not conns[1].loop

    async def shut() -> None:
        await reg.pin()
        await asyncio.sleep(0.01)
        await reg.close()
        assert conns[2].closed

    asyncio.run(shut())
    assert len(conns) == 3 and not any(c.terminated for c in conns)


async def test_seed_ness_is_the_pinned_rows_origin() -> None:
    """Spec sec 5.3: which entries are off-seed comes from the pinned ROWS --
    live, overrides and a resumed record alike; no row is the seed."""
    reg, state = _make()
    op = Operation.ASK_TURN.value
    state.models.append(_model_row(Operation.PLAN.value, 1))
    state.models[-1].origin = "seed"
    live = await reg.pin()
    assert NAME not in live.off_seed_prompts  # its live row is a seed row
    assert op in live.off_seed_models  # a screen-approved config
    assert Operation.PLAN.value not in live.off_seed_models
    assert not live.off_seed_prompts & {p.name for p in ALL_PROMPTS if p.name != NAME}

    state.prompts.append(_prompt_row(NAME, 5, "approved", status="retired", origin="screen"))
    resumed = await reg.pin_from_record({"prompts": {NAME: 5}, "models": {op: 2}})
    assert NAME in resumed.off_seed_prompts and op in resumed.off_seed_models
    back = await reg.pin_from_record(live.as_record())
    assert (back.off_seed_prompts, back.off_seed_models) == (
        live.off_seed_prompts, live.off_seed_models)

    state.prompts[1].origin = "screen"  # the draft "d-prompt"
    drafted = await reg.pin_with_overrides(Overrides({NAME: "d-prompt"}, {}))
    assert NAME in drafted.off_seed_prompts
    assert not fallback_versions(_settings(), ALL_PROMPTS).off_seed_prompts
    assert not fallback_versions(_settings(), ALL_PROMPTS).off_seed_models



async def test_an_outage_serves_the_off_seed_code_fallback_at_model_version_0() -> None:
    reg, state = _make()
    state.fail = True
    pinned = await reg.pin()
    assert pinned.source == "code_fallback"
    assert NAME in pinned.off_seed_prompts
    assert set(pinned.off_seed_models) >= {op.value for op in Operation}
    choice = pinned.model(Operation.ASK_TURN)
    assert choice is not None and choice.version == 0
    assert pinned.as_record()["source"] == "code_fallback"


async def test_a_stale_cache_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr("fdi.modules.llmops.services.resolver.time.monotonic",
                        lambda: clock[0])
    reg, state = _make(refresh=30.0)
    good = await reg.pin()
    assert good.source == "registry"
    state.fail = True
    clock[0] += 31
    stale = await reg.pin()
    assert stale == good and stale.source == "stale_cache"


async def test_repin_of_a_missing_row_serves_code_off_seed() -> None:
    reg, state = _make()
    with capture_logs() as logs:
        pinned = await reg.pin_from_record({"prompts": {NAME: 9}, "models": {}, "hashes": {
            NAME: "0" * 12}})
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    assert pinned.prompt(NAME) == code and NAME in pinned.off_seed_prompts
    assert any(e["event"] == "llm_registry.repin_missing_using_code_fallback" for e in logs)


async def test_repin_with_an_unreadable_registry_serves_the_outage_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg, _state = _make()

    async def boom(_self: Any, _name: str, _version: int) -> Any:
        raise ConnectionError("registry down")

    monkeypatch.setattr(FakeSource, "prompt_version", boom)
    with capture_logs() as logs:
        pinned = await reg.pin_from_record({"prompts": {NAME: 3}, "models": {},
                                            "hashes": {NAME: "x"}})
    assert pinned.source == "code_fallback" and NAME in pinned.off_seed_prompts
    assert any(e["event"] == "llm_registry.repin_unreadable_using_code_fallback"
               for e in logs)


async def test_repin_never_serves_a_row_whose_hash_changed() -> None:
    """A recorded (name, version) whose row now holds other text -- never
    served: the code prompt when IT has the recorded hash, else the code
    fallback off-seed with a warning."""
    reg, state = _make()
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    # v3's row text is "live text"; the record says v3 had the CODE's text.
    by_code = await reg.pin_from_record({"prompts": {NAME: 3}, "models": {},
                                         "hashes": {NAME: code.hash}})
    assert by_code.prompt(NAME) == code and NAME not in by_code.off_seed_prompts
    with capture_logs() as logs:
        unknown = await reg.pin_from_record({"prompts": {NAME: 3}, "models": {},
                                             "hashes": {NAME: "deadbeef0000"}})
    assert unknown.prompt(NAME) == code and NAME in unknown.off_seed_prompts
    assert unknown.prompt(NAME).text != "live text"
    warn = next(e for e in logs if e["event"] == "llm_registry.repin_missing_using_code_fallback")
    assert any("hash mismatch" in m for m in warn["missing"])  # type: ignore[union-attr]
    # A record without `source` (an older run) still re-pins.
    same = await reg.pin_from_record({"prompts": {NAME: 3}, "models": {},
                                      "hashes": {NAME: Prompt(NAME, 3, "live text").hash}})
    assert same.prompt(NAME).text == "live text"


async def test_settings_drift_is_warned_once_with_the_operations() -> None:
    reg, state = _make()  # ASK_TURN's live config is dep-x / m-x, not the settings'
    with capture_logs() as logs:
        await reg.pin()
        reg.on_notify()
        await reg.pin()
    drift = [e for e in logs if e["event"] == "llm_registry.settings_drift"]
    assert len(drift) == 1
    assert drift[0]["operations"] == [Operation.ASK_TURN.value]
    assert drift[0]["settings_deployment"] == _settings().gpt_deployment


async def test_no_settings_drift_when_live_matches_settings() -> None:
    reg, state = _make()
    state.models = []
    with capture_logs() as logs:
        await reg.pin()
    assert not [e for e in logs if e["event"] == "llm_registry.settings_drift"]


# --- a registry read that never answers (#174) ---------------------------


def _hanging(read_timeout: float) -> tuple[LlmRegistry, SimpleNamespace]:
    """A registry whose reads hang while `state.hang` is set, and whose
    clean-up after a cancelled read hangs until `state.cleanup` is."""
    reg, state = _make(read_timeout=read_timeout)
    state.hang, state.cancelled, state.cleanup = True, 0, asyncio.Event()
    state.cleanup.set()
    sessions = reg._sessions

    @asynccontextmanager
    async def factory() -> AsyncIterator[Any]:
        if state.hang:
            try:
                await asyncio.Event().wait()
            finally:
                state.cancelled += 1
                await state.cleanup.wait()
        async with sessions() as session:
            yield session

    reg._sessions = factory
    return reg, state


async def _answers[T](call: Coroutine[Any, Any, T]) -> T:
    """`call`'s own answer or error; fails when it is still hanging."""
    task = asyncio.ensure_future(call)
    done, _ = await asyncio.wait({task}, timeout=5)
    if not done:
        task.cancel()
        pytest.fail("the registry read is still hanging")
    return task.result()


async def test_a_hanging_read_is_an_outage_within_the_bound() -> None:
    reg, state = _hanging(read_timeout=0.05)
    # The second caller waits on the lock the hung read holds.
    first, second = await asyncio.gather(_answers(reg.pin()), _answers(reg.pin()))
    code = next(p for p in ALL_PROMPTS if p.name == NAME)
    for pinned in (first, second):
        assert pinned.source == "code_fallback" and pinned.prompt(NAME) == code
    assert state.cancelled == 1  # the read was given up, not left running
    state.hang, reg._retry_after = False, 0.0
    assert (await _answers(reg.pin())).prompt(NAME).text == "live text"


async def test_a_hanging_read_never_falls_back_for_overrides() -> None:
    reg, _state = _hanging(read_timeout=0.05)
    with pytest.raises(TimeoutError):
        await _answers(reg.pin_with_overrides(Overrides({NAME: "d-prompt"}, {})))


async def test_a_hanging_repin_serves_the_outage_fallback() -> None:
    reg, state = _hanging(read_timeout=0.05)
    state.hang = False
    record = (await reg.pin()).as_record()
    state.hang = True
    pinned = await _answers(reg.pin_from_record(record))
    assert pinned.source == "code_fallback" and NAME in pinned.off_seed_prompts


async def test_a_read_whose_clean_up_hangs_too_is_still_bounded() -> None:
    """A dead connection: the driver's own clean-up after the cancelled read
    waits for a Postgres that never answers, so it must not be waited for."""
    reg, state = _hanging(read_timeout=0.05)
    state.hang = False
    record = (await reg.pin()).as_record()
    state.hang = True
    reg.on_notify()
    state.cleanup.clear()
    try:
        assert (await _answers(reg.pin())).source == "stale_cache"
        assert (await _answers(reg.pin_from_record(record))).source == "code_fallback"
        with pytest.raises(TimeoutError):
            await _answers(reg.pin_with_overrides(Overrides({NAME: "d-prompt"}, {})))
    finally:
        state.cleanup.set()
