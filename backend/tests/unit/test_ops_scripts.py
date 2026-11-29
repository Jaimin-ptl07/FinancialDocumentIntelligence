"""S10's operator scripts, offline: the failure-matrix report renders and
compares runs, and the load test applies ADR-0015's queue-decision rule."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import agent_load_test  # noqa: E402
import failure_matrix  # noqa: E402


def _report(tmp_path: Path, name: str, scenarios: list[dict[str, object]]) -> Path:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps({"generated_at": "t", "scenarios": scenarios}), encoding="utf-8")
    return path


def _s(id_: str, outcome: str, recovery: float | None = None) -> dict[str, object]:
    return {"test": f"t::{id_}", "id": id_, "fault": "f", "expected": "e", "epic": "S10",
            "outcome": outcome, "recovery_seconds": recovery, "duration_seconds": 1.0,
            "notes": []}


def test_the_matrix_report_shows_pass_rate_recovery_and_the_before_after(tmp_path) -> None:
    before = _report(tmp_path, "before", [_s("postgres_down", "failed"),
                                          _s("worker_crash", "passed", 4.0)])
    after = _report(tmp_path, "after", [_s("postgres_down", "passed", 0.8),
                                        _s("worker_crash", "passed", 1.0),
                                        _s("cancel", "passed")])
    md = failure_matrix.render(after, before)
    assert "**3/3 scenarios passed** (completion rate 100%)" in md
    assert "Worst recovery: 1.00s" in md
    assert "Baseline before.json: 1/2 passed, worst recovery 4.00s" in md
    assert "| postgres_down | f | e | PASS | 0.80 | FAILED |" in md
    assert "| cancel | f | e | PASS |  | (new) |" in md


def _load(latencies: list[float], ingest: float | None = None) -> agent_load_test.LoadReport:
    report = agent_load_test.LoadReport(started_at="t", runs=len(latencies))
    report.timings = [agent_load_test.RunTiming(str(i), "completed", v)
                      for i, v in enumerate(latencies)]
    report.ingest_delay_s = ingest
    return report


def test_the_queue_decision_follows_adr_0015() -> None:
    fast = _load([30, 40, 50, 60])
    assert agent_load_test.decide(fast, p95_target=120, ingest_target=None).startswith("keep")
    slow = _load([30, 40, 50, 300])
    assert "p95 run latency" in agent_load_test.decide(slow, p95_target=120,
                                                       ingest_target=None)
    delayed = _load([30], ingest=2_000)
    assert "ingestion delay" in agent_load_test.decide(delayed, p95_target=120,
                                                       ingest_target=900)
    assert _load([]).percentile(95) is None
