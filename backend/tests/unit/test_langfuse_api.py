"""The Langfuse operator client (O3, fdi.platform.obs.langfuse_api): the
model price is kept in step with the ledger's, score configs are created
once, and the retention purge finds old traces through the v2 observations
API (Langfuse v4 has no trace listing) -- against a fake server, no network.
The request shapes were checked against a live Langfuse 4.91.0."""

import json
from datetime import UTC, datetime

import httpx

from fdi.platform.obs.langfuse import LangfuseConfig
from fdi.platform.obs.langfuse_api import (
    MODEL_NAME,
    SCORE_CONFIGS,
    LangfuseApi,
    model_match_pattern,
)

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
    assert api.ensure_model("gpt-4.1", input_usd_per_mtok=2.5,
                            output_usd_per_mtok=10.0) == "created"
    (model,) = fake.models
    assert model["modelName"] == MODEL_NAME and model["unit"] == "TOKENS"
    assert (model["inputPrice"], model["outputPrice"]) == (2.5e-6, 1e-5)
    assert api.ensure_model("gpt-4.1", input_usd_per_mtok=2.5,
                            output_usd_per_mtok=10.0) == "unchanged"
    assert api.ensure_model("gpt-4.1", input_usd_per_mtok=3.0,
                            output_usd_per_mtok=10.0) == "replaced"
    (model,) = fake.models
    assert model["inputPrice"] == 3e-6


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
