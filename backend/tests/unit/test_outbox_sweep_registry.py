"""R3.2: the outbox relay's stale sweep runs per-topic sweepers registered at
boot, in registration order, in ONE transaction -- the outbox names no
module that owns a topic (agent runs register their own sweep)."""

from contextlib import asynccontextmanager

import pytest

from fdi.modules.jobs.outbox import StaleSweeperRegistry, sweep_stale


class _Session:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def commit(self) -> None:
        self.log.append("commit")


def _factory(log: list[str]):  # type: ignore[no-untyped-def]
    @asynccontextmanager
    async def factory():  # type: ignore[no-untyped-def]
        log.append("open")
        yield _Session(log)

    return factory


async def test_stale_sweep_runs_registered_sweepers_in_registration_order() -> None:
    log: list[str] = []

    def sweeper(name: str, swept: int):  # type: ignore[no-untyped-def]
        async def sweep(session: _Session, lease_seconds: int) -> int:
            session.log.append(f"{name}:{lease_seconds}")
            return swept
        return sweep

    registry = StaleSweeperRegistry()
    registry.register("b_topic", sweeper("b", 2))
    registry.register("a_topic", sweeper("a", 3))
    total = await sweep_stale(_factory(log), lease_seconds=120, sweepers=registry)
    assert total == 5
    assert log == ["open", "b:120", "a:120", "commit"]


def test_registry_rejects_duplicate_topic() -> None:
    async def sweep(session: object, lease_seconds: int) -> int:
        return 0

    registry = StaleSweeperRegistry()
    registry.register("agent_run", sweep)
    with pytest.raises(ValueError, match="'agent_run'"):
        registry.register("agent_run", sweep)


def test_boot_registers_agent_run_sweeper() -> None:
    """Boot registers the agent-run sweep (agents code) BEFORE the API-job
    sweep: a cancelled run fails its job first, so the job sweep that follows
    no longer sees it running -- today's order inside one transaction."""
    import fdi.workers.composition  # noqa: F401 -- boot: registers the sweepers
    from fdi.modules.jobs.outbox import (
        STALE_SWEEPERS,
        TOPIC_AGENT_RUN,
        TOPIC_API_JOB,
        sweep_stale_jobs,
    )
    from fdi.pipeline.agent_runs import sweep_stale_runs

    assert STALE_SWEEPERS.topics() == (TOPIC_AGENT_RUN, TOPIC_API_JOB)
    assert STALE_SWEEPERS.get(TOPIC_AGENT_RUN) is sweep_stale_runs
    assert STALE_SWEEPERS.get(TOPIC_API_JOB) is sweep_stale_jobs


def test_outbox_imports_no_agent_module() -> None:
    import ast
    from pathlib import Path

    import fdi.modules.jobs.outbox as outbox

    tree = ast.parse(Path(str(outbox.__file__)).read_text(encoding="utf-8"))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "fdi.core.agent_runtime" not in imported
    assert "fdi.pipeline.agent_runs" not in imported
