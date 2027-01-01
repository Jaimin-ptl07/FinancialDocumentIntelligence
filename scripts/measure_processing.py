"""Measure what the parts of reliable report processing are worth (E2 spec §10; #232).

Each part that stays only if it helps is switched off and on over the same failure
scenarios (tests/harness/processing), several times, and compared within each run: the
two sides of a run have one machine, one after another, as no two are equally fast. No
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
from typing import Any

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
    """Every second run in reverse, so that of each two arms now the one and now the other
    goes first: the first on a machine is at a disadvantage."""
    return list(arms) if run % 2 else list(reversed(arms))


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
    files = {path.stem: path for path in measured.rglob("*.json")}
    reports: dict[tuple[str, str, int], dict[str, Any]] = {}
    missing = []
    for job, of_job in JOBS.items():
        for run in range(1, runs + 1):
            for arm in of_job.arms:
                if path := files.get(f"{arm}__{job}__{run}"):
                    reports[arm, job, run] = json.loads(path.read_text(encoding="utf-8"))
                else:
                    missing.append(f"{arm}, {job}, run {run}")

    # A scenario that ends before it has said which row it is has only its test's name.
    rows = [row for report in reports.values() for row in report["scenarios"]]
    row_of = {row["test"]: row["id"] for row in rows if row["id"]}
    found: dict[str, dict[str, dict[int, dict[str, Any]]]] = {name: {} for name in ARMS}
    named = {id: next(r for r in rows if r["id"] == id) for id in row_of.values()}
    unnamed: dict[str, str] = {}  # the test of one that never said it -> its job
    for (arm, job, run), report in reports.items():
        for row in report["scenarios"]:
            id = row_of.get(row["test"])
            if id is None:
                id = str(row["test"]).rpartition("::")[2]
                unnamed[id] = job
            found[arm].setdefault(id, {})[run] = row
    return {
        "generated_at": datetime.now(UTC).isoformat(), "commit": commit, "runs": runs,
        "machines": {path.stem.removeprefix("machine__"): path.read_text(encoding="utf-8")
                     for path in sorted(measured.rglob("machine__*.txt"))},
        "order": _orders(reports), "missing": missing, "unnamed": unnamed,
        "arms": {name: {"what": ARMS[name].what, "settings": dict(ARMS[name].settings),
                        "workers": ARMS[name].workers,
                        "rows": {id: _row(by_run, runs) for id, by_run in of_arm.items()}}
                 for name, of_arm in found.items()},
        "scenarios": [_as_scenario(id, named.get(id, _UNNAMED), by_run, runs)
                      for id, by_run in found["defaults"].items()]}


# What is known of a scenario that ended early in every run of every arm.
_UNNAMED = {"fault": "not known: it ended before it named its row", "expected": "",
            "epic": "E2"}


def _orders(reports: Mapping[tuple[str, str, int], dict[str, Any]]) -> dict[str, list[str]]:
    """Job and run -> the arms in the order in which they ended on that machine."""
    ended: dict[str, list[tuple[str, str]]] = {}
    for (arm, job, run), report in reports.items():
        ended.setdefault(f"{job}__{run}", []).append((str(report.get("generated_at", "")), arm))
    return {machine: [arm for _, arm in sorted(arms)] for machine, arms in ended.items()}


def _row(by_run: Mapping[int, dict[str, Any]], runs: int) -> dict[str, Any]:
    """`runs`: how many there should be. One without a report did not pass."""
    measured: dict[str, list[float]] = {}
    for row in by_run.values():
        for name, value in (row.get("measures") or {}).items():
            measured.setdefault(name, []).append(float(value))
    took = [float(row["recovery_seconds"]) for row in by_run.values()
            if row.get("recovery_seconds") is not None]
    return {
        "runs": runs, "passed": sum(row["outcome"] == "passed" for row in by_run.values()),
        "recovery_seconds": median(took) if took else None,
        "measures": {name: median(values) for name, values in measured.items()},
        "by_run": {str(run): {key: row.get(key) for key in (
            "outcome", "recovery_seconds", "measures", "failure")}
            for run, row in sorted(by_run.items())}}


def _as_scenario(id: str, named: Mapping[str, Any], by_run: Mapping[int, dict[str, Any]],
                 runs: int) -> dict[str, Any]:
    row = _row(by_run, runs)
    worst = next((r for r in by_run.values() if r["outcome"] != "passed"), None)
    if worst is None and row["passed"] < runs:
        worst = {"outcome": "error", "failure": "a run without a report"}
    if worst is not None and named is _UNNAMED:
        worst = {**worst, "outcome": "failed"}
    any_run = next(iter(by_run.values()))
    return {**any_run, **{k: named[k] for k in ("fault", "expected", "epic")},
            "id": id, **(worst and {k: worst.get(k) for k in ("outcome", "failure")} or {}),
            "recovery_seconds": row["recovery_seconds"], "measures": row["measures"],
            "notes": [] if row["passed"] == runs else [f"{row['passed']} of {runs} runs passed"]}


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
# The spec's own margin for speed (§10). Less than this is called no difference.
MARGIN = 0.05

Body = Mapping[str, Any]


def _values(body: Body, arm: str, row: str, measure: str) -> dict[str, float]:
    """Run -> what was measured in it."""
    by_run = body["arms"][arm]["rows"].get(row, {}).get("by_run", {})
    return {run: float(seen["measures"][measure]) for run, seen in by_run.items()
            if measure in (seen["measures"] or {})}


def _all_runs(body: Body) -> list[str]:
    return [str(run) for run in range(1, body["runs"] + 1)]


def _shown(values: Mapping[str, float], runs: Sequence[str]) -> str:
    """The median, and behind it every run in order."""
    if not values:
        return "not measured"
    each = ", ".join(f"{values[run]:.2f}" if run in values else "none" for run in runs)
    return f"**{median(values.values()):.2f}** ({each})"


def verdict(without: Mapping[str, float], with_it: Mapping[str, float], runs: Sequence[str], *,
            more_is_better: bool) -> str:
    """The change within each run, as both sides of a run had the same machine. It is called
    better or worse only if every run was measured on both sides, all agree in direction,
    and the median change is more than `MARGIN`."""
    pairs = [run for run in runs if without.get(run) and run in with_it]
    if not pairs:
        return "not measured"
    changes = [(with_it[run] - without[run]) / without[run] for run in pairs]
    change = median(changes)
    text = f"{change:+.0%} ({', '.join(f'{c:+.0%}' for c in changes)})"
    if len(pairs) < len(runs):
        return f"{text}, only {len(pairs)} of {len(runs)} runs to compare: no verdict"
    agree = all(c > 0 for c in changes) or all(c < 0 for c in changes)
    if not agree or abs(change) <= MARGIN:
        return f"{text}, no clear difference"
    return f"{text}, {'better' if (change > 0) == more_is_better else 'worse'}"


def _comparison(body: Body, title: str, without: str, with_it: str,
                speeds: Sequence[tuple[str, str, str, bool]] = SPEEDS, *,
                every_row: bool = False) -> list[str]:
    """What two arms measured, which scenarios failed in them, and why. Without `every_row`
    only the scenarios that are measured are named."""
    arms, runs = body["arms"], _all_runs(body)
    lines = [f"## {title}", "",
             f"Without: {arms[without]['what']}. With: {arms[with_it]['what']}.", "",
             "| Measure | Without | With | Change, and in each run |", "|---|---|---|---|"]
    for row, measure_name, name, more in speeds:
        old = _values(body, without, row, measure_name)
        new = _values(body, with_it, row, measure_name)
        lines.append(f"| {name} | {_shown(old, runs)} | {_shown(new, runs)} | "
                     f"{verdict(old, new, runs, more_is_better=more)} |")
    ids = list(dict.fromkeys(row for row, *_ in speeds))
    every = {**arms[with_it]["rows"], **arms[without]["rows"]}
    no_result = [id for id in ids if id not in every]
    unnamed = [id for id, job in body["unnamed"].items() if job == "speed" and id in every]
    lines.append("")
    if every_row:
        ids = [id for id, _ in failure_matrix._in_order(every)]
    elif no_result and unnamed:
        ids = [id for id in ids if id in every] + unnamed
        lines += [f"No result under this name: {', '.join(no_result)}. A scenario that ended "
                  "before it named its row is listed by its test.", ""]
    return [*lines, *_rows_side_by_side(body, without, with_it, ids),
            *_failures(body, (without, with_it), ids)]


def _rows_side_by_side(body: Body, without: str, with_it: str, ids: Sequence[str]) -> list[str]:
    def cell(id: str, row: Mapping[str, Any] | None) -> str:
        if row is None:
            return "not run"
        if id in body["unnamed"]:
            return f"failed, {row['passed']} of {row['runs']}"
        took = row["recovery_seconds"]
        return (f"{row['passed']} of {row['runs']}"
                + ("" if took is None else f", {float(took):.1f} s"))

    old, new = body["arms"][without]["rows"], body["arms"][with_it]["rows"]
    return ["Runs that passed, and the median time to recover where there is one:", "",
            "| Row | Without | With |", "|---|---|---|",
            *(f"| {id} | {cell(id, old.get(id))} | {cell(id, new.get(id))} |" for id in ids), ""]


def _failures(body: Body, arms: Sequence[str], ids: Sequence[str]) -> list[str]:
    lines = []
    for arm in arms:
        for id in ids:
            row = body["arms"][arm]["rows"].get(id, {"by_run": {}})
            for run in _all_runs(body):
                seen = row["by_run"].get(run, {"outcome": "not run", "failure": "not run"})
                if seen["outcome"] != "passed":
                    why = str(seen["failure"] or seen["outcome"])[:300]
                    lines.append(f"- {id}, {body['arms'][arm]['what']}, run {run}: {why}")
    return ["What failed or is missing:", "", *lines, ""] if lines else ["Nothing failed.", ""]


def _limits(body: Body) -> list[str]:
    machines = sorted(set(body["machines"].values()))
    return [
        "## How far to trust this", "",
        f"- {body['runs']} runs are weak evidence: three runs that differ only by chance still "
        "agree in direction one time in four.",
        "- Which side went first on a machine, and so found it cold, differs from run to run but "
        "cannot be even in an odd number of runs. The order here:",
        *(f"  - {machine.replace('__', ', run ')}: {', '.join(order)}"
          for machine, order in sorted(body["order"].items())),
        "- With the breakers on, P2 always ran before P2 without them.",
        "- \"Before\" is slightly favoured: filing a Report and storing its figures were no steps "
        "then, so the time they took after the last step is not in its numbers.",
        "- Azure is a fake: the speeds compare versions and settings, and do not predict "
        "production.",
        f"- Machines: {'; '.join(machines) or 'not recorded'}.", ""]


def render(path: Path, baseline: Path | None = None) -> str:
    body = json.loads(path.read_text(encoding="utf-8"))
    rows, runs = body["arms"]["defaults"]["rows"].values(), _all_runs(body)
    passed = sum(row["passed"] == row["runs"] for row in rows)
    not_all = any(all(f"defaults, {job}, run {run}" in body["missing"] for run in runs)
                  for job in JOBS)
    lines = [
        "# Report processing after E2: what was measured", "",
        f"Commit `{body['commit'] or 'unknown'}`, {body['generated_at'][:10]}. Each number is the "
        f"median of {body['runs']} runs, with the runs in order in brackets. The two sides of a "
        "run had the same machine, one after the other.", "",
        f"**{passed} of {len(rows)} scenarios passed in every run with the settings as shipped"
        f"{', of those with a report' if not_all else ''}.**",
        "", "A change is called better or worse only if every run was measured on both sides, all "
        f"runs agree in direction, and the median change is more than {MARGIN:.0%}.", ""]
    if body["missing"]:
        lines += ["No report of: " + "; ".join(body["missing"]) + ".", ""]
    lines += _comparison(body, "Two lanes, with the same number of places",
                         "one-lane-4", "two-lanes-4")
    lines += ["F13b expects that the Batch is hardly further when the ordinary upload is done. "
              "That was written for 2 places; with 4 in one lane a Batch may use 3, so the row "
              "can fail there while its time is still measured.", ""]
    lines += _comparison(body, "The repair check", "no-repair-check", "defaults", every_row=True)
    lines += ["## The circuit breakers", "",
              "The vector store is away for half an hour (15 times faster), with 10 Reports.", "",
              "| Measure | Without | With |", "|---|---|---|"]
    for measure_name, name in OUTAGE:
        off, on = (_shown(_values(body, "defaults", row, measure_name), runs)
                   for row in ("P2-off", "P2-on"))
        lines.append(f"| {name} | {off} | {on} |")
    lines += ["", *_failures(body, ("defaults",), ("P2-off", "P2-on"))]
    lines += _comparison(body, "Before and after the epic", "before", "defaults", SPEEDS[:2])
    lines += ["The target was: not more than 5% slower.", "", *_limits(body)]
    lines += ["## Every row, as shipped", ""]
    matrix = failure_matrix.render(path, baseline, "E2").splitlines()
    lines += [f"##{line[1:]}" if line.startswith("# ") else f"#{line}" if line.startswith("## ")
              else line for line in matrix]
    return "\n".join(lines) + "\n"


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
