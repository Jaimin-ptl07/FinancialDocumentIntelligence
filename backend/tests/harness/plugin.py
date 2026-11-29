"""The harness's pytest plugin: the `scenario` fixture and the report.

    pytest -m harness --harness-report eval-runs/failure-matrix.json

Each test marked `harness` takes `scenario`, names the failure-matrix row it
proves (`scenario.row(...)`), and may time its recovery
(`with scenario.recovering(): ...`). The outcome (passed / failed / error)
comes from pytest itself, so a scenario cannot report success it did not
earn. With `--harness-report`, the session writes every recorded scenario
as JSON; scripts/failure_matrix.py renders it."""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

_RESULTS = pytest.StashKey[list["Scenario"]]()


@dataclass
class Scenario:
    test: str
    id: str = ""
    fault: str = ""
    expected: str = ""
    epic: str = "S10"
    outcome: str = "not run"
    recovery_seconds: float | None = None
    duration_seconds: float | None = None
    notes: list[str] = field(default_factory=list)
    _started: float = field(default=0.0, repr=False)

    def row(self, id: str, *, fault: str, expected: str, epic: str = "S10") -> None:
        self.id, self.fault, self.expected, self.epic = id, fault, expected, epic

    def note(self, text: str) -> None:
        self.notes.append(text)

    @contextlib.contextmanager
    def recovering(self) -> Iterator[None]:
        """Time from the fault being removed to the system having recovered."""
        start = time.perf_counter()
        yield
        self.recovery_seconds = round(time.perf_counter() - start, 3)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--harness-report", default=None,
                     help="write the failure-matrix scenario results to this JSON file")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "harness: a fault-injection scenario of the failure matrix (#15 / S10)")
    config.stash[_RESULTS] = []


@pytest.fixture
def scenario(request: pytest.FixtureRequest) -> Iterator[Scenario]:
    s = Scenario(test=request.node.nodeid, _started=time.perf_counter())
    request.node.stash[_SCENARIO] = s
    request.config.stash[_RESULTS].append(s)
    yield s
    s.duration_seconds = round(time.perf_counter() - s._started, 3)


_SCENARIO = pytest.StashKey[Scenario]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):  # type: ignore[no-untyped-def]
    report = yield
    s = item.stash.get(_SCENARIO, None)
    if s is not None and (report.when == "call" or report.outcome != "passed"):
        if report.when == "call":
            s.outcome = report.outcome
        elif report.outcome != "passed":
            s.outcome = "error"
    return report


def pytest_sessionfinish(session: pytest.Session) -> None:
    path = session.config.getoption("--harness-report")
    results = session.config.stash.get(_RESULTS, [])
    if not path or not results:
        return
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "generated_at": datetime.now(UTC).isoformat(),
        "scenarios": [{k: v for k, v in asdict(s).items() if not k.startswith("_")}
                      for s in results],
    }, indent=2), encoding="utf-8")
