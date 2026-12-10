"""The Langfuse operator client (O3, fdi.modules.agents.infrastructure.langfuse_api): the
model price is kept in step with the ledger's, score configs are created
once, and the retention purge finds old traces through the v2 observations
API (Langfuse v4 has no trace listing) -- against a fake server, no network.
The request shapes were checked against a live Langfuse 4.91.0."""

import json
from datetime import UTC, datetime

import httpx

from fdi.modules.agents.infrastructure.langfuse_api import (
    MODEL_NAME,
    SCORE_CONFIGS,
    LangfuseApi,
    model_match_pattern,
)
from fdi.observability.langfuse import LangfuseConfig

CONFIG = LangfuseConfig(host="http://lf:3000", public_key="pk", secret_key="sk")


class FakeLangfuse:
    def __init__(self) -> None:
        self.models: list[dict[str, object]] = []
        self.score_configs: list[dict[str, object]] = []
        self.observations: list[dict[str, object]] = []
        self.deleted: list[str] = []
        self.calls: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        path, q = request.url.path, request.url.params
        body = json.loads(request.content) if request.content else None
        if request.method == "GET" and path == "/api/public/models":
            return httpx.Response(200, json={"data": self.models, "meta": {"totalPages": 1}})
        if request.method == "POST" and path == "/api/public/models":
            self.models.append({"id": f"m{len(self.models)}", **body})
            return httpx.Response(200, json=self.models[-1])
        if request.method == "DELETE" and path.startswith("/api/public/models/"):
            self.models = [m for m in self.models if m["id"] != path.rsplit("/", 1)[1]]
            return httpx.Response(200, json={})
        if request.method == "GET" and path == "/api/public/score-configs":
            return httpx.Response(200, json={"data": self.score_configs,
                                             "meta": {"totalPages": 1}})
        if request.method == "POST" and path == "/api/public/score-configs":
            self.score_configs.append(body)
            return httpx.Response(200, json=body)
        if request.method == "GET" and path == "/api/public/v2/observations":
            cutoff = q["toStartTime"]
            rows = [o for o in self.observations if str(o["startTime"]) < cutoff]
            start = int(q.get("cursor") or 0)
            page = rows[start:start + int(q["limit"])]
            nxt = start + len(page)
            return httpx.Response(200, json={
                "data": page, "meta": {"cursor": str(nxt)} if nxt < len(rows) else {}})
        if request.method == "DELETE" and path == "/api/public/traces":
            self.deleted += body["traceIds"]
            return httpx.Response(200, json={"message": "Traces deleted successfully"})
        return httpx.Response(404, json={"message": f"no route {path}"})


def _api(fake: FakeLangfuse) -> LangfuseApi:
    client = httpx.Client(base_url=CONFIG.host, transport=httpx.MockTransport(fake.handle))
    return LangfuseApi(CONFIG, client=client)


def test_the_model_price_matches_the_ledger_and_is_kept_in_step() -> None:
    fake = FakeLangfuse()
    api = _api(fake)
    assert api.ensure_models({"gpt-4.1": (2.5, 10.0)}) == {"gpt-4.1": "created"}
    (model,) = fake.models
    assert model["modelName"] == f"{MODEL_NAME}/gpt-4.1" and model["unit"] == "TOKENS"
    assert model["matchPattern"] == model_match_pattern("gpt-4.1")
    assert (model["inputPrice"], model["outputPrice"]) == (2.5e-6, 1e-5)
    assert api.ensure_models({"gpt-4.1": (2.5, 10.0)}) == {"gpt-4.1": "unchanged"}
    assert api.ensure_models({"gpt-4.1": (3.0, 10.0)}) == {"gpt-4.1": "replaced"}
    (model,) = fake.models
    assert model["inputPrice"] == 3e-6


def test_one_model_definition_per_live_model_and_stale_ones_go() -> None:
    """Registry R3: each distinct live model is priced at its own config's
    prices; the pre-R3 single definition and a model no longer live are
    deleted, Langfuse's own definitions are never touched."""
    fake = FakeLangfuse()
    fake.models = [
        {"id": "old", "modelName": MODEL_NAME, "matchPattern": model_match_pattern("gpt-4o"),
         "inputPrice": 2.5e-6, "outputPrice": 1e-5},
        {"id": "lf", "modelName": "gpt-4o", "isLangfuseManaged": True,
         "matchPattern": "(?i)^gpt-4o$", "inputPrice": 1e-6, "outputPrice": 1e-6},
    ]
    api = _api(fake)
    state = api.ensure_models({"gpt-4.1": (2.0, 8.0), "gpt-4.1-nano": (0.1, 0.4)})
    assert state == {"gpt-4.1": "created", "gpt-4.1-nano": "created"}
    ours = {m["modelName"]: (m["inputPrice"], m["outputPrice"]) for m in fake.models
            if not m.get("isLangfuseManaged")}
    assert ours == {f"{MODEL_NAME}/gpt-4.1": (2e-6, 8e-6),
                    f"{MODEL_NAME}/gpt-4.1-nano": (1e-7, 4e-7)}
    assert any(m["id"] == "lf" for m in fake.models)
    assert api.ensure_models({"gpt-4.1": (2.0, 8.0)}) == {"gpt-4.1": "unchanged"}
    assert [m["modelName"] for m in fake.models if not m.get("isLangfuseManaged")] == [
        f"{MODEL_NAME}/gpt-4.1"]


def test_the_match_pattern_takes_the_name_with_or_without_the_build_date() -> None:
    import re

    pattern = re.compile(model_match_pattern("gpt-4.1").removeprefix("(?i)"), re.IGNORECASE)
    assert pattern.match("gpt-4.1") and pattern.match("GPT-4.1-2025-04-14")
    assert not pattern.match("gpt-4.1-mini") and not pattern.match("gpt-401")


def test_score_configs_are_created_once() -> None:
    fake = FakeLangfuse()
    api = _api(fake)
    made = api.ensure_score_configs()
    assert made == [c.name for c in SCORE_CONFIGS]
    by_name = {c["name"]: c for c in fake.score_configs}
    assert by_name["verified_ratio"] == {"name": "verified_ratio", "dataType": "NUMERIC",
                                         "minValue": 0, "maxValue": 1,
                                         "description": "verified claims / all claims"}
    outcome = by_name["outcome_kind"]["categories"]
    assert outcome == [{"label": "answer", "value": 0}, {"label": "clarification", "value": 1},
                       {"label": "refusal", "value": 2}]
    assert "none" in [c["label"] for c in by_name["stop_reason"]["categories"]]  # type: ignore[union-attr]
    assert api.ensure_score_configs() == []


def test_purge_finds_old_traces_through_paged_observations() -> None:
    fake = FakeLangfuse()
    old = [{"traceId": f"t{i // 3}", "startTime": f"2026-01-01T00:00:{i:02d}Z"}
           for i in range(250)]  # 84 traces, 3 observations each, over 3 pages
    new = [{"traceId": "fresh", "startTime": "2026-12-01T00:00:00Z"}]
    fake.observations = old + new
    api = _api(fake)
    cutoff = datetime(2026, 6, 1, tzinfo=UTC)
    assert api.purge_traces(cutoff, dry_run=True) == 84
    assert fake.deleted == []
    assert api.purge_traces(cutoff) == 84
    assert sorted(fake.deleted) == sorted({f"t{i // 3}" for i in range(250)})
    assert "fresh" not in fake.deleted
    deletes = [c for c in fake.calls if c == "DELETE /api/public/traces"]
    assert len(deletes) == 1  # 84 ids fit one request of up to 100


def test_scores_are_pushed_to_the_trace_idempotently() -> None:
    from fdi.modules.llmops.domain.run_quality import Score

    pushed: list[dict[str, object]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/api/public/scores"
        pushed.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "x"})

    api = LangfuseApi(CONFIG, client=httpx.Client(base_url=CONFIG.host,
                                                  transport=httpx.MockTransport(handle)))
    sent = api.push_scores("t" * 32, [
        Score("verified_ratio", 0.5, "NUMERIC"), Score("verified_ratio", None, "NUMERIC"),
        Score("policy_replaced", 1.0, "BOOLEAN"), Score("stop_reason", "none", "CATEGORICAL")])
    assert sent == 3
    assert pushed == [
        {"id": f"{'t' * 32}-verified_ratio", "traceId": "t" * 32, "name": "verified_ratio",
         "value": 0.5, "dataType": "NUMERIC"},
        {"id": f"{'t' * 32}-policy_replaced", "traceId": "t" * 32, "name": "policy_replaced",
         "value": 1.0, "dataType": "BOOLEAN"},
        {"id": f"{'t' * 32}-stop_reason", "traceId": "t" * 32, "name": "stop_reason",
         "value": "none", "dataType": "CATEGORICAL"}]


def test_the_score_sink_never_raises_and_is_off_without_langfuse() -> None:
    import socket

    from fdi.modules.agents.infrastructure.langfuse_api import score_sink
    from fdi.modules.llmops.domain.run_quality import Score

    assert score_sink(None) is None
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    sink = score_sink(LangfuseConfig(host=f"http://127.0.0.1:{port}", public_key="p",
                                     secret_key="s"))
    assert sink is not None
    sink("a" * 32, [Score("claims_total", 1.0, "NUMERIC")])  # refused: logged, not raised
