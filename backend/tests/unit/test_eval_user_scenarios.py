"""The Layer 7 runner drives the public Conversations API faithfully: one
Conversation per scenario, each turn only the user's message, never a
blind re-post, a resumed run re-polls instead of re-asking, and every
billed path refuses without an explicit limit."""

import asyncio
import copy
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest

from fdi.modules.evaluation.domain.scenarios.models import correlation_id, parse_scenario

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from eval_user_scenarios import (  # noqa: E402
    Journal,
    Progress,
    ScenarioRunner,
    load_dataset,
    main,
    replay,
    report_from_run,
    run_scenarios,
    write_report,
)

GOLD = {
    "scored_as": "fact_lookup", "doc_keys": ["tcs-2025-26"],
    "gold": {"answerable": True,
             "values": [{"value": 271423.0, "unit": "INR crore", "tolerance": 0.5}],
             "evidence": [{"doc_key": "tcs-2025-26", "page": 167}]},
}
RUN_ID = "20261206T000000-abcdef12"
T1 = correlation_id(RUN_ID, "US-MTN-901", 1)
PAT = copy.deepcopy(GOLD)
PAT["gold"]["values"][0]["value"] = 49454.0
SCOPE = {"companies": ["TCS"], "fiscal_years": ["FY2025-26"], "basis": "consolidated"}
Q1 = "What was TCS's consolidated total income in FY2025-26?"
Q2 = "And its profit after tax?"
ANSWERS = {
    Q1: "TCS's consolidated total income for FY2025-26 was ₹271,423 crore.",
    Q2: "Its consolidated profit after tax for FY2025-26 was ₹49,454 crore.",
}


def scenario_body(sid: str = "US-MTN-901") -> dict[str, Any]:
    return copy.deepcopy({
        "scenario_id": sid, "version": "v1", "category": "multi_turn", "complexity": "L4",
        "persona": "investor", "description": "two-turn follow-up",
        "conversation": [
            {"turn_id": 1, "user_query": Q1, "scope": SCOPE,
             "intents": [{"intent_id": "income", "description": "d", "gold": GOLD}]},
            {"turn_id": 2, "user_query": Q2, "behavior": {"context_dependent": True},
             "scope": SCOPE, "intents": [{"intent_id": "pat", "description": "d", "gold": PAT}]},
        ],
        "review": {"status": "reviewed"},
    })


class FakeApi:
    """The public API surface the runner uses, in memory. Each message is
    answered from ANSWERS; `job_status` overrides the job's final state."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any], Mapping[str, str]]] = []
        self.conversations = 0
        self.jobs: dict[str, dict[str, Any]] = {}
        self.job_status = "succeeded"
        self.run_status = "succeeded"
        self.message_failures: list[object] = []  # exceptions or status codes, consumed in order
        self.cancelled: list[str] = []
        self.admit_lost = False  # a transport failure still admits the message
        self.active_job_ids: list[str] = []
        self.busy_polls = 0  # GET /jobs/<active> answers "running" this many times

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/api/v1/conversations":
            self.conversations += 1
            return httpx.Response(201, json={"conversation_id": f"conv-{self.conversations}"})
        m = re.fullmatch(r"/api/v1/conversations/([^/]+)/messages", path)
        if request.method == "POST" and m:
            body = json.loads(request.content)
            self.posts.append((m[1], body, dict(request.headers)))
            failure = self.message_failures.pop(0) if self.message_failures else None
            if failure == "daily_cost_cap":
                return httpx.Response(429, headers={"Retry-After": "79000"},
                                      json={"detail": "Daily spend limit reached",
                                            "reason": "daily_cost_cap"})
            if isinstance(failure, int):
                return httpx.Response(failure, json={"detail": "busy",
                                                     "active_job_ids": self.active_job_ids})
            if isinstance(failure, Exception) and not self.admit_lost:
                raise failure
            n = len(self.jobs) + 1
            self.jobs[f"job-{n}"] = {"run": f"run-{n}", "conv": m[1], "text": body["message"],
                                     "answer": ANSWERS.get(body["message"], "no idea"),
                                     "corr": request.headers.get("x-request-id")}
            if isinstance(failure, Exception):
                raise failure  # admitted, but the response was lost
            return httpx.Response(202, json={"conversation_id": m[1], "message_id": f"m{n}",
                                             "run_id": f"run-{n}", "job_id": f"job-{n}"})
        m = re.fullmatch(r"/api/v1/agent-runs/([^/]+)/cancel", path)
        if request.method == "POST" and m:
            self.cancelled.append(m[1])
            return httpx.Response(202, json={})
        if path == "/jobs":
            return httpx.Response(200, json={"jobs": [
                {"job_id": k, "status": self.job_status, "kind": "ask",
                 "correlation_id": j["corr"]} for k, j in reversed(self.jobs.items())]})
        m = re.fullmatch(r"/api/v1/conversations/([^/]+)/messages", path)
        if request.method == "GET" and m:
            return httpx.Response(200, json={"messages": [
                {"role": "user", "text": j["text"], "run_id": j["run"]}
                for j in self.jobs.values() if j["conv"] == m[1]]})
        m = re.fullmatch(r"/jobs/([^/]+)", path)
        if m and m[1] in self.active_job_ids:
            self.busy_polls -= 1
            return httpx.Response(200, json={"status": "running" if self.busy_polls >= 0
                                             else "succeeded"})
        m = re.fullmatch(r"/jobs/([^/]+)(/result|/usage)?", path)
        if m and m[1] in self.jobs:
            job = self.jobs[m[1]]
            if m[2] is None:
                return httpx.Response(200, json={"status": self.job_status, "error": "worker died"})
            if m[2] == "/usage":
                return httpx.Response(200, json={"input_tokens": 1000, "output_tokens": 100,
                                                 "total_cost_inr": 2.0})
            return httpx.Response(200, json={
                "answer": job["answer"], "kind": "answer",
                "scope": {"companies": [{"company_id": "tata-consultancy-services",
                                         "name": "Tata Consultancy Services Limited"}],
                          "fiscal_years": ["FY2025-26"], "basis": "consolidated"},
                "citations": [{"doc_key": "tcs-2025-26", "page": 167}],
                "tool_trace": [{"tool": "search_facts", "arguments": {}, "result": {}}]})
        m = re.fullmatch(r"/api/v1/agent-runs/([^/]+)(/tasks)?", path)
        if m:
            job = next((j for j in self.jobs.values() if j["run"] == m[1]), None)
            if job is None:
                return httpx.Response(404, json={})
            if m[2]:
                return httpx.Response(200, json={"tasks": [{"specialist": "research"}]})
            return httpx.Response(200, json={
                "status": self.run_status, "intent": "lookup", "conversation_id": job["conv"],
                "api_job_id": next(k for k, j in self.jobs.items() if j["run"] == m[1]),
                "correlation_id": job["corr"], "usage": {"tool_calls": 1},
                "error": "graph crashed"})
        return httpx.Response(404, json={"path": path})


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _runner(api: FakeApi, journal: Journal, *, timeout: float = 900.0
            ) -> tuple[ScenarioRunner, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(api.handler),
                               base_url="http://fdi.test")
    clock = FakeClock()
    return ScenarioRunner(client, journal, RUN_ID, poll_interval=2.0,
                          turn_timeout=timeout, sleep=clock.sleep, clock=clock), client


def _run(api: FakeApi, tmp_path: Path, scenarios: list[dict[str, Any]],
         progress: dict[str, Progress] | None = None, **kw: Any) -> dict[str, Progress]:
    journal = Journal(tmp_path / "journal.jsonl")

    async def go() -> None:
        runner, client = _runner(api, journal, **kw)
        async with client:
            await run_scenarios(runner, [parse_scenario(s) for s in scenarios],
                                progress or {}, concurrency=2)

    asyncio.run(go())
    return replay(Journal.read(tmp_path / "journal.jsonl"))


def test_a_multi_turn_scenario_runs_in_one_conversation_with_only_the_users_words(
        tmp_path: Path) -> None:
    api = FakeApi()
    state = _run(api, tmp_path, [scenario_body()])
    p = state["US-MTN-901"]
    assert p.finished and set(p.observed) == {1, 2}
    assert api.conversations == 1
    assert [c for c, _, _ in api.posts] == ["conv-1", "conv-1"]
    # The second message is the user's follow-up alone: no earlier answer smuggled in.
    assert [b for _, b, _ in api.posts] == [{"message": Q1}, {"message": Q2}]
    assert [h["x-request-id"] for _, _, h in api.posts] == [
        T1, correlation_id(RUN_ID, "US-MTN-901", 2)]
    o = p.observed[2]
    assert o.executed and o.conversation_id == "conv-1" and o.usage is not None
    assert o.correlation_id == correlation_id(RUN_ID, "US-MTN-901", 2)


def test_a_lost_submission_is_never_re_posted(tmp_path: Path) -> None:
    api = FakeApi()
    api.message_failures = [httpx.ReadTimeout("lost")]
    state = _run(api, tmp_path, [scenario_body()])
    first = state["US-MTN-901"].observed[1]
    assert not first.executed and first.error_kind == "infrastructure"
    assert "not retried" in (first.error or "")
    assert sum(1 for _, b, _ in api.posts if b["message"] == Q1) == 1


def test_a_lost_response_to_an_admitted_message_is_recovered_not_re_posted(
        tmp_path: Path) -> None:
    api = FakeApi()
    api.admit_lost = True
    api.message_failures = [httpx.ReadTimeout("lost")]
    state = _run(api, tmp_path, [scenario_body()])
    first = state["US-MTN-901"].observed[1]
    assert first.executed and first.job_id == "job-1" and first.run_id == "run-1"
    assert sum(1 for _, b, _ in api.posts if b["message"] == Q1) == 1
    assert state["US-MTN-901"].submitted[1]["recovered"] is True


def test_a_429_naming_an_active_job_waits_for_it_then_posts(tmp_path: Path) -> None:
    api = FakeApi()
    api.message_failures = [429]
    api.active_job_ids = ["job-other"]
    api.busy_polls = 3
    state = _run(api, tmp_path, [scenario_body()])
    assert state["US-MTN-901"].observed[1].executed
    assert api.busy_polls < 0  # it polled the active job until it finished


def test_an_unadmitted_429_is_retried(tmp_path: Path) -> None:
    api = FakeApi()
    api.message_failures = [429]
    state = _run(api, tmp_path, [scenario_body()])
    assert state["US-MTN-901"].observed[1].executed
    assert sum(1 for _, b, _ in api.posts if b["message"] == Q1) == 2


def test_a_spent_daily_cap_is_an_error_at_once_not_a_sleep_until_reset(
        tmp_path: Path) -> None:
    """The daily-cap 429's Retry-After is the time to the UTC reset (~hours):
    honouring it stalls the run silently. The turn fails with the reason."""
    api = FakeApi()
    api.message_failures = ["daily_cost_cap"]
    state = _run(api, tmp_path, [scenario_body()])
    o = state["US-MTN-901"].observed[1]
    assert not o.executed and "Daily spend limit" in (o.error or "")
    assert sum(1 for _, b, _ in api.posts if b["message"] == Q1) == 1


def test_a_timed_out_turn_is_cancelled_and_reported_as_an_error(tmp_path: Path) -> None:
    api = FakeApi()
    api.job_status = "running"
    state = _run(api, tmp_path, [scenario_body()], timeout=10.0)
    o = state["US-MTN-901"].observed[1]
    assert not o.executed and "timed out" in (o.error or "")
    assert "run-1" in api.cancelled


def test_a_failed_agent_run_is_an_orchestration_error(tmp_path: Path) -> None:
    api = FakeApi()
    api.job_status = "failed"
    api.run_status = "failed"
    o = _run(api, tmp_path, [scenario_body()])["US-MTN-901"].observed[1]
    assert o.error_kind == "orchestration" and "graph crashed" in (o.error or "")
    api2 = FakeApi()
    api2.job_status = "failed"
    (tmp_path / "b").mkdir()
    o2 = _run(api2, tmp_path / "b", [scenario_body()])["US-MTN-901"].observed[1]
    assert o2.error_kind == "infrastructure"


def test_resume_re_polls_a_submitted_turn_instead_of_asking_again(tmp_path: Path) -> None:
    api = FakeApi()
    # A previous process submitted turn 1, then died before observing it.
    api.jobs["job-1"] = {"run": "run-1", "conv": "conv-7", "answer": ANSWERS[Q1],
                         "corr": T1}
    journal = Journal(tmp_path / "journal.jsonl")

    async def seed() -> None:
        await journal.append("conversation", scenario_id="US-MTN-901", conversation_id="conv-7")
        await journal.append("turn_submitted", scenario_id="US-MTN-901", turn_id=1,
                             job_id="job-1", run_id="run-1",
                             correlation_id=T1,
                             conversation_id="conv-7")

    asyncio.run(seed())
    progress = replay(Journal.read(tmp_path / "journal.jsonl"))
    state = _run(api, tmp_path, [scenario_body()], progress)
    assert api.conversations == 0  # the original Conversation is reused
    assert [(c, b["message"]) for c, b, _ in api.posts] == [("conv-7", Q2)]
    assert state["US-MTN-901"].observed[1].executed and state["US-MTN-901"].finished


def test_a_finished_scenario_is_skipped_on_resume(tmp_path: Path) -> None:
    api = FakeApi()
    _run(api, tmp_path, [scenario_body()])
    posted = len(api.posts)
    _run(api, tmp_path, [scenario_body()], replay(Journal.read(tmp_path / "journal.jsonl")))
    assert len(api.posts) == posted


def test_a_torn_last_journal_line_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    path.write_text('{"event": "conversation", "scenario_id": "US-X", "conversation_id": "c"}\n'
                    '{"event": "turn_obs', encoding="utf-8")
    assert replay(Journal.read(path))["US-X"].conversation_id == "c"


# --------------------------------------------------------------------------
# Offline report and CLI
# --------------------------------------------------------------------------


def _write_dataset(root: Path, scenarios: list[dict[str, Any]]) -> Path:
    d = root / "ds"
    (d / "multi_turn").mkdir(parents=True)
    (d / "manifest.json").write_text(json.dumps({
        "dataset": "t", "version": "v1", "track": "curated",
        "files": [{"path": "multi_turn/multi_turn.json", "category": "multi_turn",
                   "scenarios": len(scenarios)}]}), encoding="utf-8")
    (d / "multi_turn" / "multi_turn.json").write_text(json.dumps({
        "version": "v1", "category": "multi_turn", "scenarios": scenarios}), encoding="utf-8")
    return d


def _stored_run(tmp_path: Path) -> tuple[Path, Path]:
    ds_dir = _write_dataset(tmp_path, [scenario_body()])
    ds = load_dataset(str(ds_dir))
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    _run(FakeApi(), run_dir, [scenario_body()])
    (run_dir / "run.json").write_text(json.dumps({
        "run_id": "r1", "dataset": str(ds_dir), "fingerprint": ds.fingerprint,
        "selected": ["US-MTN-901"], "judge": None}), encoding="utf-8")
    return ds_dir, run_dir


def test_a_stored_run_is_re_scored_offline(tmp_path: Path) -> None:
    ds_dir, run_dir = _stored_run(tmp_path)
    report = report_from_run(run_dir, load_dataset(str(ds_dir)))
    assert report["summary"]["statuses"]["pass"] == 1, report["failures"]
    assert report["stamp"]["scenarios_unfinished"] == []
    assert report["items"] == [{"item_id": "US-MTN-901", "kind": "multi_turn", "status": "pass",
                                "completed": True, "complexity": "L4", "persona": "investor",
                                "multi_turn": True}]
    write_report(run_dir, report)
    assert "US-MTN-901" in (run_dir / "report.md").read_text(encoding="utf-8")


def test_report_refuses_a_dataset_changed_since_the_run(tmp_path: Path) -> None:
    ds_dir, run_dir = _stored_run(tmp_path)
    edited = scenario_body()
    edited["description"] = "edited after the run"
    (ds_dir / "multi_turn" / "multi_turn.json").write_text(json.dumps({
        "version": "v1", "category": "multi_turn", "scenarios": [edited]}), encoding="utf-8")
    out = str(tmp_path / "runs")
    assert main(["report", "--run-id", "r1", "--out-dir", out]) == 1
    assert main(["report", "--run-id", "r1", "--out-dir", out, "--force"]) == 0
    stamp = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))["stamp"]
    assert stamp["dataset_changed_since_run"] is True


def test_diff_compares_two_runs_scenario_by_scenario(tmp_path: Path,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    _ds_dir, run_dir = _stored_run(tmp_path)
    out = str(tmp_path / "runs")
    assert main(["report", "--run-id", "r1", "--out-dir", out]) == 0
    worse = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    worse["items"][0].update(status="fail", completed=False)
    (tmp_path / "worse.json").write_text(json.dumps(worse), encoding="utf-8")
    capsys.readouterr()
    assert main(["diff", "--baseline", "r1", "--candidate", str(tmp_path / "worse.json"),
                 "--out-dir", out, "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["regressed"] == 1 and body["fixed"] == 0


def test_a_billed_run_without_a_limit_refuses_before_any_request(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*_: object, **__: object) -> None:
        raise AssertionError("signed in before the spend confirmation")

    monkeypatch.setattr("eval_user_scenarios.sign_in", no_network)
    out = tmp_path / "runs"
    assert main(["run", "--category", "factual", "--email", "a", "--password", "b",
                 "--out-dir", str(out), "--run-id", "x"]) == 1
    assert not (out / "x").exists()  # no half-made run left behind


def test_run_refuses_all_with_filters_and_unknown_filters() -> None:
    assert main(["run", "--all", "--category", "factual"]) == 1
    assert main(["dry-run", "--persona", "intern"]) == 1


def test_generate_never_writes_into_the_curated_dataset(tmp_path: Path) -> None:
    from eval_user_scenarios import USER_SIM_DIR

    assert main(["generate", "--out", str(USER_SIM_DIR / "v1")]) == 1
    target = tmp_path / "gen"
    assert main(["generate", "--out", str(target)]) == 0
    ds = load_dataset(str(target))
    assert ds.track == "exploratory" and not ds.gate_eligible
    assert main(["generate", "--out", str(target)]) == 1  # exists: needs --force


def test_validate_reports_problems_with_exit_2(tmp_path: Path,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    bad = scenario_body()
    bad["conversation"][1]["intents"][0]["gold"]["gold"]["values"][0]["value"] = 12345.0
    ds_dir = _write_dataset(tmp_path, [bad])
    capsys.readouterr()
    assert main(["validate", "--dataset", str(ds_dir), "--json"]) == 2
    body = json.loads(capsys.readouterr().out)
    assert any("untraceable" in e for e in body["errors"])


# --------------------------------------------------------------------------
# The committed curated dataset
# --------------------------------------------------------------------------


def test_the_curated_v1_dataset_validates_against_ground_truth(
        capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert main(["validate", "--dataset", "v1", "--json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["valid"] and body["errors"] == []
    assert body["track"] == "curated" and body["scenarios"] >= 30


def test_the_curated_v1_dataset_covers_the_taxonomy() -> None:
    from fdi.modules.evaluation.domain.scenarios.models import CATEGORIES, COMPLEXITIES, PERSONAS

    ds = load_dataset("v1")
    assert {s.category for s in ds.scenarios} == set(CATEGORIES)
    assert {s.complexity for s in ds.scenarios} == set(COMPLEXITIES)
    assert {s.persona for s in ds.scenarios} == set(PERSONAS)
    assert all(s.review.status == "reviewed" for s in ds.scenarios)
    # Re-parsing the same bodies is stable (the fingerprint a run records).
    assert load_dataset("v1").fingerprint == ds.fingerprint


def test_eval_credentials_leave_the_environment_before_the_judge_loads_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """`Settings` (which --judge builds) rejects every FDI_ variable it does
    not know, so FDI_EVAL_* must be gone before the judge is built -- else a
    judged run is refused outright."""
    import argparse

    import eval_user_scenarios as l7

    monkeypatch.setenv("FDI_EVAL_EMAIL", "eval@x")
    monkeypatch.setenv("FDI_EVAL_PASSWORD", "pw")
    seen: dict[str, object] = {}

    def fake_judge(args: argparse.Namespace, run_id: str) -> str:
        seen["env"] = "FDI_EVAL_EMAIL" in l7.os.environ
        seen["creds"] = (args.email, args.password)
        return "stop here"

    monkeypatch.setattr(l7, "_judge_for", fake_judge)
    args = argparse.Namespace(yes=True, limit=None, judge=True, email=None, password=None)

    code = asyncio.run(l7._execute(args, tmp_path, None, [], {"run_id": "r"}, {}))  # type: ignore[arg-type]

    assert code == 1
    assert seen == {"env": False, "creds": ("eval@x", "pw")}
