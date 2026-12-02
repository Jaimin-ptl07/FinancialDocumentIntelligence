"""Langfuse's public REST API, for the operator commands (LLM observability
O3): checking the stack is reachable, keeping the model price in step with
the usage ledger's, creating the run-quality score configs O5 writes, and
the retention purge (self-hosted retention is an Enterprise feature, so FDI
purges for itself).

Small and synchronous on purpose: it runs from `fdi-agent`, never on a
request or a run. httpx, Basic auth with the project's keys, 10 s timeout.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import httpx

from fdi.core.agent_runtime import StopReason
from fdi.platform.obs.langfuse import LangfuseConfig

TIMEOUT_S: Final = 10.0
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


def model_match_pattern(model: str) -> str:
    """`(?i)^(gpt-4\\.1)(-YYYY-MM-DD)?$` for `gpt-4.1`: the model name with or
    without the build date Azure appends."""
    return rf"(?i)^({re.escape(model)})(-\d{{4}}-\d{{2}}-\d{{2}})?$"


class LangfuseApi:
    def __init__(self, config: LangfuseConfig, *, client: httpx.Client | None = None) -> None:
        self._config = config
        self._http = client or httpx.Client(
            base_url=config.host.rstrip("/"), auth=(config.public_key, config.secret_key),
            timeout=TIMEOUT_S)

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

    def ensure_model(self, model: str, *, input_usd_per_mtok: float,
                     output_usd_per_mtok: float) -> str:
        """Make Langfuse price `model` as the usage ledger does. A project
        model definition cannot be edited, so a changed price replaces it.
        Returns "created", "replaced" or "unchanged"."""
        pattern = model_match_pattern(model)
        prices = {"input": input_usd_per_mtok / 1_000_000,
                  "output": output_usd_per_mtok / 1_000_000}
        replaced = False
        for row in self._pages("/api/public/models"):
            if row.get("modelName") != MODEL_NAME or row.get("isLangfuseManaged"):
                continue
            current = _prices(row)
            if row.get("matchPattern") == pattern and current == prices:
                return "unchanged"
            self._json("DELETE", f"/api/public/models/{row['id']}")
            replaced = True
        self._json("POST", "/api/public/models", json={
            "modelName": MODEL_NAME, "matchPattern": pattern, "unit": "TOKENS",
            "inputPrice": prices["input"], "outputPrice": prices["output"]})
        return "replaced" if replaced else "created"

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
