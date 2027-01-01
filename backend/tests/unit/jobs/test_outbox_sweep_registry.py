"""R3.2: the outbox relay's stale sweep runs per-topic sweepers registered at
boot, in registration order, in ONE transaction -- the outbox names no
module that owns a topic (agent runs register their own sweep)."""

from contextlib import asynccontextmanager

import pytest

from fdi.modules.jobs import StaleSweeperRegistry, sweep_stale


class _Session:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def commit(self) -> None:
        self.log.append("commit")

    @asynccontextmanager
    async def begin_nested(self):  # type: ignore[no-untyped-def]
        try:
            yield
        except Exception:
            self.log.append("undo")
            raise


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


async def test_a_sweeper_that_fails_undoes_only_its_own_work() -> None:
    log: list[str] = []

    async def fails(session: _Session, lease_seconds: int) -> int:
        raise ValueError("this topic only")

    async def works(session: _Session, lease_seconds: int) -> int:
        session.log.append("swept")
        return 1

    registry = StaleSweeperRegistry()
    registry.register("a", fails)
    registry.register("b", works)
    assert await sweep_stale(_factory(log), lease_seconds=120, sweepers=registry) == 1
    assert log == ["open", "undo", "swept", "commit"]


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
    from fdi.modules.agents.runtime.runs import sweep_stale_runs
    from fdi.modules.jobs import STALE_SWEEPERS, TOPIC_AGENT_RUN, TOPIC_API_JOB, sweep_stale_jobs

    assert STALE_SWEEPERS.topics() == (TOPIC_AGENT_RUN, TOPIC_API_JOB, "step")
    assert STALE_SWEEPERS.get(TOPIC_AGENT_RUN) is sweep_stale_runs
    assert STALE_SWEEPERS.get(TOPIC_API_JOB) is sweep_stale_jobs


async def test_steps_are_swept_by_their_own_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from fdi.core.config import Settings
    from fdi.modules.jobs import STALE_SWEEPERS
    from fdi.workers import composition

    defaults = {name: f.default for name, f in Settings.model_fields.items()
                if name.startswith(("step_", "split_", "circuit_breaker"))}
    settings = SimpleNamespace(**defaults | {
        "step_lease_seconds": 77, "step_attempts_total": 5, "step_time_limit_ocr_seconds": 1})
    swept_with: list[object] = []

    async def sweep(_s: object, lease: int, *, limits: object, rules: object) -> int:
        swept_with.extend([lease, rules.total,  # type: ignore[attr-defined]
                           limits.time_limit("ocr")])  # type: ignore[attr-defined]
        return 0

    monkeypatch.setattr(composition, "get_settings", lambda: settings)
    monkeypatch.setattr(composition, "sweep_lost_steps", sweep)
    await STALE_SWEEPERS.get("step")(None, 10)  # type: ignore[arg-type]
    assert swept_with == [77, 5, 1]


def test_outbox_imports_no_agent_module() -> None:
    import ast
    from pathlib import Path

    import fdi.modules.jobs.outbox as outbox

    tree = ast.parse(Path(str(outbox.__file__)).read_text(encoding="utf-8"))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "fdi.modules.agents.domain.runtime" not in imported
    assert "fdi.modules.agents.runtime.runs" not in imported
