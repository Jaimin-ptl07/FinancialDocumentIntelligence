"""Layer 7: run realistic user scenarios through the real Conversations API
and score them (spec: docs/groundtruth/benchmark/user-simulation/README.md).

    # Validate a dataset (schema + provenance against S1 v0 / ground truth)
    uv run --directory backend python ../scripts/eval_user_scenarios.py validate --dataset v1

    # Preview what a run would ask, without asking anything
    uv run --directory backend python ../scripts/eval_user_scenarios.py dry-run \\
        --dataset v1 --category multi_turn

    # Run (billed: needs --limit N or --yes), as the dedicated eval Invitee
    FDI_EVAL_EMAIL=eval@... FDI_EVAL_PASSWORD=... \\
    uv run --directory backend python ../scripts/eval_user_scenarios.py run \\
        --dataset v1 --endpoint http://localhost:9514 --limit 3 --out-dir ../eval-runs/user-sim

    # Finish an interrupted run (never re-posts a turn that was submitted)
    ... eval_user_scenarios.py resume --run-id <RUN_ID> --endpoint ... --yes

    # Re-score a stored run offline / compare two runs
    ... eval_user_scenarios.py report --run-id <RUN_ID>
    ... eval_user_scenarios.py diff --baseline <RUN_ID|report.json> --candidate <RUN_ID|report.json>

    # Exploratory scenarios from ground truth (never curated, never gate-eligible)
    ... eval_user_scenarios.py generate --version gen1

THE REAL PATH, NOT A SIMULATION OF IT
-------------------------------------
Each scenario is one Conversation (`POST /api/v1/conversations`); each turn
is one message posted to it, admitted exactly like `/ask` (same job, same
per-Invitee concurrency limit and daily spend cap) and answered by the
supervisor, which reads the Conversation's earlier messages itself. Nothing
here passes earlier answers back as context: continuity is the system's.
After a turn's job finishes, the runner reads its result (`/jobs/{id}/result`),
its Agent run (`/api/v1/agent-runs/{id}`: intent, scope, conversation, usage)
and the run's tasks (specialists), and the usage the job billed
(`/jobs/{id}/usage`) -- the public API only.

TRACEABILITY
------------
Every turn is posted with `X-Request-ID: l7.<run>.<scenario>.t<turn>`; the
API keeps it verbatim as the job's and Agent run's correlation id, so a turn
is found by that id in logs, `fdi-agent costs` and (when the stack sends
traces) Langfuse. Nothing here needs the observability stack to be up.

THE JOURNAL, AND WHY RESUME IS SAFE
-----------------------------------
`<out-dir>/<run-id>/journal.jsonl` is append-only and fsync'd per event:
run_started, conversation, turn_submitted (job + run ids, BEFORE polling),
turn_observed, turn_judged, scenario_finished. `resume` replays it: finished
scenarios are skipped; a turn that was submitted but not observed is
re-polled by its job id -- never posted again (posting is not idempotent);
the rest continue in the SAME Conversation. Only a 429 (not admitted) is
retried; any other failed POST is recorded as an execution error, because
whether the server took it is unknown.

WHAT IS STORED
--------------
Answer text, citation locations, tool names (not tool results -- those are
document content), resolved scope, verified claims' key and value, usage,
timing and ids. No credentials. Tool results are used in memory for the
optional judge and dropped.

COST
----
`run` and `resume` print the expected spend first: turns x the average cost
of the eval Invitee's recent `ask` jobs (`fdi.modules.evaluation.domain.cost.estimate_spend`;
conversation messages are `ask` jobs). They refuse without `--limit N` or
`--yes`; with no history there is no estimate and `--limit` is required.
`--max-spend INR` refuses a run whose estimate exceeds it.

Exit codes: 0 done; 1 refused or invalid input; 2 dataset invalid.
The report is a measurement, not a gate.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import json
import os
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import structlog

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_answers import (  # noqa: E402
    AskJobAdapter,
    AzureJudge,
    Judge,
    git_commit,
    load_benchmark,
    render_diff_markdown,
    sign_in,
    spend_line,
    take_eval_credentials,
)

from fdi.modules.evaluation.domain.ask_result import tool_results  # noqa: E402
from fdi.modules.evaluation.domain.benchmark import (  # noqa: E402
    BenchmarkError,
    fact_lookup_benchmark,
)
from fdi.modules.evaluation.domain.cost import estimate_spend  # noqa: E402
from fdi.modules.evaluation.domain.scenarios.generate import generate_exploratory  # noqa: E402
from fdi.modules.evaluation.domain.scenarios.models import (  # noqa: E402
    Scenario,
    ScenarioDataset,
    ScenarioDatasetError,
    ScenarioFilter,
    ScenarioTurn,
    check_provenance,
    correlation_id,
    parse_dataset,
    validate_filter,
)
from fdi.modules.evaluation.domain.scenarios.observe import (  # noqa: E402
    TurnObservation,
    failed_turn,
    observation_from_bodies,
    observation_from_json,
    observation_to_json,
)
from fdi.modules.evaluation.domain.scenarios.report import (  # noqa: E402
    MODE,
    TurnJudgement,
    build_report,
    judge_item,
    judgement_from_json,
    judgement_to_json,
    render_markdown,
    turn_judgement,
)
from fdi.modules.evaluation.domain.scenarios.scoring import score_scenario_safe  # noqa: E402
from fdi.modules.research.domain.report_diff import diff_reports  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK_DIR = ROOT / "docs" / "groundtruth" / "benchmark"
USER_SIM_DIR = BENCHMARK_DIR / "user-simulation"
EXPLORATORY_DIR = USER_SIM_DIR / "exploratory"
S1_DIR = BENCHMARK_DIR / "v0"
SCHEMA = ROOT / "docs" / "architecture" / "field-extraction-schema.v4_3.json"
GT_DIR = ROOT / "docs" / "groundtruth"

POLL_INTERVAL = 2.0
# Twice the agent's default 15-minute wall clock would be the llm_eval
# bound; a user-facing turn that takes 15 minutes has failed already.
TURN_TIMEOUT = 900.0
GET_ATTEMPTS = 3
# Admitting a message can be slow on a busy laptop stack (a live run saw ~60s).
POST_TIMEOUT = 120.0
# After a POST whose outcome is unknown: how long to look for the job it
# may have created before calling the turn lost.
RECOVER_WINDOW = 180.0

log = structlog.get_logger("fdi.eval.user_sim")


# --------------------------------------------------------------------------
# Dataset
# --------------------------------------------------------------------------


def dataset_dir(spec: str) -> Path:
    """A version under user-simulation/ ("v1"), or a directory holding a
    manifest.json."""
    path = Path(spec)
    if (path / "manifest.json").is_file():
        return path.resolve()
    return (USER_SIM_DIR / spec).resolve()


def load_dataset(spec: str) -> ScenarioDataset:
    d = dataset_dir(spec)
    manifest_path = d / "manifest.json"
    if not manifest_path.is_file():
        raise ScenarioDatasetError(f"no manifest.json in {d}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = {}
    for entry in manifest.get("files", []) if isinstance(manifest, Mapping) else []:
        path = entry.get("path") if isinstance(entry, Mapping) else None
        if isinstance(path, str) and (d / path).is_file():
            files[path] = json.loads((d / path).read_text(encoding="utf-8"))
    # Files on disk the manifest forgot are an error too.
    for p in sorted(d.rglob("*.json")):
        rel = p.relative_to(d).as_posix()
        if rel != "manifest.json" and rel not in files:
            files[rel] = json.loads(p.read_text(encoding="utf-8"))
    return parse_dataset(manifest, files)


def scenario_filter(args: argparse.Namespace) -> ScenarioFilter:
    return ScenarioFilter(
        categories=tuple(args.category or ()), complexities=tuple(args.complexity or ()),
        personas=tuple(args.persona or ()), tags=tuple(args.tag or ()),
        scenario_ids=tuple(args.scenario or ()), limit=args.limit)


# --------------------------------------------------------------------------
# Journal
# --------------------------------------------------------------------------


class Journal:
    """Append-only JSONL, one event per line, flushed and fsync'd as written,
    so a crash loses at most the event being written (a torn last line is
    skipped on replay)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()

    async def append(self, event: str, **body: object) -> None:
        line = json.dumps({"event": event, "at": datetime.now(UTC).isoformat(), **body},
                          ensure_ascii=False, default=str)
        async with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())

    @staticmethod
    def read(path: Path) -> list[dict[str, object]]:
        events = []
        if not path.is_file():
            return events
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                body = json.loads(line)
            except json.JSONDecodeError:
                continue  # a torn final line from a crash mid-write
            if isinstance(body, dict):
                events.append(body)
        return events


@dataclasses.dataclass
class Progress:
    """One scenario's state, rebuilt from the journal."""

    conversation_id: str | None = None
    submitted: dict[int, dict[str, object]] = dataclasses.field(default_factory=dict)
    observed: dict[int, TurnObservation] = dataclasses.field(default_factory=dict)
    judged: dict[int, TurnJudgement] = dataclasses.field(default_factory=dict)
    finished: bool = False


def replay(events: Sequence[Mapping[str, object]]) -> dict[str, Progress]:
    state: dict[str, Progress] = {}
    for e in events:
        sid = e.get("scenario_id")
        if not isinstance(sid, str):
            continue
        p = state.setdefault(sid, Progress())
        kind = e.get("event")
        if kind == "conversation":
            p.conversation_id = str(e["conversation_id"])
        elif kind == "turn_submitted":
            p.submitted[int(e["turn_id"])] = dict(e)  # type: ignore[arg-type]
        elif kind == "turn_observed":
            o = observation_from_json(e["observation"])  # type: ignore[arg-type]
            p.observed[o.turn_id] = o
        elif kind == "turn_judged":
            j = judgement_from_json(e["judgement"])  # type: ignore[arg-type]
            p.judged[j.turn_id] = j
        elif kind == "scenario_finished":
            p.finished = True
    return state


# --------------------------------------------------------------------------
# Runner: the Conversations API, one scenario at a time per worker slot.
# --------------------------------------------------------------------------


class ScenarioRunner:
    """Drives scenarios through the public API. Never raises for one turn:
    every failure becomes a `TurnObservation` with an error. `sleep` and
    `clock` are injectable so a test can play the worker while it waits."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        journal: Journal,
        run_id: str,
        *,
        judge: Judge | None = None,
        poll_interval: float = POLL_INTERVAL,
        turn_timeout: float = TURN_TIMEOUT,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._journal = journal
        self._run_id = run_id
        self._judge = judge
        self._poll = poll_interval
        self._timeout = turn_timeout
        self._sleep = sleep
        self._clock = clock
        self._usage = AskJobAdapter(client)

    # -- HTTP helpers -----------------------------------------------------

    async def _get(self, path: str) -> httpx.Response:
        """GET is idempotent: retried on transport errors and 502/503/504."""
        delay = 1.0
        for attempt in range(GET_ATTEMPTS):
            try:
                r = await self._client.get(path)
            except httpx.TransportError:
                if attempt == GET_ATTEMPTS - 1:
                    raise
            else:
                if r.status_code not in (502, 503, 504) or attempt == GET_ATTEMPTS - 1:
                    return r
            await self._sleep(delay)
            delay *= 2
        raise AssertionError("unreachable")

    async def _post_admitted(self, path: str, body: Mapping[str, object],
                             headers: Mapping[str, str] | None = None) -> httpx.Response:
        """POST, retried ONLY on 429 -- a request that was not admitted was
        not executed. A 429 for the per-Invitee job limit waits for the
        jobs it names to finish (bounded by the turn timeout) rather than
        giving up. A transport error propagates: the server may or may not
        have taken the request, so the caller must not retry blindly."""
        deadline = self._clock() + self._timeout
        attempt = 0
        while True:
            r = await self._client.post(path, json=dict(body), headers=dict(headers or {}),
                                        timeout=max(POST_TIMEOUT, self._client.timeout.read or 0))
            if r.status_code != 429 or self._clock() >= deadline or _is_spend_cap(r):
                return r
            attempt += 1
            active = _active_job_ids(r)
            log.info("post.throttled", path=path, attempt=attempt, active_jobs=active)
            if active:
                await self._wait_for_jobs(active, deadline)
            else:
                retry_after = r.headers.get("retry-after", "")
                await self._sleep(float(retry_after) if retry_after.isdigit()
                                  else min(5.0 * attempt, 30.0))

    async def _wait_for_jobs(self, job_ids: Sequence[str], deadline: float) -> None:
        for job_id in job_ids:
            while self._clock() < deadline:
                r = await self._get(f"/jobs/{job_id}")
                if r.status_code != 200 or r.json().get("status") in ("succeeded", "failed"):
                    break
                await self._sleep(self._poll)

    async def _recover_submission(self, corr: str, conversation_id: str, query: str
                                  ) -> tuple[str, str] | None:
        """(job id, run id) of the job a POST with an unknown outcome created,
        found by its unique correlation id -- or None if no such job shows up
        within RECOVER_WINDOW. Read-only: nothing is ever re-posted."""
        deadline = self._clock() + RECOVER_WINDOW
        while True:
            r = await self._get("/jobs?kind=ask&limit=50")
            if r.status_code == 200:
                job = next((j for j in r.json().get("jobs", [])
                            if j.get("correlation_id") == corr), None)
                if job is not None:
                    run_id = await self._run_for_job(conversation_id, query, str(job["job_id"]))
                    if run_id is not None:
                        return str(job["job_id"]), run_id
            if self._clock() >= deadline:
                return None
            await self._sleep(max(self._poll, 5.0))

    async def _run_for_job(self, conversation_id: str, query: str, job_id: str) -> str | None:
        r = await self._get(f"/api/v1/conversations/{conversation_id}/messages")
        if r.status_code != 200:
            return None
        candidates = [m.get("run_id") for m in r.json().get("messages", [])
                      if m.get("role") == "user" and m.get("text") == query and m.get("run_id")]
        for run_id in reversed(candidates):
            run = await self._agent_run(str(run_id))
            if run is not None and run.get("api_job_id") == job_id:
                return str(run_id)
        return None
    # -- scenario ---------------------------------------------------------

    async def run_scenario(self, scenario: Scenario, progress: Progress) -> None:
        if progress.finished:
            return
        sid = scenario.scenario_id
        conversation_id = progress.conversation_id
        if conversation_id is None:
            conversation_id, error = await self._create_conversation(scenario)
            if conversation_id is None:
                for turn in scenario.conversation:
                    if turn.turn_id not in progress.observed:
                        await self._observed(sid, failed_turn(
                            turn.turn_id, f"conversation not created: {error}", "infrastructure"))
                await self._journal.append("scenario_finished", scenario_id=sid)
                return
            await self._journal.append("conversation", scenario_id=sid,
                                       conversation_id=conversation_id)
        for turn in scenario.conversation:
            if turn.turn_id in progress.observed:
                continue
            submitted = progress.submitted.get(turn.turn_id)
            if submitted is not None:
                log.info("turn.repoll", scenario=sid, turn=turn.turn_id, job=submitted["job_id"])
                observation, body = await self._await_turn(
                    turn.turn_id, str(submitted["job_id"]), str(submitted["run_id"]),
                    str(submitted["correlation_id"]), self._clock())
            else:
                observation, body = await self._submit(scenario, turn, conversation_id)
            await self._observed(sid, observation)
            if self._judge is not None and observation.executed and body is not None:
                await self._judge_turn(scenario, turn, observation, body)
        await self._journal.append("scenario_finished", scenario_id=sid)

    async def _observed(self, sid: str, o: TurnObservation) -> None:
        log.info("turn.observed", scenario=sid, turn=o.turn_id, kind=o.response_kind,
                 error=o.error, correlation_id=o.correlation_id,
                 latency_s=round(o.latency_s, 1))
        await self._journal.append("turn_observed", scenario_id=sid,
                                   observation=observation_to_json(o))

    async def _create_conversation(self, scenario: Scenario) -> tuple[str | None, str]:
        title = f"L7 {scenario.scenario_id} {self._run_id[:8]}"
        try:
            r = await self._post_admitted("/api/v1/conversations", {"title": title})
        except httpx.HTTPError as exc:
            return None, f"{type(exc).__name__}: {exc}"
        if r.status_code != 201:
            return None, f"POST /api/v1/conversations returned {r.status_code}: {r.text[:300]}"
        return str(r.json()["conversation_id"]), ""

    async def _submit(self, scenario: Scenario, turn: ScenarioTurn, conversation_id: str
                      ) -> tuple[TurnObservation, Mapping[str, object] | None]:
        sid = scenario.scenario_id
        corr = correlation_id(self._run_id, sid, turn.turn_id)
        body: dict[str, object] = {"message": turn.user_query}
        if turn.context:
            body["context"] = dict(turn.context)
        started = self._clock()
        try:
            r = await self._post_admitted(f"/api/v1/conversations/{conversation_id}/messages",
                                          body, {"X-Request-ID": corr})
        except httpx.HTTPError as exc:
            # The server may have admitted it anyway: find the job by its
            # correlation id instead of re-posting (which could ask twice).
            log.warning("turn.submission_unknown", scenario=sid, turn=turn.turn_id,
                        correlation_id=corr, error=type(exc).__name__)
            found = await self._recover_submission(corr, conversation_id, turn.user_query)
            if found is None:
                return failed_turn(
                    turn.turn_id, f"submission outcome unknown ({type(exc).__name__}: {exc}); "
                    f"no job with correlation id {corr} appeared; not retried",
                    "infrastructure", correlation_id=corr,
                    latency_s=self._clock() - started), None
            job_id, run_id = found
            log.info("turn.recovered", scenario=sid, turn=turn.turn_id, job=job_id, run=run_id)
            await self._journal.append("turn_submitted", scenario_id=sid, turn_id=turn.turn_id,
                                       job_id=job_id, run_id=run_id, correlation_id=corr,
                                       conversation_id=conversation_id, recovered=True)
            return await self._await_turn(turn.turn_id, job_id, run_id, corr, started)
        if r.status_code != 202:
            return failed_turn(turn.turn_id, f"POST .../messages returned {r.status_code}: "
                               f"{r.text[:300]}", "infrastructure", correlation_id=corr,
                               latency_s=self._clock() - started), None
        posted = r.json()
        job_id, run_id = str(posted["job_id"]), str(posted["run_id"])
        await self._journal.append("turn_submitted", scenario_id=sid, turn_id=turn.turn_id,
                                   job_id=job_id, run_id=run_id, correlation_id=corr,
                                   conversation_id=conversation_id)
        log.info("turn.submitted", scenario=sid, turn=turn.turn_id, job=job_id, run=run_id,
                 correlation_id=corr)
        return await self._await_turn(turn.turn_id, job_id, run_id, corr, started)

    async def _await_turn(self, turn_id: int, job_id: str, run_id: str, corr: str,
                          started: float) -> tuple[TurnObservation, Mapping[str, object] | None]:
        known = {"job_id": job_id, "run_id": run_id, "correlation_id": corr}
        deadline = started + self._timeout
        try:
            while True:
                polled = await self._get(f"/jobs/{job_id}")
                if polled.status_code != 200:
                    return failed_turn(turn_id, f"GET /jobs/{job_id} returned "
                                       f"{polled.status_code}", "infrastructure",
                                       latency_s=self._clock() - started, **known), None
                job = polled.json()
                if job["status"] in ("succeeded", "failed"):
                    break
                if self._clock() >= deadline:
                    await self._cancel(run_id)
                    return failed_turn(turn_id, f"timed out after {self._timeout:g}s; job "
                                       f"{job_id} still {job['status']} (run cancelled)",
                                       "infrastructure", latency_s=self._clock() - started,
                                       **known), None
                await self._sleep(self._poll)
            latency = self._clock() - started
            run_body = await self._agent_run(run_id)
            if job["status"] == "failed":
                run_failed = isinstance(run_body, Mapping) and run_body.get("status") == "failed"
                reason = (run_body or {}).get("error") if run_failed else job.get("error")
                return failed_turn(turn_id, f"job {job_id} failed: {reason}",
                                   "orchestration" if run_failed else "infrastructure",
                                   latency_s=latency, run_status=(run_body or {}).get("status"),
                                   **known), None
            result = await self._get(f"/jobs/{job_id}/result")
            if result.status_code != 200:
                return failed_turn(turn_id, f"GET /jobs/{job_id}/result returned "
                                   f"{result.status_code}", "infrastructure",
                                   latency_s=latency, **known), None
            body = result.json()
            body = body if isinstance(body, Mapping) else {}
            tasks_r = await self._get(f"/api/v1/agent-runs/{run_id}/tasks")
            tasks = tasks_r.json().get("tasks", []) if tasks_r.status_code == 200 else []
            usage = await self._usage.usage(job_id)
        except httpx.HTTPError as exc:
            return failed_turn(turn_id, f"{type(exc).__name__}: {exc}", "infrastructure",
                               latency_s=self._clock() - started, **known), None
        return observation_from_bodies(
            turn_id, job_result=body, agent_run=run_body, tasks=tasks, latency_s=latency,
            usage=usage, job_id=job_id, run_id=run_id, correlation_id=corr), body

    async def _agent_run(self, run_id: str) -> Mapping[str, object] | None:
        r = await self._get(f"/api/v1/agent-runs/{run_id}")
        return r.json() if r.status_code == 200 else None

    async def _cancel(self, run_id: str) -> None:
        """Best effort: a timed-out turn must not keep spending."""
        try:
            await self._client.post(f"/api/v1/agent-runs/{run_id}/cancel")
        except httpx.HTTPError:
            log.warning("turn.cancel_failed", run=run_id)

    async def _judge_turn(self, scenario: Scenario, turn: ScenarioTurn, o: TurnObservation,
                          body: Mapping[str, object]) -> None:
        item = judge_item(scenario, turn)
        if item is None or self._judge is None:
            return
        judged = await self._judge.judge(item, o.answer or "", tool_results(body.get("tool_trace")))
        j = turn_judgement(scenario, turn, judged.judgement, trace_id=judged.trace_id,
                           usage=judged.usage)
        await self._journal.append("turn_judged", scenario_id=scenario.scenario_id,
                                   judgement=judgement_to_json(j))


def _is_spend_cap(r: httpx.Response) -> bool:
    """A 429 for the Invitee's daily spend cap: its Retry-After is the time to
    the UTC reset (hours), so waiting would stall the run silently."""
    try:
        body = r.json()
    except ValueError:
        return False
    return isinstance(body, Mapping) and body.get("reason") == "daily_cost_cap"


def _active_job_ids(r: httpx.Response) -> list[str]:
    try:
        body = r.json()
    except ValueError:
        return []
    ids = body.get("active_job_ids") if isinstance(body, Mapping) else None
    return [str(i) for i in ids] if isinstance(ids, list) else []


async def run_scenarios(runner: ScenarioRunner, scenarios: Sequence[Scenario],
                        progress: Mapping[str, Progress], concurrency: int) -> None:
    """Scenarios run concurrently up to `concurrency`; a scenario's turns run
    in order. The default concurrency (1) matches the per-Invitee job limit."""
    gate = asyncio.Semaphore(max(1, concurrency))

    async def one(s: Scenario) -> None:
        async with gate:
            await runner.run_scenario(s, progress.get(s.scenario_id) or Progress())

    await asyncio.gather(*(one(s) for s in scenarios))


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------


def report_from_run(run_dir: Path, dataset: ScenarioDataset) -> dict[str, object]:
    """Re-score a run from its journal: offline, deterministic."""
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    progress = replay(Journal.read(run_dir / "journal.jsonl"))
    by_id = dataset.by_id()
    chosen = [by_id[s] for s in meta["selected"] if s in by_id]
    observations = {s.scenario_id: progress[s.scenario_id].observed if s.scenario_id in progress
                    else {} for s in chosen}
    scores = [score_scenario_safe(s, observations[s.scenario_id]) for s in chosen]
    judgements = None
    if meta.get("judge"):
        judgements = [j for s in chosen if s.scenario_id in progress
                      for j in progress[s.scenario_id].judged.values()]
    unfinished = [s.scenario_id for s in chosen
                  if not (s.scenario_id in progress and progress[s.scenario_id].finished)]
    stamp = {
        "benchmark_version": dataset.version, "dataset": dataset.name, "track": dataset.track,
        "gate_eligible": dataset.gate_eligible, "fingerprint": dataset.fingerprint,
        "run_id": meta["run_id"], "endpoint": meta.get("endpoint"),
        "git_commit": meta.get("git_commit"), "started_at": meta.get("started_at"),
        "judge": meta.get("judge"), "filters": meta.get("filters"),
        "concurrency": meta.get("concurrency"), "scenarios_selected": len(chosen),
        "scenarios_unfinished": unfinished, "mode": MODE,
    }
    if meta.get("fingerprint") != dataset.fingerprint:
        stamp["dataset_changed_since_run"] = True
    return build_report(scenarios=chosen, scores=scores, observations=observations,
                        stamp=stamp, judgements=judgements)


def write_report(run_dir: Path, report: Mapping[str, object]) -> None:
    (run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
    (run_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")


def summary_line(report: Mapping[str, object]) -> str:
    s = report["summary"]
    assert isinstance(s, Mapping)
    st = s["statuses"]
    rate = s["pass_rate"]["rate"]  # type: ignore[index]
    return (f"{s['scenarios']} scenario(s): {st['pass']} pass, {st['fail']} fail, "  # type: ignore[index]
            f"{st['error']} execution error, {st['inconclusive']} inconclusive, "  # type: ignore[index]
            f"{st['evaluation_error']} evaluation error; pass rate "  # type: ignore[index]
            + (f"{100 * rate:.1f}%" if rate is not None else "-"))


def resolve_report(ref: str, out_dir: Path) -> Path:
    p = Path(ref)
    if p.is_file():
        return p
    if (p / "report.json").is_file():
        return p / "report.json"
    return out_dir / ref / "report.json"


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------


_JSON_OUT = None  # set by main() under --json


def _emit(args: argparse.Namespace, body: Mapping[str, object]) -> None:
    if getattr(args, "json", False):
        # main() sends human-readable output to stderr under --json, so stdout
        # carries exactly one JSON document.
        print(json.dumps(body, indent=2, ensure_ascii=False, default=str), file=_JSON_OUT)


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        ds = load_dataset(args.dataset)
    except (ScenarioDatasetError, json.JSONDecodeError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        _emit(args, {"valid": False, "error": str(exc)})
        return 2
    try:
        errors, warnings = check_provenance(ds, load_benchmark(S1_DIR))
    except BenchmarkError as exc:
        errors, warnings = [f"S1 benchmark unreadable: {exc}"], []
    turns = sum(len(s.conversation) for s in ds.scenarios)
    print(f"{ds.name} {ds.version} ({ds.track}{', gate-eligible' if ds.gate_eligible else ''}): "
          f"{len(ds.scenarios)} scenarios, {turns} turns; fingerprint {ds.fingerprint[:12]}")
    for w in warnings:
        print(f"  warning: {w}")
    for e in errors:
        print(f"  ERROR: {e}", file=sys.stderr)
    _emit(args, {"valid": not errors, "dataset": ds.name, "version": ds.version,
                 "track": ds.track, "scenarios": len(ds.scenarios), "turns": turns,
                 "errors": errors, "warnings": warnings, "fingerprint": ds.fingerprint})
    return 2 if errors else 0


def _select(args: argparse.Namespace) -> tuple[ScenarioDataset, tuple[Scenario, ...]] | int:
    try:
        ds = load_dataset(args.dataset)
    except (ScenarioDatasetError, json.JSONDecodeError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    f = scenario_filter(args)
    problems = validate_filter(f, ds)
    if problems:
        print("refused: " + "; ".join(problems), file=sys.stderr)
        return 1
    chosen = f.apply(ds.scenarios)
    if not chosen:
        print("refused: the filters select no scenario", file=sys.stderr)
        return 1
    return ds, chosen


def cmd_dry_run(args: argparse.Namespace) -> int:
    selected = _select(args)
    if isinstance(selected, int):
        return selected
    ds, chosen = selected
    turns = sum(len(s.conversation) for s in chosen)
    print(f"{ds.name} {ds.version} ({ds.track}): {len(chosen)} of {len(ds.scenarios)} "
          f"scenario(s), {turns} billed turn(s) if run\n")
    print("| scenario | category | complexity | persona | turns | first query |")
    print("|---|---|---|---|---:|---|")
    for s in chosen:
        print(f"| {s.scenario_id} | {s.category} | {s.complexity} | {s.persona} | "
              f"{len(s.conversation)} | {s.conversation[0].user_query[:70]} |")
    _emit(args, {"dataset": ds.name, "version": ds.version, "scenarios": len(chosen),
                 "turns": turns, "selected": [s.scenario_id for s in chosen]})
    return 0


async def _client_for(args: argparse.Namespace) -> httpx.AsyncClient | int:
    credentials = take_eval_credentials(args)
    if credentials is None:
        print("refused: set FDI_EVAL_EMAIL / FDI_EVAL_PASSWORD (or --email / --password)",
              file=sys.stderr)
        return 1
    client = httpx.AsyncClient(base_url=args.endpoint, timeout=args.http_timeout)
    try:
        await sign_in(client, *credentials)
    except httpx.HTTPError as exc:
        await client.aclose()
        print(f"refused: could not sign in as the eval Invitee: {exc}", file=sys.stderr)
        return 1
    return client


async def _confirm_spend(args: argparse.Namespace, client: httpx.AsyncClient, turns: int,
                         judge: Judge | None, judged_turns: int) -> bool:
    costs = await AskJobAdapter(client).recent_item_costs()
    judge_costs = await judge.recent_costs() if judge is not None else []
    estimate = estimate_spend(turns, costs, judged_items=judged_turns,
                              recent_judge_costs=judge_costs)
    print(spend_line(estimate))
    if not (args.yes or args.limit):
        print("refused: this run calls a billed endpoint; pass --limit N or --yes",
              file=sys.stderr)
        return False
    if estimate.average_cost_inr is None and not args.limit:
        print("refused: no spend history to estimate from (a first run); pass --limit N",
              file=sys.stderr)
        return False
    total = estimate.total_cost_inr
    if args.max_spend is not None and total is not None and total > args.max_spend:
        print(f"refused: estimate INR {total:.2f} exceeds --max-spend {args.max_spend:.2f}",
              file=sys.stderr)
        return False
    return True


def _judge_for(args: argparse.Namespace, run_id: str) -> Judge | None | str:
    if not args.judge:
        return None
    built = AzureJudge.from_environment(run_id)
    return built


async def _execute(args: argparse.Namespace, run_dir: Path, ds: ScenarioDataset,
                   chosen: Sequence[Scenario], meta: Mapping[str, object],
                   progress: dict[str, Progress]) -> int:
    if not (args.yes or args.limit):
        # Refused before signing in: a mistaken invocation touches nothing.
        print("refused: this run calls a billed endpoint; pass --limit N or --yes",
              file=sys.stderr)
        return 1
    # FDI_EVAL_* leave the environment before --judge builds Settings, which
    # rejects every FDI_ variable it does not know; the flags keep them.
    if (credentials := take_eval_credentials(args)) is not None:
        args.email, args.password = credentials
    judge = _judge_for(args, str(meta["run_id"]))
    if isinstance(judge, str):
        print(f"refused: --judge cannot run here: {judge}", file=sys.stderr)
        return 1
    client = await _client_for(args)
    if isinstance(client, int):
        return client
    try:
        remaining = [s for s in chosen if not progress.get(s.scenario_id, Progress()).finished]
        turns = sum(len(s.conversation) - len(progress.get(s.scenario_id, Progress()).observed)
                    for s in remaining)
        judged = sum(1 for s in remaining for t in s.conversation if judge_item(s, t) is not None)
        print(f"{len(remaining)} scenario(s), {turns} turn(s) to run "
              f"({len(chosen) - len(remaining)} already finished)")
        if not await _confirm_spend(args, client, turns, judge, judged if judge else 0):
            return 1
        journal = Journal(run_dir / "journal.jsonl")
        await journal.append("run_started", run_id=meta["run_id"], resumed=bool(progress))
        runner = ScenarioRunner(client, journal, str(meta["run_id"]), judge=judge,
                                poll_interval=args.poll_interval, turn_timeout=args.turn_timeout)
        await run_scenarios(runner, remaining, progress, args.concurrency)
    finally:
        await client.aclose()
    report = report_from_run(run_dir, ds)
    write_report(run_dir, report)
    print(summary_line(report))
    print(f"report: {run_dir / 'report.md'}")
    _emit(args, {"run_id": meta["run_id"], "run_dir": str(run_dir), "summary": report["summary"]})
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    selected = _select(args)
    if isinstance(selected, int):
        return selected
    ds, chosen = selected
    run_id = args.run_id or f"{datetime.now(UTC):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
    run_dir = Path(args.out_dir) / run_id
    if run_dir.exists():
        print(f"refused: {run_dir} exists; use `resume --run-id {run_id}`", file=sys.stderr)
        return 1
    run_dir.mkdir(parents=True)
    meta = {
        "run_id": run_id, "dataset": str(dataset_dir(args.dataset)), "version": ds.version,
        "track": ds.track, "fingerprint": ds.fingerprint, "endpoint": args.endpoint,
        "git_commit": git_commit(), "started_at": datetime.now(UTC).isoformat(),
        "judge": "azure-openai" if args.judge else None, "concurrency": args.concurrency,
        "turn_timeout": args.turn_timeout,
        "filters": {k: v for k, v in dataclasses.asdict(scenario_filter(args)).items() if v},
        "selected": [s.scenario_id for s in chosen],
    }
    (run_dir / "run.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    code = asyncio.run(_execute(args, run_dir, ds, chosen, meta, {}))
    if code and not (run_dir / "journal.jsonl").exists():
        # Refused before anything was asked: leave no half-made run behind.
        (run_dir / "run.json").unlink()
        run_dir.rmdir()
    return code


def _load_run(args: argparse.Namespace) -> tuple[Path, dict[str, object], ScenarioDataset] | int:
    run_dir = Path(args.out_dir) / args.run_id
    if not (run_dir / "run.json").is_file():
        print(f"refused: no run.json in {run_dir}", file=sys.stderr)
        return 1
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    try:
        ds = load_dataset(str(meta["dataset"]))
    except (ScenarioDatasetError, json.JSONDecodeError) as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    if ds.fingerprint != meta.get("fingerprint") and not args.force:
        print("refused: the dataset changed since this run started (fingerprint differs); "
              "pass --force to score it against the current files", file=sys.stderr)
        return 1
    return run_dir, meta, ds


def cmd_resume(args: argparse.Namespace) -> int:
    loaded = _load_run(args)
    if isinstance(loaded, int):
        return loaded
    run_dir, meta, ds = loaded
    by_id = ds.by_id()
    chosen = [by_id[s] for s in meta["selected"] if s in by_id]  # type: ignore[union-attr]
    progress = replay(Journal.read(run_dir / "journal.jsonl"))
    args.judge = bool(meta.get("judge"))
    args.concurrency = args.concurrency or int(meta.get("concurrency") or 1)  # type: ignore[arg-type]
    if args.endpoint is None:
        args.endpoint = meta.get("endpoint")
    return asyncio.run(_execute(args, run_dir, ds, chosen, meta, progress))


def cmd_report(args: argparse.Namespace) -> int:
    loaded = _load_run(args)
    if isinstance(loaded, int):
        return loaded
    run_dir, _meta, ds = loaded
    report = report_from_run(run_dir, ds)
    write_report(run_dir, report)
    print(summary_line(report))
    print(f"report: {run_dir / 'report.md'}")
    _emit(args, {"run_dir": str(run_dir), "summary": report["summary"]})
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    old_path, new_path = resolve_report(args.baseline, out_dir), resolve_report(
        args.candidate, out_dir)
    for p in (old_path, new_path):
        if not p.is_file():
            print(f"refused: no report at {p}", file=sys.stderr)
            return 1
    old = json.loads(old_path.read_text(encoding="utf-8"))
    new = json.loads(new_path.read_text(encoding="utf-8"))
    diff = diff_reports(old, new)
    if diff.problems:
        print("refused: " + "; ".join(diff.problems), file=sys.stderr)
        return 1
    if diff.mismatches and not args.force:
        print("refused: " + "; ".join(diff.mismatches) + " (pass --force)", file=sys.stderr)
        return 1
    text = render_diff_markdown(diff, str(old_path), str(new_path)).replace(
        "# Answer-quality report diff", "# Layer 7 scenario diff").replace(
        "task completion (correct AND a valid citation)", "scenario pass")
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    _emit(args, {"fixed": diff.overall.fixed, "regressed": diff.overall.regressed,
                 "unchanged": diff.overall.unchanged, "only_old": diff.overall.only_old,
                 "only_new": diff.overall.only_new,
                 "items": [dataclasses.asdict(i) for i in diff.items]})
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    target = Path(args.out) if args.out else EXPLORATORY_DIR / args.version
    target = target.resolve()
    curated_root = USER_SIM_DIR.resolve()
    if target.parent == curated_root and target.name != "exploratory":
        print(f"refused: {target} is a curated dataset location; generated scenarios go to "
              f"{EXPLORATORY_DIR}", file=sys.stderr)
        return 1
    existing = target / "manifest.json"
    if existing.is_file():
        track = json.loads(existing.read_text(encoding="utf-8")).get("track")
        if track == "curated":
            print(f"refused: {target} holds a curated dataset", file=sys.stderr)
            return 1
        if not args.force:
            print(f"refused: {target} exists; pass --force to regenerate", file=sys.stderr)
            return 1
    from eval_answers import schema_labels

    bodies = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(GT_DIR.glob("*.json"))]
    labels = schema_labels(json.loads(SCHEMA.read_text(encoding="utf-8")))
    out = generate_exploratory(fact_lookup_benchmark("v0", bodies, labels), version=args.version)
    ds = parse_dataset(out["manifest"], out["files"])  # validate before writing anything
    for path, body in {"manifest.json": out["manifest"], **out["files"]}.items():
        p = target / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(ds.scenarios)} exploratory scenario(s) to {target} (unreviewed; not "
          "gate-eligible)")
    _emit(args, {"target": str(target), "scenarios": len(ds.scenarios)})
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true", help="print a machine-readable summary")

    def selection(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--dataset", default="v1",
                        help="a version under user-simulation/ or a dataset directory")
        sp.add_argument("--category", action="append")
        sp.add_argument("--complexity", action="append")
        sp.add_argument("--persona", action="append")
        sp.add_argument("--tag", action="append")
        sp.add_argument("--scenario", action="append", help="scenario id (repeatable)")
        sp.add_argument("--limit", type=int)

    def live(sp: argparse.ArgumentParser, *, endpoint_default: str | None) -> None:
        sp.add_argument("--endpoint", default=endpoint_default)
        sp.add_argument("--email")
        sp.add_argument("--password")
        sp.add_argument("--yes", action="store_true", help="confirm a billed run")
        sp.add_argument("--max-spend", type=float, help="refuse when the estimate exceeds INR")
        sp.add_argument("--concurrency", type=int, default=None)
        sp.add_argument("--poll-interval", type=float, default=POLL_INTERVAL)
        sp.add_argument("--turn-timeout", type=float, default=TURN_TIMEOUT)
        sp.add_argument("--http-timeout", type=float, default=30.0)

    sp = sub.add_parser("validate", help="validate a dataset and its provenance")
    sp.add_argument("--dataset", default="v1")
    common(sp)
    sp.set_defaults(fn=cmd_validate)

    sp = sub.add_parser("dry-run", help="preview the selected scenarios; asks nothing")
    selection(sp)
    common(sp)
    sp.set_defaults(fn=cmd_dry_run)

    sp = sub.add_parser("run", help="run the selected scenarios (billed)")
    selection(sp)
    live(sp, endpoint_default="http://localhost:9514")
    sp.add_argument("--all", action="store_true", help="explicitly select every scenario")
    sp.add_argument("--judge", action="store_true", help="also run the LLM judge (billed)")
    sp.add_argument("--run-id")
    sp.add_argument("--out-dir", default=str(ROOT / "eval-runs" / "user-sim"))
    common(sp)
    sp.set_defaults(fn=cmd_run)

    sp = sub.add_parser("resume", help="finish an interrupted run")
    sp.add_argument("--run-id", required=True)
    sp.add_argument("--out-dir", default=str(ROOT / "eval-runs" / "user-sim"))
    sp.add_argument("--force", action="store_true")
    live(sp, endpoint_default=None)
    sp.add_argument("--limit", type=int, help=argparse.SUPPRESS)
    common(sp)
    sp.set_defaults(fn=cmd_resume)

    sp = sub.add_parser("report", help="re-score a stored run offline")
    sp.add_argument("--run-id", required=True)
    sp.add_argument("--out-dir", default=str(ROOT / "eval-runs" / "user-sim"))
    sp.add_argument("--force", action="store_true")
    common(sp)
    sp.set_defaults(fn=cmd_report)

    sp = sub.add_parser("diff", help="compare two runs scenario by scenario")
    sp.add_argument("--baseline", required=True)
    sp.add_argument("--candidate", required=True)
    sp.add_argument("--out-dir", default=str(ROOT / "eval-runs" / "user-sim"))
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--out")
    common(sp)
    sp.set_defaults(fn=cmd_diff)

    sp = sub.add_parser("generate", help="generate an exploratory dataset from ground truth")
    sp.add_argument("--version", default="gen1")
    sp.add_argument("--out")
    sp.add_argument("--force", action="store_true")
    common(sp)
    sp.set_defaults(fn=cmd_generate)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "concurrency", 0) is None and args.command == "run":
        args.concurrency = 1
    if args.command == "run" and args.all and (args.category or args.complexity or args.persona
                                               or args.tag or args.scenario):
        print("refused: --all selects every scenario; drop the filters or --all",
              file=sys.stderr)
        return 1
    if not getattr(args, "json", False):
        return int(args.fn(args))
    global _JSON_OUT
    _JSON_OUT = sys.stdout
    try:
        with contextlib.redirect_stdout(sys.stderr):
            return int(args.fn(args))
    finally:
        _JSON_OUT = None


if __name__ == "__main__":
    raise SystemExit(main())
