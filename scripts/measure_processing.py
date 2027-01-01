"""Measure what the parts of reliable report processing are worth (E2 spec §10; #232).

Each part that stays only if it helps is switched off and on over the same failure
scenarios (tests/harness/processing), several times, and the medians are compared. What is
compared runs on one machine, one after another, as no two machines are equally fast. No
Azure, no cost: every outside service is a fake.

    # What .github/workflows/measure-processing.yml does, one job a runner:
    python scripts/measure_processing.py run speed --run 1 --out measured --before ../before
    python scripts/measure_processing.py combine measured --out after.json

    # The report an owner reads, from that JSON:
    python scripts/measure_processing.py report after.json \\
        --baseline docs/operations/failure-matrix/2027-01-01-e2-baseline.json

A scenario that fails is a result here, and does not stop the others: `run` fails only if
pytest wrote no report."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parent))
import failure_matrix

ROOT = Path(__file__).resolve().parents[1]
RUNS = 3


@dataclass(frozen=True)
class Arm:
    """One way to run the product. `workers` of two processes each; with two lanes the
    harness adds one for Azure's. `before`: the code before the epic, from a checkout of
    its own, whose scenarios measured P1 only."""

    what: str
    settings: Mapping[str, str]
    workers: int = 1
    before: bool = False


ARMS: Mapping[str, Arm] = {
    "defaults": Arm("as it is shipped: one lane, 2 steps at once", {
        "FDI_REPAIR_CHECK_ENABLED": "true"}),
    "no-repair-check": Arm("as shipped, without the repair check", {
        "FDI_REPAIR_CHECK_ENABLED": "false"}),
    "one-lane-4": Arm("one lane, 4 steps at once in 2 workers", {
        "FDI_STEP_LIMIT_TOTAL": "4"}, workers=2),
    "two-lanes-4": Arm("two lanes, 2 + 2 steps at once in 2 workers", {
        "FDI_SPLIT_LANES": "true", "FDI_STEP_LIMIT_AZURE": "2", "FDI_STEP_LIMIT_STEPS": "2"}),
    "before": Arm("the product before this epic, 2 steps at once", {}, before=True),
}


@dataclass(frozen=True)
class Job:
    """One runner: these arms after one another over one file of scenarios."""

    file: str
    arms: tuple[str, ...]


_REPAIR = ("defaults", "no-repair-check")
JOBS: Mapping[str, Job] = {
    "speed": Job("test_processing_load.py",
                 ("defaults", "one-lane-4", "two-lanes-4", "no-repair-check", "before")),
    "failures": Job("test_processing_failures.py", _REPAIR),
    "outages": Job("test_processing_outages.py", _REPAIR),
    "long-outage": Job("test_processing_long_outage.py", _REPAIR),
}


def in_turn(arms: Sequence[str], run: int) -> list[str]:
    """Each run begins with another arm: the first one on a machine is at a disadvantage."""
    first = (run - 1) % len(arms)
    return [*arms[first:], *arms[:first]]


def measure(job: str, run: int, out: Path, before: Path | None) -> int:
    out.mkdir(parents=True, exist_ok=True)
    missing = []
    for name in in_turn(JOBS[job].arms, run):
        arm = ARMS[name]
        if arm.before and before is None:
            print(f"skipped {name}: no --before checkout", flush=True)
            continue
        backend = (before if arm.before and before is not None else ROOT).resolve() / "backend"
        report = (out / f"{name}__{job}__{run}.json").resolve()
        environment = {
            **os.environ, "HARNESS_WORKERS": str(arm.workers),
            "HARNESS_SETTINGS": " ".join(f"{k}={v}" for k, v in arm.settings.items())}
        print(f"=== {name}: {arm.what}", flush=True)
        subprocess.call(
            ["uv", "run", "--directory", str(backend), "pytest",
             f"tests/integration/documents/{JOBS[job].file}", "-v", "-p", "no:cacheprovider",
             f"--harness-report={report}", *(("-k", "p1") if arm.before else ())],
            env=environment)
        if not report.exists():
            missing.append(name)
    (out / f"machine__{job}__{run}.txt").write_text(_machine(), encoding="utf-8")
    if missing:
        print(f"no report of: {', '.join(missing)}", file=sys.stderr)
    return 1 if missing else 0


def _machine() -> str:
    try:
        model = next(line.partition(":")[2].strip()
                     for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines()
                     if line.startswith("model name"))
    except (OSError, StopIteration):
        model = platform.processor()
    return f"{model}, {os.cpu_count()} CPUs"


# --- putting the runs together ------------------------------------------------


def combine(measured: Path, *, runs: int = RUNS, commit: str = "") -> dict[str, object]:
    """One JSON of every run found below `measured`. Its `scenarios` are those of the
    defaults, as `failure_matrix.py report` reads them: passed if every run did."""
    found: dict[str, dict[str, list[dict[str, object]]]] = {name: {} for name in ARMS}
    machines, missing = {}, []
    reports = {path.stem: path for path in measured.rglob("*.json")}
    for path in sorted(measured.rglob("machine__*.txt")):
        machines[path.stem.removeprefix("machine__")] = path.read_text(encoding="utf-8")
    for job, of_job in JOBS.items():
        for run in range(1, runs + 1):
            for arm in of_job.arms:
                path = reports.get(f"{arm}__{job}__{run}")
                if path is None:
                    missing.append(f"{arm}, {job}, run {run}")
                    continue
                for row in json.loads(path.read_text(encoding="utf-8"))["scenarios"]:
                    found[arm].setdefault(str(row["id"] or row["test"]), []).append(row)
    arms = {name: {"what": ARMS[name].what, "settings": dict(ARMS[name].settings),
                   "workers": ARMS[name].workers,
                   "rows": {id: _row(rows) for id, rows in of_arm.items()}}
            for name, of_arm in found.items()}
    return {"generated_at": datetime.now(UTC).isoformat(), "commit": commit, "runs": runs,
            "machines": machines, "missing": missing, "arms": arms,
            "scenarios": [_as_scenario(rows) for rows in found["defaults"].values()]}


def _row(rows: Sequence[dict[str, object]]) -> dict[str, object]:
    measured: dict[str, list[float]] = {}
    for row in rows:
        for name, value in (row.get("measures") or {}).items():  # type: ignore[attr-defined]
            measured.setdefault(name, []).append(float(value))
    recoveries = _recoveries(rows)
    return {
        "runs": len(rows), "passed": sum(row["outcome"] == "passed" for row in rows),
        "recovery_seconds": median(recoveries) if recoveries else None,
        "recovery_values": recoveries,
        "measures": {name: median(values) for name, values in measured.items()},
        "measure_values": measured,
        "failures": [row["failure"] for row in rows if row.get("failure")]}


def _recoveries(rows: Sequence[dict[str, object]]) -> list[float]:
    return [float(str(row["recovery_seconds"])) for row in rows
            if row.get("recovery_seconds") is not None]


def _as_scenario(rows: Sequence[dict[str, object]]) -> dict[str, object]:
    row = _row(rows)
    worst = next((r for r in rows if r["outcome"] != "passed"), rows[0])
    return {**worst, "recovery_seconds": row["recovery_seconds"], "measures": row["measures"],
            "notes": [f"{row['passed']} of {row['runs']} runs passed"]
            if row["passed"] != row["runs"] else []}


# --- the report ---------------------------------------------------------------

# (row, measure, what it is called, whether more is better)
SPEEDS = (
    ("P1", "reports_per_minute", "10 Reports at once: Reports per minute", True),
    ("P1", "p95_report_seconds", "10 Reports at once: seconds for 95% of them", False),
    ("F13a", "burst_reports_per_minute", "20 uploads at once: Reports per minute", True),
    ("F13a", "burst_p95_report_seconds", "20 uploads at once: seconds for 95% of them", False),
    ("F13b", "everyday_report_seconds", "An ordinary upload during a Batch: seconds", False),
)
OUTAGE = (
    ("reports_needing_retry", "Reports of 10 that somebody has to retry"),
    ("most_attempts", "Most attempts at one step"),
)


def _values(body: Mapping[str, object], arm: str, row: str, measure: str) -> list[float]:
    rows = body["arms"][arm]["rows"]  # type: ignore[index]
    return list(rows.get(row, {}).get("measure_values", {}).get(measure, []))


def _shown(values: Sequence[float]) -> str:
    """The median, and every run behind it."""
    if not values:
        return "not measured"
    return f"**{median(values):.2f}** ({', '.join(f'{v:.2f}' for v in sorted(values))})"


def verdict(without: Sequence[float], with_it: Sequence[float], *, more_is_better: bool) -> str:
    """A difference counts only if no run of one side is among those of the other."""
    if not without or not with_it:
        return "not measured"
    change = (median(with_it) - median(without)) / median(without) if median(without) else 0.0
    apart = min(with_it) > max(without) or max(with_it) < min(without)
    if not apart:
        return f"{change:+.0%}, no clear difference"
    return f"{change:+.0%}, {'better' if (change > 0) == more_is_better else 'worse'}"


def _comparison(body: Mapping[str, object], title: str, without: str, with_it: str,
                speeds: Sequence[tuple[str, str, str, bool]] = SPEEDS) -> list[str]:
    arms = body["arms"]
    lines = [f"## {title}", "",
             f"Without: {arms[without]['what']}. "  # type: ignore[index]
             f"With: {arms[with_it]['what']}.", "",  # type: ignore[index]
             "| Measure | Without | With | Change |", "|---|---|---|---|"]
    for row, measure, name, more in speeds:
        old, new = _values(body, without, row, measure), _values(body, with_it, row, measure)
        lines.append(f"| {name} | {_shown(old)} | {_shown(new)} | "
                     f"{verdict(old, new, more_is_better=more)} |")
    return [*lines, ""]


def _rows_side_by_side(body: Mapping[str, object], without: str, with_it: str) -> list[str]:
    def cell(row: Mapping[str, object] | None) -> str:
        if row is None:
            return "not run"
        took = row["recovery_seconds"]
        return (f"{row['passed']} of {row['runs']}"
                + ("" if took is None else f", {float(str(took)):.1f} s"))

    old = body["arms"][without]["rows"]  # type: ignore[index]
    new = body["arms"][with_it]["rows"]  # type: ignore[index]
    ids = [id for id, _ in failure_matrix._in_order(dict.fromkeys([*new, *old], {}))]
    return ["Runs that passed, and the median time to recover:", "",
            "| Row | Without | With |", "|---|---|---|",
            *(f"| {id} | {cell(old.get(id))} | {cell(new.get(id))} |" for id in ids), ""]


def render(path: Path, baseline: Path | None = None) -> str:
    body = json.loads(path.read_text(encoding="utf-8"))
    rows = body["arms"]["defaults"]["rows"].values()
    passed = sum(row["passed"] == row["runs"] for row in rows)
    lines = [
        "# Report processing after E2: what was measured", "",
        f"Commit `{body['commit'] or 'unknown'}`, {body['generated_at'][:10]}. Each number is the "
        f"median of up to {body['runs']} runs, with every run in brackets. What is compared ran "
        "on the same machine, one after another. Azure is a fake: the speeds compare versions "
        "and settings, and do not predict production.", "",
        f"**{passed} of {len(rows)} scenarios passed in every run with the settings as shipped.**",
        "", "A change is called better or worse only if no run of one side lies among those of "
        "the other.", ""]
    if body["missing"]:
        lines += ["Not measured: " + "; ".join(body["missing"]) + ".", ""]
    lines += _comparison(body, "Two lanes, with the same number of places",
                         "one-lane-4", "two-lanes-4")
    lines += ["F13b expects that the Batch is hardly further when the ordinary upload is done. "
              "That was written for 2 places; with 4 in one lane a Batch may use 3, so the row "
              "can fail there while its time is still measured.", ""]
    lines += _comparison(body, "The repair check", "no-repair-check", "defaults")
    lines += _rows_side_by_side(body, "no-repair-check", "defaults")
    lines += ["## The circuit breakers", "",
              "The vector store is away for half an hour (15 times faster), with 10 Reports.", "",
              "| Measure | Without | With |", "|---|---|---|"]
    for measure_name, name in OUTAGE:
        off, on = (_shown(_values(body, "defaults", row, measure_name))
                   for row in ("P2-off", "P2-on"))
        lines.append(f"| {name} | {off} | {on} |")
    lines += ["", *_comparison(body, "Before and after the epic", "before", "defaults", SPEEDS[:2]),
              "The target was: not more than 5% slower.", ""]
    lines += ["## Every row, as shipped", ""]
    matrix = failure_matrix.render(path, baseline, "E2").splitlines()
    lines += [f"##{line[1:]}" if line.startswith("# ") else f"#{line}" if line.startswith("## ")
              else line for line in matrix]
    machines = sorted(set(body["machines"].values()))
    return "\n".join([*lines, "", f"Machines: {'; '.join(machines) or 'not recorded'}."]) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="measure one job on this machine (needs Docker and uv)")
    r.add_argument("job", choices=list(JOBS))
    r.add_argument("--run", type=int, required=True, help="which repetition this is, from 1")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--before", type=Path, default=None,
                   help="a checkout of the code before the epic, to compare speeds with")
    c = sub.add_parser("combine", help="put the reports of every run into one JSON")
    c.add_argument("measured", type=Path)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--runs", type=int, default=RUNS)
    c.add_argument("--commit", default="")
    p = sub.add_parser("report", help="print the Markdown of a combined JSON")
    p.add_argument("combined", type=Path)
    p.add_argument("--baseline", type=Path, default=None)
    args = parser.parse_args()
    if args.command == "run":
        return measure(args.job, args.run, args.out, args.before)
    if args.command == "combine":
        body = combine(args.measured, runs=args.runs, commit=args.commit)
        args.out.write_text(json.dumps(body, indent=2), encoding="utf-8")
        return 0
    print(render(args.combined, args.baseline))
    return 0


if __name__ == "__main__":
    sys.exit(main())
