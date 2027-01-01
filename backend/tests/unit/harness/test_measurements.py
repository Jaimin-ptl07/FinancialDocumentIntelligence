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


def test_each_of_two_arms_goes_first_in_turn(script: ModuleType) -> None:
    for job in script.JOBS.values():
        orders = [script.in_turn(job.arms, run) for run in (1, 2, 3)]
        for one in job.arms:
            for other in set(job.arms) - {one}:
                first = [order.index(one) < order.index(other) for order in orders]
                assert first[0] != first[1] != first[2], (one, other)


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
        (old, "1", "", True),
        (here, "1", "FDI_REPAIR_CHECK_ENABLED=false", False),
        (here, "1", "FDI_SPLIT_LANES=true FDI_STEP_LIMIT_AZURE=2 FDI_STEP_LIMIT_STEPS=2", False),
        (here, "2", "FDI_STEP_LIMIT_TOTAL=4", False),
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
    assert {run: seen["measures"] for run, seen in row["by_run"].items()} == {
        "1": {"reports_per_minute": 3.0}, "2": {"reports_per_minute": 5.0},
        "3": {"reports_per_minute": 4.0}}
    assert "one-lane-4, speed, run 1" in body["missing"]
    assert not [m for m in body["missing"] if m.startswith("defaults, speed")]
    # Passed only if every run did, for `failure_matrix.py` and the next comparison.
    [scenario] = body["scenarios"]
    assert (scenario["outcome"], scenario["measures"]) == ("failed", {"reports_per_minute": 4.0})


def _died(id: str) -> dict[str, object]:
    """As the harness records a scenario that ends before `scenario.row()`."""
    return {**_row(id, "error"), "id": "", "fault": "", "expected": "", "epic": "S10",
            "failure": "TimeoutError: the API did not start"}


def test_a_run_that_died_early_belongs_to_its_row(script: ModuleType, tmp_path: Path) -> None:
    for run in (1, 2, 3):
        _write(tmp_path, "defaults", "speed", run,
               _died("P1") if run == 1 else _row("P1", reports_per_minute=3))
        _write(tmp_path, "one-lane-4", "speed", run, _died("P1"))  # known from the other arm
    body = script.combine(tmp_path)

    assert list(body["arms"]["defaults"]["rows"]) == ["P1"]
    assert list(body["arms"]["one-lane-4"]["rows"]) == ["P1"]
    row = body["arms"]["defaults"]["rows"]["P1"]
    assert (row["runs"], row["passed"]) == (3, 2)
    [scenario] = body["scenarios"]
    assert {k: scenario[k] for k in ("id", "fault", "epic", "outcome", "failure", "notes")} == {
        "id": "P1", "fault": "a fault", "epic": "E2", "outcome": "error",
        "failure": "TimeoutError: the API did not start", "notes": ["2 of 3 runs passed"]}


def test_a_scenario_that_never_named_its_row_is_listed_as_failed(
    script: ModuleType, tmp_path: Path
) -> None:
    for run in (1, 2, 3):
        for arm in ("defaults", "one-lane-4", "two-lanes-4", "before"):
            rows = [_row("P1", reports_per_minute=3)]
            if arm != "before":
                rows.append({**_died("F13a"), "test": "tests/load.py::test_f13a_twenty"})
            _write(tmp_path, arm, "speed", run, *rows)
    text = _rendered(script, tmp_path)
    lanes = text.partition("## Two lanes")[2].partition("\n## ")[0]
    before = text.partition("## Before and after")[2].partition("\n## ")[0]
    shipped = text.partition("## Every row, as shipped")[2]

    assert "| test_f13a_twenty | failed, 0 of 3 | failed, 0 of 3 |" in lanes
    assert lanes.count("TimeoutError: the API did not start") == 6
    assert "| F13a |" not in lanes and "- F13a," not in lanes, "it was run"
    assert "No result under this name: F13a, F13b." in lanes
    assert "test_f13a_twenty" not in before, "P1 has its results, so this is not P1"
    assert "| test_f13a_twenty |" in shipped and "| FAILED |" in shipped
    assert "**1 of 2 scenarios passed in every run" in text
    assert "**1/2 scenarios passed**" in shipped


def test_the_headline_says_when_a_job_has_no_report(script: ModuleType, tmp_path: Path) -> None:
    for job in script.JOBS:
        for run in (1, 2, 3):
            _write(tmp_path, "defaults", job, run, _row(f"row-{job}"))
    assert "settings as shipped.**" in _rendered(script, tmp_path)
    for run in (1, 2):
        (tmp_path / f"defaults__outages__{run}.json").unlink()
    assert "settings as shipped.**" in _rendered(script, tmp_path), "the third run counts it"
    (tmp_path / "defaults__outages__3.json").unlink()
    assert ("**3 of 3 scenarios passed in every run with the settings as shipped, of those "
            "with a report.**") in _rendered(script, tmp_path)


def test_a_run_without_a_report_did_not_pass(script: ModuleType, tmp_path: Path) -> None:
    for run in (1, 3):
        _write(tmp_path, "defaults", "failures", run, _row("F2"))
    body = script.combine(tmp_path)
    row = body["arms"]["defaults"]["rows"]["F2"]
    assert (row["runs"], row["passed"]) == (3, 2)
    assert body["scenarios"][0]["outcome"] != "passed"


@pytest.mark.parametrize(("without", "with_it", "more_is_better", "said"), [
    ([10, 20, 40], [11, 22, 44], True, "+10% (+10%, +10%, +10%), better"),  # unequal machines
    ([10, 20, 40], [11, 22, 44], False, "+10% (+10%, +10%, +10%), worse"),
    ([10, 10, 10], [14, 9, 15], True, "+40% (+40%, -10%, +50%), no clear difference"),
    ([100, 100, 100], [105, 104, 120], True, "+5% (+5%, +4%, +20%), no clear difference"),
    ([100, 100, 100], [106, 101, 120], True, "+6% (+6%, +1%, +20%), better"),
    ([10, 10, 10], [None, 23, None], True,
     "+130% (+130%), only 1 of 3 runs to compare: no verdict"),
    ([10, None, 10], [11, 11, 11], True,
     "+10% (+10%, +10%), only 2 of 3 runs to compare: no verdict"),
    ([10, None, None], [None, 11, 11], True, "not measured"),
    ([None] * 3, [14] * 3, True, "not measured"),
])
def test_a_difference_counts_only_if_every_run_shows_it(
    script: ModuleType, without: list[float | None], with_it: list[float | None],
    more_is_better: bool, said: str
) -> None:
    old, new = ({str(run): v for run, v in enumerate(values, 1) if v is not None}
                for values in (without, with_it))
    assert script.verdict(old, new, ["1", "2", "3"], more_is_better=more_is_better) == said


def _rendered(script: ModuleType, measured: Path) -> str:
    combined = measured / "after.json"
    combined.write_text(json.dumps(script.combine(measured)), encoding="utf-8")
    text: str = script.render(combined)
    return text


def test_an_arm_that_lost_runs_is_not_called_better(script: ModuleType, tmp_path: Path) -> None:
    for run in (1, 2, 3):
        _write(tmp_path, "one-lane-4", "speed", run, _row("P1", reports_per_minute=4))
        _write(tmp_path, "two-lanes-4", "speed", run,
               _row("P1", reports_per_minute=9) if run == 2 else _row("P1", "failed"))
        _write(tmp_path, "before", "speed", run, _row("P1", "failed"))
        _write(tmp_path, "defaults", "speed", run, _row("P1", reports_per_minute=3))
    text = _rendered(script, tmp_path)
    lanes = text.partition("## Two lanes")[2].partition("\n## ")[0]
    before = text.partition("## Before and after")[2].partition("\n## ")[0]

    assert ("| **4.00** (4.00, 4.00, 4.00) | **9.00** (none, 9.00, none) | "
            "+125% (+125%), only 1 of 3 runs to compare: no verdict |") in lanes
    assert "better" not in lanes
    assert "| P1 | 3 of 3 | 1 of 3 |" in lanes
    assert "| F13a | not run | not run |" in lanes
    for run in (1, 3):
        assert (f"- P1, {script.ARMS['two-lanes-4'].what}, run {run}: "
                "AssertionError: late") in lanes
    assert "| P1 | 0 of 3 | 3 of 3 |" in before
    assert before.count("AssertionError: late") == 3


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
    text = _rendered(script, tmp_path)

    assert ("| An ordinary upload during a Batch: seconds | **62.00** (61.00, 62.00, 63.00) | "
            "**32.00** (31.00, 32.00, 33.00) | -48% (-49%, -48%, -48%), better |") in text
    assert "| F2 | 2 of 3, 50.0 s | 3 of 3, 5.0 s |" in text
    assert ("| Reports of 10 that somebody has to retry | **10.00** (10.00, 10.00, 10.00) | "
            "**0.00** (0.00, 0.00, 0.00) |") in text
    assert "+0% (+0%, +0%, +0%), no clear difference" in text
    assert "4 of 4 scenarios passed in every run" in text
    assert "weak evidence" in text and '"Before" is slightly favoured' in text


def test_the_report_names_the_order_on_each_machine(script: ModuleType, tmp_path: Path) -> None:
    for arm, ended in (("defaults", "T02"), ("no-repair-check", "T01")):
        (tmp_path / f"{arm}__outages__2.json").write_text(
            json.dumps({"generated_at": ended, "scenarios": [_row("F5")]}), encoding="utf-8")
    assert "  - outages, run 2: no-repair-check, defaults" in _rendered(script, tmp_path)


def test_the_workflow_runs_every_job_and_never_for_a_pull_request(script: ModuleType) -> None:
    workflow = yaml.safe_load(
        (_ROOT / ".github/workflows/measure-processing.yml").read_text(encoding="utf-8"))
    assert workflow[True] == {"workflow_dispatch": None, "push": {"branches": ["measure/**"]}}
    matrix = workflow["jobs"]["measure"]["strategy"]["matrix"]
    assert matrix == {"job": list(script.JOBS), "run": list(range(1, script.RUNS + 1))}
