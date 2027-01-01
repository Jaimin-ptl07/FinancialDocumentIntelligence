"""The relay's watchdog: it ends a relay that waits for an answer that will never come,
and only that one."""

import asyncio
import threading
import time

import pytest

from fdi.cli.watchdog import Watchdog, answers, count_statements
from tests.unit.jobs.silent_postgres import SilentPostgres


class Process:
    def __init__(self, *, database_up: bool = True) -> None:
        self.database_up = database_up
        self.asked = threading.Event()
        self.ended = threading.Event()

    def watch(self) -> Watchdog:
        return Watchdog(stuck_after=0.2, database_answers=self._answers, end=self.ended.set)

    def _answers(self) -> bool:
        self.asked.set()
        return self.database_up


def test_a_relay_that_stopped_is_ended() -> None:
    process = Process()
    with process.watch():
        assert process.ended.wait(5)


def test_a_slow_relay_that_makes_progress_is_not() -> None:
    process = Process()
    with process.watch() as watchdog:
        for _ in range(12):
            time.sleep(0.05)
            watchdog.progress()
    assert not process.ended.is_set()


def test_a_relay_is_not_ended_while_the_database_is_down() -> None:
    process = Process(database_up=False)
    with process.watch():
        assert process.asked.wait(5)
        assert not process.ended.wait(0.5)
        process.database_up = True
        assert process.ended.wait(5), "its old connection is still silent"


def test_leaving_stops_the_watch() -> None:
    process = Process()
    with process.watch():
        pass
    assert not process.ended.wait(0.5)
    assert "watchdog" not in [t.name for t in threading.enumerate()]


def test_only_a_database_that_answers_counts_as_up() -> None:
    with SilentPostgres() as server:
        assert answers(server.url, seconds=5)
        server.go_silent_at("SELECT 1")
        assert not answers(server.url, seconds=0.5)
    assert not answers("postgresql+asyncpg://u:p@127.0.0.1:1/d", seconds=5)


async def test_statements_count_as_progress_but_not_those_of_another_task() -> None:
    """Corrections run beside the relay's duties, and must not hide that those hang."""
    from sqlalchemy import text

    from fdi.infrastructure.db.engine import make_engine

    progress: list[str] = []
    with SilentPostgres() as server:
        engine = make_engine(server.url)

        async def ask() -> None:
            async with engine.connect() as c:
                await c.execute(text("SELECT 1"))

        with count_statements(lambda: progress.append("done")):
            await asyncio.create_task(ask())
            assert progress == []
            await ask()
            assert progress
        seen = len(progress)
        await ask()
        assert len(progress) == seen
        await engine.dispose()


@pytest.mark.parametrize("name", ["compose.yml", "compose.prod.yml"])
def test_compose_brings_an_ended_relay_back(name: str) -> None:
    from pathlib import Path

    text = (Path(__file__).parents[3] / "docker" / name).read_text(encoding="utf-8")
    relay = text.split("\n  outbox-relay:\n")[1].split("\n\n")[0]
    service = text.split("x-service:")[1].split("\n\n")[0] if "*service" in relay else relay
    assert "restart: unless-stopped" in service
