"""`fdi-agent relay`'s duties are independent: with RabbitMQ down, lost steps are still
swept and runs still repaired."""

from types import SimpleNamespace

import pytest

from fdi.cli import agent

DUTIES = ("sweep_stale", "repair_runs", "publish_pending", "dispatch_due", "_housekeeping",
          "_alerts")


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """`relay(failing, **settings)` runs one tick and returns the duties it started."""

    class _Engine:
        async def dispose(self) -> None: ...

    async def run(failing: tuple[str, ...] = (), **changed: object) -> list[str]:
        started: list[str] = []

        def duty(name: str) -> object:
            async def work(*_: object, **__: object) -> int:
                started.append(name)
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
        await agent._relay(settings, once=True)
        return started

    return run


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
