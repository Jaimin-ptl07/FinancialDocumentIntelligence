"""The failure matrix: what the harness plugin records, and how the script shows it."""

import importlib.util
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

_BACKEND = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def script() -> ModuleType:
    path = _BACKEND.parent / "scripts" / "failure_matrix.py"
    spec = importlib.util.spec_from_file_location("failure_matrix", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _row(id: str, outcome: str, *, epic: str = "E2", recovery: float | None = None,
         **measures: float) -> dict[str, object]:
    return {"id": id, "test": f"t::{id}", "fault": "a fault", "expected": "an end",
            "epic": epic, "outcome": outcome, "recovery_seconds": recovery,
            "measures": measures, "notes": []}


def _report(path: Path, *rows: dict[str, object]) -> Path:
    path.write_text(json.dumps({"scenarios": rows}), encoding="utf-8")
    return path


# --- the script --------------------------------------------------------------


def test_the_measures_are_shown_before_and_after(script: ModuleType, tmp_path: Path) -> None:
    before = _report(
        tmp_path / "before.json",
        _row("F1", "failed", recovery=40.0), _row("F2", "failed", repeated_paid_calls=6,
                                                     next_attempt_seconds=200),
        _row("P1", "passed", reports_per_minute=3.25, p95_report_seconds=150.5))
    after = _report(
        tmp_path / "after.json",
        _row("F1", "passed", recovery=12.5), _row("F2", "passed", repeated_paid_calls=1),
        _row("P1", "passed", reports_per_minute=3.5, p95_report_seconds=140.0))

    text = script.render(after, before)

    assert "| Completion rate | 33% (1/3) | 100% (3/3) |" in text
    assert "| Worst recovery (s) | 40.00 | 12.50 |" in text
    assert "| reports_per_minute | 3.25 | 3.50 |" in text
    assert "| p95_report_seconds | 150.50 | 140.00 |" in text
    assert "| repeated_paid_calls | 6.00 | 1.00 |" in text
    assert "| next_attempt_seconds | 200.00 | not measured |" in text


def test_one_report_alone_shows_its_measures(script: ModuleType, tmp_path: Path) -> None:
    text = script.render(_report(
        tmp_path / "r.json", _row("F2", "failed", repeated_paid_calls=6),
        _row("F3", "failed", repeated_paid_calls=1)))

    assert "| repeated_paid_calls | 6.00 |" in text  # the worst of them
    assert "| reports_per_minute | not measured |" in text


def test_only_the_rows_of_one_epic_are_shown_and_counted(
    script: ModuleType, tmp_path: Path
) -> None:
    now = _report(tmp_path / "now.json", _row("F1", "failed"), _row("cancel", "passed",
                                                                   epic="S10"))
    text = script.render(now, now, epic="E2")

    assert "**0/1 scenarios passed**" in text
    assert "| F1 |" in text
    assert "cancel" not in text


def test_a_report_written_before_there_were_measures_still_renders(
    script: ModuleType, tmp_path: Path
) -> None:
    old = _row("cancel", "passed", epic="S10")
    del old["measures"]
    assert "| cancel |" in script.render(_report(tmp_path / "old.json", old))


def test_why_a_scenario_failed_is_shown(script: ModuleType, tmp_path: Path) -> None:
    row = _row("F1", "failed") | {"failure": "AssertionError: 1 left running",
                                  "expected_failure": "E2 Task 5"}
    text = script.render(_report(tmp_path / "r.json", row))
    assert "- **F1** (E2 Task 5): AssertionError: 1 left running" in text


# --- the plugin --------------------------------------------------------------

_SCENARIOS = textwrap.dedent("""
    import pytest

    pytestmark = pytest.mark.harness(epic="E2")

    def test_measured(scenario):
        scenario.row("P1", fault="none", expected="all", epic="E2")
        scenario.measure(reports_per_minute=3.0)
        scenario.measure(p95_report_seconds=9)

    @pytest.mark.xfail(strict=True, reason="E2 Task 5", raises=AssertionError)
    def test_expected_failure(scenario):
        scenario.row("F1", fault="kill", expected="recovered", epic="E2")
        raise AssertionError("1 left running\\nand a long log")

    @pytest.mark.xfail(strict=True, reason="E2 Task 6", raises=AssertionError)
    def test_passes_unexpectedly(scenario):
        scenario.row("F2", fault="kill", expected="recovered", epic="E2")

    @pytest.mark.xfail(strict=True, reason="E2 Task 5", raises=AssertionError)
    def test_harness_error(scenario):
        scenario.row("F3", fault="kill", expected="recovered", epic="E2")
        raise RuntimeError("the fault never happened")
""")
_OLDER = textwrap.dedent("""
    import pytest

    @pytest.mark.harness
    def test_older(scenario):
        scenario.row("cancel", fault="cancel", expected="cancelled")
""")


def _run_plugin(tmp_path: Path, *options: str) -> dict[str, dict[str, object]]:
    (tmp_path / "test_e2.py").write_text(_SCENARIOS, encoding="utf-8")
    (tmp_path / "test_s10.py").write_text(_OLDER, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    report = tmp_path / "report.json"
    subprocess.run(
        [sys.executable, "-m", "pytest", str(tmp_path), "-c", str(tmp_path / "pytest.ini"),
         "-p", "tests.harness.plugin", "-p", "no:cacheprovider", "-q",
         f"--harness-report={report}", *options],
        cwd=_BACKEND, capture_output=True, timeout=120)
    return {s["id"]: s for s in json.loads(report.read_text(encoding="utf-8"))["scenarios"]}


def test_the_plugin_records_measures_and_why_a_scenario_failed(tmp_path: Path) -> None:
    rows = _run_plugin(tmp_path)

    assert rows["P1"]["measures"] == {"reports_per_minute": 3.0, "p95_report_seconds": 9}
    assert rows["P1"]["outcome"] == "passed"
    # An expected failure is a failure; the reason says which task is to fix it.
    assert rows["F1"]["outcome"] == "failed"
    assert rows["F1"]["failure"] == "AssertionError: 1 left running"
    assert rows["F1"]["expected_failure"] == "E2 Task 5"
    # Its mark fails the test run, but the scenario itself reached its end.
    assert rows["F2"]["outcome"] == "passed"
    # An error of the harness is not the failure that was expected.
    assert rows["F3"]["outcome"] == "failed"
    assert rows["F3"]["expected_failure"] is None
    assert "cancel" in rows


def test_the_scenarios_of_one_epic_can_be_run_alone(tmp_path: Path) -> None:
    assert set(_run_plugin(tmp_path, "--harness-epic=S10")) == {"cancel"}
    assert set(_run_plugin(tmp_path, "--harness-epic=E2")) == {"P1", "F1", "F2", "F3"}
