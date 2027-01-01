"""`fdi-agent relay`'s duties are independent: with RabbitMQ down, lost steps are still
swept and runs still repaired."""

import asyncio
from types import SimpleNamespace

import pytest

from fdi.cli import agent

DUTIES = ("sweep_stale", "stop_waiting_steps", "repair_runs", "publish_pending", "dispatch_due",
          "_housekeeping", "_alerts")


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """`relay(failing, **settings)` runs one tick and returns the duties it started. With
    `ticks` it runs as in production, until it has begun that many."""

    class _Engine:
        async def dispose(self) -> None: ...

    async def run(failing: tuple[str, ...] = (), *, ticks: int | None = None,
                  **changed: object) -> list[str]:
        started: list[str] = []
        enough = asyncio.Event()

        def duty(name: str) -> object:
            async def work(*_: object, **__: object) -> int:
                started.append(name)
                if started.count("dispatch_due") == ticks:
                    enough.set()
                if name in failing:
                    raise ConnectionError(name)
                return 0
            return work

        for name in DUTIES:
            monkeypatch.setattr(agent, name, duty(name))
        monkeypatch.setattr(agent, "make_engine", lambda url: _Engine())
        monkeypatch.setattr(agent, "atlas_from_settings", lambda s: None)
        monkeypatch.setattr(agent, "run_agent_task", SimpleNamespace(
            app=SimpleNamespace(conf=SimpleNamespace())))
        settings = agent.Settings(  # type: ignore[call-arg]
            database_url="postgresql+asyncpg://u:p@127.0.0.1:1/db",
            broker_url="amqp://guest:guest@127.0.0.1:1/%2F",
            result_backend="redis://127.0.0.1:1/0", s3_endpoint="127.0.0.1:1",
            s3_access_key="a", s3_secret_key="b", auth_secret="x" * 64, **changed)
        if ticks is None:
            await agent._relay(settings, once=True)
            return started
        running = asyncio.create_task(agent._relay(settings, once=False))
        await asyncio.wait_for(enough.wait(), timeout=20)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
        return started

    return run


async def test_a_long_purge_shows_that_it_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """The checkpoints are deleted through a driver the watchdog does not see."""
    from contextlib import asynccontextmanager, nullcontext

    from fdi.modules.agents.infrastructure import checkpointer

    deleted: list[str] = []
    batches = [["r1", "r2", "r3"], []]

    class Saver:
        async def adelete_thread(self, thread_id: str) -> None:
            deleted.append(thread_id)

    class Runs:
        def __init__(self, _s: object) -> None: ...

        async def purgeable(self, *, older_than_days: int) -> list[str]:
            return batches.pop(0)

        async def mark_purged(self, run_ids: list[str]) -> None: ...

    class Session:
        async def commit(self) -> None: ...

    class Engine:
        async def dispose(self) -> None: ...

    @asynccontextmanager
    async def saver(_url: str):  # type: ignore[no-untyped-def]
        yield Saver()

    monkeypatch.setattr(checkpointer, "open_checkpointer", saver)
    monkeypatch.setattr(agent, "AgentRunRepository", Runs)
    monkeypatch.setattr(agent, "make_engine", lambda url: Engine())
    monkeypatch.setattr(agent, "make_session_factory", lambda e: lambda: nullcontext(Session()))
    seen: list[int] = []
    settings = SimpleNamespace(database_url="", agent_checkpoint_retention_days=14)
    await agent._purge(settings, progress=lambda: seen.append(len(deleted)))  # type: ignore[arg-type]
    assert seen == [1, 2, 3]


async def test_a_tick_sends_last_what_the_sweeps_queued(relay) -> None:  # type: ignore[no-untyped-def]
    assert await relay() == list(DUTIES)


@pytest.mark.parametrize("failing", [
    ("publish_pending", "dispatch_due"),  # RabbitMQ is down
    ("sweep_stale",), DUTIES,
])
async def test_one_duty_that_fails_does_not_stop_the_others(  # type: ignore[no-untyped-def]
    relay, failing: tuple[str, ...]
) -> None:
    assert await relay(failing) == list(DUTIES)


async def test_the_repair_check_can_be_turned_off(relay) -> None:  # type: ignore[no-untyped-def]
    assert "repair_runs" not in await relay(repair_check_enabled=False)


async def test_the_answers_of_requests_sent_again_are_purged(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the other hourly duties (#231)."""
    done: list[object] = []

    class Quota:
        def __init__(self, *_: object, **__: object) -> None: ...

        async def purge(self) -> None: ...

    async def nothing(*_: object, **__: object) -> None: ...

    async def forget(factory: object) -> int:
        done.append(factory)
        return 0

    monkeypatch.setattr(agent, "_purge", nothing)
    monkeypatch.setattr(agent, "summarise_activity", nothing)
    monkeypatch.setattr(agent, "DailyQuota", Quota)
    monkeypatch.setattr(agent, "forget_old_answers", forget)
    settings = SimpleNamespace(agent_activity_retention_days=1, rate_limit_window_seconds=1)
    await agent._housekeeping(settings, "factory", lambda: None)  # type: ignore[arg-type]
    assert done == ["factory"]


async def test_alerts_wait_until_the_workers_had_time_to_start(  # type: ignore[no-untyped-def]
    relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a downtime all work is long due, and nothing has started for as long."""
    assert "_alerts" not in await relay(ticks=3, outbox_relay_interval_seconds=0.05)
    monkeypatch.setattr(agent, "ALERT_EVERY_SECONDS", 0.05)
    assert "_alerts" in await relay(ticks=5, outbox_relay_interval_seconds=0.05)
