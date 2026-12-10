"""Langfuse's public REST API (LLM observability O3/O5): checking the stack
is reachable, keeping the model price in step with the usage ledger's,
creating the run-quality score configs, the retention purge (self-hosted
retention is an Enterprise feature, so FDI purges for itself) -- and, O5,
pushing a finished run's quality scores to its trace.

Small and synchronous on purpose. The operator commands use a 10 s timeout;
the score push runs once per finished run, off the event loop, with a 3 s
timeout and no retries, and never raises (`score_sink`).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

import httpx
import structlog

from fdi.modules.agents.domain.runtime import StopReason
from fdi.modules.llmops.domain.run_quality import Score
from fdi.observability.langfuse import LangfuseConfig

log = structlog.get_logger(__name__)

TIMEOUT_S: Final = 10.0
SCORE_TIMEOUT_S: Final = 3.0
PURGE_PAGE: Final = 100

# The model definition Langfuse prices generations with. It matches both
# names a generation can carry: the deployment's model (`gpt-4.1`) and the
# build Azure served (`gpt-4.1-2025-04-14`).
MODEL_NAME: Final = "fdi-azure-gpt"


@dataclass(frozen=True)
class ScoreConfig:
    name: str
    data_type: str  # NUMERIC | BOOLEAN | CATEGORICAL
    min_value: float | None = None
    max_value: float | None = None
    categories: tuple[str, ...] = ()
    description: str = ""

    def body(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "dataType": self.data_type,
                               "description": self.description}
        if self.min_value is not None:
            out["minValue"] = self.min_value
        if self.max_value is not None:
            out["maxValue"] = self.max_value
        if self.categories:
            out["categories"] = [{"label": c, "value": i} for i, c in enumerate(self.categories)]
        return out


# The run-quality scores of spec §5.8 (written by O5), so the Langfuse UI can
# chart and filter them.
SCORE_CONFIGS: Final[tuple[ScoreConfig, ...]] = (
    ScoreConfig("verified_ratio", "NUMERIC", 0, 1, description="verified claims / all claims"),
    ScoreConfig("claims_total", "NUMERIC", 0, description="claims the run made"),
    ScoreConfig("policy_replaced", "BOOLEAN",
                description="the answer policy replaced the model's prose"),
    ScoreConfig("zero_tool_tasks", "NUMERIC", 0,
                description="specialist tasks that finished with no tool call"),
    ScoreConfig("json_dropped", "NUMERIC", 0,
                description="specialist replies that were prose where JSON was expected"),
    ScoreConfig("budget_truncated", "BOOLEAN",
                description="a task hit its tool or iteration cap"),
    ScoreConfig("stop_reason", "CATEGORICAL",
                categories=("none", *(r.value for r in StopReason)),
                description="why the run stopped early, if it did"),
    ScoreConfig("outcome_kind", "CATEGORICAL", categories=("answer", "clarification", "refusal"),
                description="what the run gave the Invitee"),
    ScoreConfig("tool_failures", "NUMERIC", 0, description="tool calls that did not complete"),
)


def model_definition_name(model: str) -> str:
    """Our Langfuse model definition's name for `model`."""
    return f"{MODEL_NAME}/{model}"


def _per_token(usd_per_mtok: float) -> float:
    """USD per token, as the decimal the price prints as (0.1/1e6 is 1e-07,
    not 1.0000000000000001e-07), so an unchanged price compares equal."""
    return float(Decimal(str(usd_per_mtok)) / 1_000_000)


def _is_ours(name: str) -> bool:
    return name == MODEL_NAME or name.startswith(f"{MODEL_NAME}/")


def model_match_pattern(model: str) -> str:
    """`(?i)^(gpt-4\\.1)(-YYYY-MM-DD)?$` for `gpt-4.1`: the model name with or
    without the build date Azure appends."""
    return rf"(?i)^({re.escape(model)})(-\d{{4}}-\d{{2}}-\d{{2}})?$"


class LangfuseApi:
    def __init__(self, config: LangfuseConfig, *, client: httpx.Client | None = None,
                 timeout: float = TIMEOUT_S) -> None:
        self._config = config
        self._http = client or httpx.Client(
            base_url=config.host.rstrip("/"), auth=(config.public_key, config.secret_key),
            timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def _json(self, method: str, path: str, **kw: Any) -> Any:
        resp = self._http.request(method, path, **kw)
        resp.raise_for_status()
        return resp.json() if resp.content else None

    def _pages(self, path: str, params: Mapping[str, object] | None = None
               ) -> Iterator[dict[str, Any]]:
        page = 1
        while True:
            body = self._json("GET", path, params={**(params or {}), "page": page,
                                                   "limit": PURGE_PAGE})
            rows = list((body or {}).get("data") or [])
            yield from rows
            total = int(((body or {}).get("meta") or {}).get("totalPages") or 0)
            if not rows or page >= total:
                return
            page += 1

    # -- checks -----------------------------------------------------------

    def health(self) -> str:
        """The server's version; raises when Langfuse is unreachable."""
        body = self._json("GET", "/api/public/health")
        return str((body or {}).get("version") or "unknown")

    def check_keys(self) -> None:
        """Raises (401) when the project keys are wrong."""
        self._json("GET", "/api/public/score-configs", params={"page": 1, "limit": 1})

    # -- model price --------------------------------------------------------

    def ensure_models(self, prices: Mapping[str, tuple[float, float]]) -> dict[str, str]:
        """Make Langfuse price each model in `prices` ({model: (input,
        output) USD per 1M tokens}) as the usage ledger does: one project
        model definition per model, named `fdi-azure-gpt/<model>` (registry
        R3: one per distinct live model config's model). A definition cannot
        be edited, so a changed price replaces it; our definitions for a
        model no longer listed (and the single pre-R3 `fdi-azure-gpt` one)
        are deleted. Returns {model: "created" | "replaced" | "unchanged"}."""
        want = {
            model_definition_name(model): (
                model, model_match_pattern(model),
                {"input": _per_token(i), "output": _per_token(o)})
            for model, (i, o) in prices.items()
        }
        state = dict.fromkeys(prices, "created")
        kept: set[str] = set()
        for row in self._pages("/api/public/models"):
            name = str(row.get("modelName"))
            if row.get("isLangfuseManaged") or not _is_ours(name):
                continue
            wanted = want.get(name)
            if (wanted is not None and name not in kept
                    and row.get("matchPattern") == wanted[1] and _prices(row) == wanted[2]):
                kept.add(name)
                state[wanted[0]] = "unchanged"
                continue
            self._json("DELETE", f"/api/public/models/{row['id']}")
            if wanted is not None and name not in kept:
                state[wanted[0]] = "replaced"
        for name, (_, pattern, price) in want.items():
            if name in kept:
                continue
            self._json("POST", "/api/public/models", json={
                "modelName": name, "matchPattern": pattern, "unit": "TOKENS",
                "inputPrice": price["input"], "outputPrice": price["output"]})
        return state

    # -- score configs ------------------------------------------------------

    def ensure_score_configs(self, configs: Sequence[ScoreConfig] = SCORE_CONFIGS
                             ) -> list[str]:
        """Create the score configs that do not exist yet (by name). Returns
        the names created."""
        have = {str(row.get("name")) for row in self._pages("/api/public/score-configs")}
        made = []
        for c in configs:
            if c.name not in have:
                self._json("POST", "/api/public/score-configs", json=c.body())
                made.append(c.name)
        return made

    # -- run-quality scores (O5) ---------------------------------------------

    def push_scores(self, trace_id: str, scores: Sequence[Score]) -> int:
        """Attach a run's quality scores to its trace. Each score's id is
        derived from the trace and the name, so a re-pushed score replaces
        the earlier one instead of adding a second. A score without a value
        (not applicable) is skipped. Returns how many were sent."""
        sent = 0
        for s in scores:
            body = score_body(trace_id, s)
            if body is None:
                continue
            self._json("POST", "/api/public/scores", json=body)
            sent += 1
        return sent

    # -- retention ----------------------------------------------------------

    def old_trace_ids(self, before: datetime) -> list[str]:
        """The traces with an observation that started before `before`.
        Langfuse v4 (events_only) has no trace listing: the v2 observations
        API is read with cursor paging and its trace ids collected."""
        seen: dict[str, None] = {}
        params: dict[str, object] = {"toStartTime": before.isoformat(), "fields": "core",
                                     "limit": PURGE_PAGE}
        while True:
            body = self._json("GET", "/api/public/v2/observations", params=params) or {}
            for row in body.get("data") or []:
                if row.get("traceId"):
                    seen.setdefault(str(row["traceId"]))
            cursor = (body.get("meta") or {}).get("cursor")
            if not cursor or not body.get("data"):
                return list(seen)
            params["cursor"] = cursor

    def purge_traces(self, before: datetime, *, dry_run: bool = False) -> int:
        """Delete every trace that started before `before` (Langfuse deletes
        asynchronously). Returns how many were (or, dry, would be) deleted."""
        ids = self.old_trace_ids(before)
        if not dry_run:
            for i in range(0, len(ids), PURGE_PAGE):
                self._json("DELETE", "/api/public/traces",
                           json={"traceIds": ids[i:i + PURGE_PAGE]})
        return len(ids)


def _prices(row: Mapping[str, Any]) -> dict[str, float]:
    """A model definition's input and output price per token, whether the
    server reports flat prices or a default pricing tier."""
    flat = {k: row.get(f"{k}Price") for k in ("input", "output")}
    if all(isinstance(v, int | float) for v in flat.values()):
        return {k: float(v) for k, v in flat.items()}  # type: ignore[arg-type]
    for tier in row.get("pricingTiers") or []:
        if tier.get("isDefault"):
            p = tier.get("prices") or {}
            return {k: float(p.get(k) or 0) for k in ("input", "output")}
    return {}


def score_body(trace_id: str, score: Score) -> dict[str, Any] | None:
    """One score as Langfuse's `POST /api/public/scores` takes it: a number
    for NUMERIC and BOOLEAN (1/0), a string for CATEGORICAL. None when the
    score has no value."""
    if score.value is None:
        return None
    value: float | str = (str(score.value) if score.data_type == "CATEGORICAL"
                          else float(score.value))
    return {"id": f"{trace_id}-{score.name}", "traceId": trace_id, "name": score.name,
            "value": value, "dataType": score.data_type}


ScoreSink = Callable[[str, Sequence[Score]], None]


def score_sink(config: LangfuseConfig | None) -> ScoreSink | None:
    """The run runtime's score push, or None when Langfuse is not
    configured. It never raises: Langfuse down or slow costs the run nothing
    beyond its 3 s timeout, and the failure is logged."""
    if config is None:
        return None

    def push(trace_id: str, scores: Sequence[Score]) -> None:
        api = LangfuseApi(config, timeout=SCORE_TIMEOUT_S)
        try:
            api.push_scores(trace_id, scores)
        except Exception as exc:  # noqa: BLE001 -- observability never fails a run
            log.warning("langfuse.scores_failed", trace_id=trace_id, error=repr(exc))
        finally:
            api.close()

    return push
