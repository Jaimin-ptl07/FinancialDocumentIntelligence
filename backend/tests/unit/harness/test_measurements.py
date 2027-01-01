"""scripts/measure_processing.py: what is run, and what is concluded from it."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "measure_processing", _ROOT / "scripts" / "measure_processing.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def _write(into: Path, arm: str, job: str, run: int, *rows: dict[str, object]) -> None:
    (into / f"{arm}__{job}__{run}.json").write_text(
        json.dumps({"scenarios": list(rows)}), encoding="utf-8")


def _row(id: str, outcome: str = "passed", recovery: float | None = None,
         **measures: float) -> dict[str, object]:
    return {"id": id, "test": f"t::{id}", "fault": "a fault", "expected": "an end",
            "epic": "E2", "outcome": outcome, "recovery_seconds": recovery,
            "measures": measures, "notes": [],
            "failure": None if outcome == "passed" else "AssertionError: late"}


def test_the_two_ways_to_share_the_places_have_the_same_number(script: ModuleType) -> None:
    one, two = script.ARMS["one-lane-4"], script.ARMS["two-lanes-4"]
    lanes = [int(two.settings[f"FDI_STEP_LIMIT_{lane}"]) for lane in ("AZURE", "STEPS")]
    assert int(one.settings["FDI_STEP_LIMIT_TOTAL"]) == sum(lanes)
    assert one.workers == two.workers + 1  # the harness adds the one for Azure's lane


def test_every_arm_has_its_turn_to_be_first(script: ModuleType) -> None:
    assert [script.in_turn(["a", "b", "c"], run) for run in (1, 2, 3)] == [
        ["a", "b", "c"], ["b", "c", "a"], ["c", "a", "b"]]


def test_the_scenarios_of_every_job_exist(script: ModuleType) -> None:
    for job in script.JOBS.values():
        assert (_ROOT / "backend/tests/integration/documents" / job.file).exists()
        assert set(job.arms) <= set(script.ARMS)


def test_each_arm_runs_with_its_settings_and_a_failed_scenario_is_no_error(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = []

    def pytest_run(command: list[str], *, env: dict[str, str]) -> int:
        ran.append((command[3], env["HARNESS_WORKERS"], env["HARNESS_SETTINGS"],
                    "p1" in command))
        report = next(c for c in command if c.startswith("--harness-report=")).partition("=")[2]
        Path(report).write_text("{}", encoding="utf-8")
        return 1

    monkeypatch.setattr(script.subprocess, "call", pytest_run)
    assert script.measure("speed", 2, tmp_path / "out", tmp_path / "before") == 0
    here, old = str(_ROOT / "backend"), str(tmp_path / "before" / "backend")
    assert ran == [
        (here, "2", "FDI_STEP_LIMIT_TOTAL=4", False),
        (here, "1", "FDI_SPLIT_LANES=true FDI_STEP_LIMIT_AZURE=2 FDI_STEP_LIMIT_STEPS=2", False),
        (here, "1", "FDI_REPAIR_CHECK_ENABLED=false", False),
        (old, "1", "", True),
        (here, "1", "FDI_REPAIR_CHECK_ENABLED=true", False)]


def test_a_run_without_a_report_is_an_error(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(script.subprocess, "call", lambda *_, **__: 2)
    assert script.measure("outages", 1, tmp_path, None) == 1


def test_the_runs_become_medians_and_what_is_missing_is_named(
    script: ModuleType, tmp_path: Path
) -> None:
    for run, (speed, outcome) in enumerate([(3.0, "passed"), (5.0, "failed"), (4.0, "passed")], 1):
        _write(tmp_path, "defaults", "speed", run,
               _row("P1", outcome, recovery=10.0 * run, reports_per_minute=speed))
    body = script.combine(tmp_path, commit="abc")

    row = body["arms"]["defaults"]["rows"]["P1"]
    assert (row["runs"], row["passed"], row["recovery_seconds"]) == (3, 2, 20.0)
    assert row["measures"] == {"reports_per_minute": 4.0}
    assert row["measure_values"] == {"reports_per_minute": [3.0, 5.0, 4.0]}
    assert "one-lane-4, speed, run 1" in body["missing"]
    assert not [m for m in body["missing"] if m.startswith("defaults, speed")]
    # Passed only if every run did, for `failure_matrix.py` and the next comparison.
    [scenario] = body["scenarios"]
    assert (scenario["outcome"], scenario["measures"]) == ("failed", {"reports_per_minute": 4.0})


@pytest.mark.parametrize(("without", "with_it", "more_is_better", "said"), [
    ([10, 11, 12], [14, 15, 16], True, "+36%, better"),
    ([10, 11, 12], [14, 15, 16], False, "+36%, worse"),
    ([10, 11, 12], [11.5, 14, 15], True, "+27%, no clear difference"),
    ([], [14], True, "not measured"),
])
def test_a_difference_counts_only_if_the_runs_lie_apart(
    script: ModuleType, without: list[float], with_it: list[float], more_is_better: bool,
    said: str
) -> None:
    assert script.verdict(without, with_it, more_is_better=more_is_better) == said


def test_the_report_compares_what_the_owner_decides(script: ModuleType, tmp_path: Path) -> None:
    for run in (1, 2, 3):
        _write(tmp_path, "one-lane-4", "speed", run,
               _row("F13b", everyday_report_seconds=60 + run))
        _write(tmp_path, "two-lanes-4", "speed", run,
               _row("F13b", everyday_report_seconds=30 + run))
        _write(tmp_path, "defaults", "long-outage", run, _row("P2-on", reports_needing_retry=0),
               _row("P2-off", reports_needing_retry=10))
        _write(tmp_path, "defaults", "failures", run, _row("F2", recovery=5.0))
        _write(tmp_path, "no-repair-check", "failures", run,
               _row("F2", "passed" if run > 1 else "failed", recovery=50.0))
        _write(tmp_path, "before", "speed", run, _row("P1", reports_per_minute=3))
        _write(tmp_path, "defaults", "speed", run, _row("P1", reports_per_minute=3))
    combined = tmp_path / "after.json"
    combined.write_text(json.dumps(script.combine(tmp_path)), encoding="utf-8")

    text = script.render(combined)

    assert ("| An ordinary upload during a Batch: seconds | **62.00** (61.00, 62.00, 63.00) | "
            "**32.00** (31.00, 32.00, 33.00) | -48%, better |") in text
    assert "| F2 | 2 of 3, 50.0 s | 3 of 3, 5.0 s |" in text
    assert ("| Reports of 10 that somebody has to retry | **10.00** (10.00, 10.00, 10.00) | "
            "**0.00** (0.00, 0.00, 0.00) |") in text
    assert "+0%, no clear difference" in text
    assert "4 of 4 scenarios passed in every run" in text


def test_the_workflow_runs_every_job_and_never_for_a_pull_request(script: ModuleType) -> None:
    workflow = yaml.safe_load(
        (_ROOT / ".github/workflows/measure-processing.yml").read_text(encoding="utf-8"))
    assert workflow[True] == {"workflow_dispatch": None, "push": {"branches": ["measure/**"]}}
    matrix = workflow["jobs"]["measure"]["strategy"]["matrix"]
    assert matrix == {"job": list(script.JOBS), "run": list(range(1, script.RUNS + 1))}
