"""Run the failure matrix and report it (Epic #15 / S10 #39, design §13.4).

One command runs every fault-injection scenario of the shared harness
(tests/harness) and writes a table an operator reads before a deploy: each
row of the matrix, its fault, what was expected, pass/fail, and the recovery
time. With `--baseline`, it compares against an earlier run -- the before /
after report #15 asks for (completion rate, recovery times).

    # Run (needs Docker; no Azure) and report:
    uv run --directory backend python ../scripts/failure_matrix.py run \\
        --out ../eval-runs/failure-matrix

    # Render or compare reports already written:
    uv run --directory backend python ../scripts/failure_matrix.py report \\
        ../eval-runs/failure-matrix/<run>.json [--baseline <earlier>.json]

A release check, not a CI gate (ADR-0014): it takes minutes and real
containers. `run` exits non-zero if any scenario failed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
# Every harness scenario lives under tests/integration (they need its
# containers); `-m harness` selects them wherever they are.
SUITE = "tests/integration"


def _load(path: Path) -> dict[str, dict[str, object]]:
    body = json.loads(path.read_text(encoding="utf-8"))
    return {str(s["id"] or s["test"]): s for s in body["scenarios"]}


def _summary(rows: dict[str, dict[str, object]]) -> tuple[int, int, float | None]:
    passed = sum(1 for s in rows.values() if s["outcome"] == "passed")
    recoveries = [float(s["recovery_seconds"]) for s in rows.values()  # type: ignore[arg-type]
                  if s.get("recovery_seconds") is not None]
    return passed, len(rows), (max(recoveries) if recoveries else None)


def render(current: Path, baseline: Path | None = None) -> str:
    rows = _load(current)
    base = _load(baseline) if baseline else {}
    passed, total, worst = _summary(rows)
    lines = [f"# Failure matrix -- {current.stem}", "",
             f"**{passed}/{total} scenarios passed** "
             f"(completion rate {passed / total:.0%})" if total else "no scenarios",
             f"Worst recovery: {worst:.2f}s" if worst is not None else "", ""]
    if base:
        bp, bt, bw = _summary(base)
        lines += [f"Baseline {baseline.name if baseline else ''}: {bp}/{bt} passed"
                  + (f", worst recovery {bw:.2f}s" if bw is not None else ""), ""]
    header = "| Row | Fault | Expected | Result | Recovery (s) |"
    lines += [header + (" Before |" if base else ""),
              "|---|---|---|---|---|" + ("---|" if base else "")]
    for key, s in sorted(rows.items()):
        rec = s.get("recovery_seconds")
        row = (f"| {key} | {s['fault']} | {s['expected']} | "
               f"{'PASS' if s['outcome'] == 'passed' else str(s['outcome']).upper()} | "
               f"{'' if rec is None else f'{float(rec):.2f}'} |")  # type: ignore[arg-type]
        if base:
            b = base.get(key)
            if b is None:
                row += " (new) |"
            else:
                was = "PASS" if b["outcome"] == "passed" else str(b["outcome"]).upper()
                took = b.get("recovery_seconds")
                row += f" {was}{'' if took is None else f' / {took}s'} |"
        lines.append(row)
    notes = [(k, n) for k, s in sorted(rows.items()) for n in s.get("notes", [])]  # type: ignore[union-attr]
    if notes:
        lines += ["", "## Notes", ""] + [f"- **{k}**: {n}" for k, n in notes]
    return "\n".join(line for line in lines if line is not None) + "\n"


def run(out_dir: Path, baseline: Path | None, extra: list[str]) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report = (out_dir / f"{stamp}.json").resolve()
    cmd = [sys.executable, "-m", "pytest", SUITE, "-m", "harness", "-q", "-p",
           "no:cacheprovider", f"--harness-report={report}", *extra]
    print("running:", " ".join(cmd), flush=True)
    code = subprocess.call(cmd, cwd=BACKEND)
    if not report.exists():
        print("no scenarios ran", file=sys.stderr)
        return code or 1
    md = render(report, baseline)
    report.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    print(f"wrote {report} and {report.with_suffix('.md')}")
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="run every harness scenario and report")
    r.add_argument("--out", type=Path, default=ROOT / "eval-runs" / "failure-matrix")
    r.add_argument("--baseline", type=Path, default=None)
    r.add_argument("pytest_args", nargs="*", help="extra pytest arguments (after --)")
    p = sub.add_parser("report", help="render (and compare) reports already written")
    p.add_argument("report", type=Path)
    p.add_argument("--baseline", type=Path, default=None)
    args = parser.parse_args()
    if args.command == "run":
        return run(args.out, args.baseline, args.pytest_args)
    print(render(args.report, args.baseline))
    return 0


if __name__ == "__main__":
    sys.exit(main())
