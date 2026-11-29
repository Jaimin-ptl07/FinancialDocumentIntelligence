"""The agent load test (S10 #39, story 11; design §15): the numbers the extra
worker-queue decision (ADR-0015) rests on.

Against a running compose stack it submits N Agent runs at once (`/ask`,
each question a real supervisor run), optionally while a Report ingests,
and reports:

* p50 / p95 Agent run latency (submit -> terminal, from each run's record);
* ingestion delay (upload -> every stage done) beside the runs;
* worker saturation: the depth of the `fdi.agent` and default queues, and
  how many runs waited `queued` (sampled each poll);
* the decision ADR-0015's rule gives against the targets you pass.

    FDI_EVAL_EMAIL=... FDI_EVAL_PASSWORD=... \\
    uv run --directory backend python ../scripts/agent_load_test.py \\
        --endpoint http://localhost:9514 --runs 6 --pdf path/to/report.pdf \\
        --target-p95-run-seconds 120 --target-ingest-delay-seconds 900 \\
        --rabbitmq-api http://guest:guest@localhost:15672 --out ../eval-runs/load

OPT-IN and LIVE: every run calls Azure OpenAI and an upload calls Azure
Document Intelligence -- it costs money, so it is never run by CI or the
test suites (a user decision per run). The Invitee's daily spend cap and
rate limits apply: use the eval Invitee with limits raised for the test.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_answers import sign_in  # noqa: E402

QUESTIONS = (
    "What was TCS's consolidated revenue from operations in FY2025-26?",
    "How did Reliance Industries' profit after tax change between FY2024-25 and FY2025-26?",
    "Why did TCS's other income change in FY2025-26?",
    "Compare the operating margins of TCS and Reliance Industries in FY2025-26.",
    "What was Reliance Industries' total borrowings at the end of FY2025-26?",
    "What drove TCS's employee benefit expense in FY2025-26?",
)
TERMINAL = {"completed", "completed_partial", "failed", "cancelled"}


@dataclass
class RunTiming:
    run_id: str
    status: str
    latency_s: float


@dataclass
class LoadReport:
    started_at: str
    runs: int
    timings: list[RunTiming] = field(default_factory=list)
    ingest_delay_s: float | None = None
    max_queued_runs: int = 0
    queue_depth_max: dict[str, int] = field(default_factory=dict)

    def percentile(self, q: float) -> float | None:
        values = sorted(t.latency_s for t in self.timings)
        if not values:
            return None
        if len(values) == 1:
            return values[0]
        return statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1]


async def _run_ids(client: httpx.AsyncClient, job_ids: set[str]) -> dict[str, str]:
    runs = (await client.get("/api/v1/agent-runs", params={"limit": 200})).json()["runs"]
    found: dict[str, str] = {}
    for summary in runs:
        run = (await client.get(f"/api/v1/agent-runs/{summary['run_id']}")).json()
        if run.get("api_job_id") in job_ids:
            found[run["api_job_id"]] = run["run_id"]
    return found


async def _queue_depths(api: str | None) -> dict[str, int]:
    if not api:
        return {}
    async with httpx.AsyncClient(timeout=10) as rmq:
        body = (await rmq.get(f"{api.rstrip('/')}/api/queues")).json()
    return {q["name"]: int(q.get("messages", 0)) for q in body
            if q["name"] in ("fdi.agent", "celery")}


async def _ingest(client: httpx.AsyncClient, pdf: Path, limit_s: float) -> float:
    started = time.monotonic()
    with pdf.open("rb") as f:
        doc = (await client.post("/documents", files={
            "file": (pdf.name, f, "application/pdf")})).json()
    while time.monotonic() - started < limit_s:
        stages = (await client.get(f"/documents/{doc['id']}/stages")).json()["stages"]
        if stages and all(s.get("status") == "done" for s in stages):
            return time.monotonic() - started
        if any(s.get("status") == "failed" for s in stages):
            raise RuntimeError(f"ingestion failed: {stages}")
        await asyncio.sleep(5)
    raise TimeoutError("ingestion did not finish")


async def load(args: argparse.Namespace) -> LoadReport:
    report = LoadReport(started_at=datetime.now(UTC).isoformat(), runs=args.runs)
    async with httpx.AsyncClient(base_url=args.endpoint.rstrip("/") + "/",
                                 timeout=60) as client:
        await sign_in(client, os.environ["FDI_EVAL_EMAIL"], os.environ["FDI_EVAL_PASSWORD"])
        ingest = (asyncio.create_task(_ingest(client, args.pdf, args.timeout))
                  if args.pdf else None)
        submitted: dict[str, float] = {}
        for i in range(args.runs):
            r = await client.post("/ask", json={"question": QUESTIONS[i % len(QUESTIONS)]})
            r.raise_for_status()
            submitted[r.json()["job_id"]] = time.monotonic()
        run_of = await _run_ids(client, set(submitted))
        pending = dict(run_of)
        deadline = time.monotonic() + args.timeout
        while pending and time.monotonic() < deadline:
            queued = 0
            for job_id, run_id in list(pending.items()):
                run = (await client.get(f"/api/v1/agent-runs/{run_id}")).json()
                if run["status"] == "queued":
                    queued += 1
                if run["status"] in TERMINAL:
                    report.timings.append(RunTiming(
                        run_id, run["status"], round(time.monotonic() - submitted[job_id], 2)))
                    del pending[job_id]
            report.max_queued_runs = max(report.max_queued_runs, queued)
            for name, depth in (await _queue_depths(args.rabbitmq_api)).items():
                report.queue_depth_max[name] = max(report.queue_depth_max.get(name, 0), depth)
            await asyncio.sleep(args.poll)
        if ingest is not None:
            report.ingest_delay_s = round(await ingest, 2)
    return report


def decide(report: LoadReport, *, p95_target: float, ingest_target: float | None) -> str:
    """ADR-0015's rule: separate queues only when the shared pool misses a
    target set from the S1 baseline."""
    p95 = report.percentile(95)
    over_runs = p95 is not None and p95 > p95_target
    over_ingest = (ingest_target is not None and report.ingest_delay_s is not None
                   and report.ingest_delay_s > ingest_target)
    if not (over_runs or over_ingest):
        return "keep: extraction and report generation stay on the fdi.agent pool"
    why = []
    if over_runs:
        why.append(f"p95 run latency {p95:.1f}s > {p95_target:.0f}s")
    if over_ingest:
        why.append(f"ingestion delay {report.ingest_delay_s:.0f}s > {ingest_target:.0f}s")
    return "adopt fdi.extraction / fdi.reporting: " + "; ".join(why)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--runs", type=int, default=6)
    parser.add_argument("--pdf", type=Path, default=None, help="a Report to ingest meanwhile")
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--poll", type=float, default=3)
    parser.add_argument("--rabbitmq-api", default=None)
    parser.add_argument("--target-p95-run-seconds", type=float, required=True)
    parser.add_argument("--target-ingest-delay-seconds", type=float, default=None)
    parser.add_argument("--out", type=Path, default=Path("eval-runs") / "load")
    args = parser.parse_args()
    report = asyncio.run(load(args))
    decision = decide(report, p95_target=args.target_p95_run_seconds,
                      ingest_target=args.target_ingest_delay_seconds)
    body = asdict(report) | {"p50_run_s": report.percentile(50),
                             "p95_run_s": report.percentile(95), "decision": decision}
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(body, indent=2), encoding="utf-8")
    print(json.dumps({k: body[k] for k in ("p50_run_s", "p95_run_s", "decision")}, indent=2))
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
