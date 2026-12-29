"""Run the standard Extraction schema on the ground-truth Reports (#61).

    # Free: sign in, prepare the consolidated draft, say what each run would read.
    FDI_EVAL_EMAIL=... FDI_EVAL_PASSWORD=... python ../scripts/measure_extraction.py plan
    # Billed: one Extraction run; saves its record, results and usage.
    ... python ../scripts/measure_extraction.py run remc --yes --out-dir DIR

Score each saved `*.record.json` with `score_pipeline.py --extraction`.

A TARGET is one Report read on one basis, and only the groups ground truth is
keyed for (one model call each). Every group of the standard schema prefers
`standalone`, and one run reads a Report on ONE basis, so a Report that prints
both can never be scored against consolidated truth with the schema as
published. Those targets run an unpublished copy whose groups prefer
`consolidated` and nothing else differs. It runs as a DRAFT: its values are
never authoritative, so nothing an Invitee sees changes (ADR-0023).

A read stored earlier is reused for free and may come from older engine code:
`RETRIEVAL_CONFIG_VERSION` did not move when S4 changed pooling. `plan` counts
such Fields; `run` refuses to reuse any unless `--allow-cached`, and `--force`
reads them again. Forcing retires the stored read AND its review, so it is
refused where a value has been reviewed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from eval_answers import sign_in

API = "/api/v1"
DRAFT_NAME = "eval #61: standard schema, consolidated"
TCS = "75302a83-e46f-4ba3-8ffb-0ebf61cfb8da"  # tcs-2025-26
RIL = "15a9bf23-d4db-47a5-97dd-c1abbe14fbf0"  # ril-2025-26
REMC = "a411b2fd-05e1-4a12-b2da-134009dd4a9d"  # rites-2024-25: REMC Limited, misnamed


@dataclass(frozen=True)
class Target:
    doc_id: str
    groups: tuple[str, ...]
    consolidated: bool = False


TARGETS = {
    "remc": Target(REMC, ("PL",)),
    "tcs-standalone": Target(TCS, ("PL",)),
    "ril-consolidated": Target(RIL, ("PL",), consolidated=True),
    "tcs-consolidated": Target(TCS, ("PL", "AS", "LI", "EQ"), consolidated=True),
}


class Refused(RuntimeError):
    """The run would not measure what it claims to."""


def consolidated_draft(version: Mapping[str, Any], revision: int) -> dict[str, object]:
    """The draft body: `version` with every group preferring consolidated."""
    return {
        "revision": revision, "fields": version["fields"],
        "groups": [{**g, "basis_preference": "consolidated"} for g in version["groups"]],
        "review_threshold": version["review_threshold"],
    }


def request_body(target: Target, schema_id: str, version: Mapping[str, Any],
                 forced: Sequence[str] = ()) -> dict[str, object]:
    """The `POST /extractions` (and `/plan`) body: every Field, derived ones
    included, of the target's groups."""
    body: dict[str, object] = {
        "schema_id": schema_id, "report_ids": [target.doc_id],
        "field_ids": [f["field_id"] for f in version["fields"] if f["group"] in target.groups],
    }
    if target.consolidated:
        body["use_draft"] = True
    else:
        body["version"] = version["version"]
        if forced:
            body["force_field_ids"] = list(forced)
    return body


def check_cached(plan: Mapping[str, Any], *, allow: bool) -> None:
    reused = sum(1 for c in plan["cells"] if c["action"] == "reuse")
    if reused and not allow:
        raise Refused(f"{reused} Field(s) would be answered by stored reads, possibly from "
                      "older code; use --force to read again or --allow-cached")


async def _json(client: httpx.AsyncClient, method: str, path: str, **kw: Any) -> Any:
    r = await client.request(method, path, **kw)
    if r.is_error:
        raise Refused(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
    return r.json()


async def schema_for(client: httpx.AsyncClient, target: Target) -> tuple[str, Any]:
    """(schema id to run, the standard version it holds). Creates or refreshes
    the caller's consolidated draft when the target needs it."""
    root = f"{API}/extraction-schemas"
    listed = (await _json(client, "GET", root))["schemas"]
    standard = next(s for s in listed if s["is_standard"])
    version = await _json(client, "GET", f"{root}/{standard['id']}/versions/latest")
    if not target.consolidated:
        return standard["id"], version
    mine = next((s for s in listed if s["owned_by_me"] and s["name"] == DRAFT_NAME), None)
    if mine is None:
        mine = await _json(client, "POST", f"{root}/{standard['id']}/fork",
                           json={"version": version["version"], "name": DRAFT_NAME})
    draft = await _json(client, "GET", f"{root}/{mine['id']}/draft")
    body = consolidated_draft(version, draft["revision"])
    if draft["groups"] != body["groups"]:
        await _json(client, "PUT", f"{root}/{mine['id']}/draft", json=body)
    return mine["id"], version


async def plan_target(client: httpx.AsyncClient, target: Target, *, force: bool = False
                      ) -> tuple[dict[str, object], Any]:
    """(the request body, what `/extractions/plan` says it would read)."""
    schema_id, version = await schema_for(client, target)
    forced: list[str] = []
    if force:
        if target.consolidated:
            raise Refused("a draft run cannot force re-reads")
        table = await _json(client, "GET", f"{API}/reports/{target.doc_id}/extracted-values",
                            params={"schema_id": schema_id, "version": version["version"]})
        reviewed = [v["field_id"] for v in table["rows"][0]["values"] if v["review"]]
        if reviewed:
            raise Refused(f"{len(reviewed)} value(s) are reviewed; forcing would retire them")
        forced = [f["field_id"] for f in version["fields"]
                  if f["group"] in target.groups and f["origin"] != "derived"]
    body = request_body(target, schema_id, version, forced)
    return body, await _json(client, "POST", f"{API}/extractions/plan", json=body)


async def run_target(client: httpx.AsyncClient, name: str, out: Path, *, force: bool,
                     allow_cached: bool, wait_seconds: float, poll_seconds: float = 10.0
                     ) -> dict[str, Any]:
    """Queue one run, wait at most `wait_seconds` for it, save what it made.
    The run id is saved before waiting: a wait that ends early loses nothing."""
    target = TARGETS[name]
    body, plan = await plan_target(client, target, force=force)
    check_cached(plan, allow=allow_cached)
    accepted = await _json(client, "POST", f"{API}/extractions", json=body)
    run_id = accepted["run_id"]

    def save(kind: str, value: object) -> None:
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{name}.{kind}.json").write_text(
            json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    save("accepted", accepted)
    save("plan", plan)
    deadline = time.monotonic() + wait_seconds
    while True:
        run = await _json(client, "GET", f"{API}/extractions/{run_id}")
        if run["status"] not in ("queued", "running"):
            break
        if time.monotonic() >= deadline:
            raise Refused(f"run {run_id} is still {run['status']} after {wait_seconds:.0f}s")
        await asyncio.sleep(poll_seconds)
    save("run", run)
    save("usage", await _json(client, "GET", f"/jobs/{accepted['job_id']}/usage"))
    save("results", await _json(client, "GET", f"{API}/extractions/{run_id}/results"))
    save("record", await _json(
        client, "GET", f"{API}/extractions/{run_id}/reports/{target.doc_id}/record"))
    return dict(run)


async def amain(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("plan", "run"))
    parser.add_argument("target", nargs="?", choices=sorted(TARGETS))
    parser.add_argument("--endpoint", default="http://127.0.0.1:9514")
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--allow-cached", action="store_true")
    parser.add_argument("--wait-seconds", type=float, default=1800)
    parser.add_argument("--yes", action="store_true", help="spend money: required by `run`")
    args = parser.parse_args(argv)
    if args.command == "run" and not (args.target and args.yes and args.out_dir):
        parser.error("run needs a target, --out-dir and --yes")
    async with httpx.AsyncClient(base_url=args.endpoint, timeout=60) as client:
        await sign_in(client, os.environ["FDI_EVAL_EMAIL"], os.environ["FDI_EVAL_PASSWORD"])
        if args.command == "run":
            run = await run_target(client, args.target, args.out_dir, force=args.force,
                                   allow_cached=args.allow_cached,
                                   wait_seconds=args.wait_seconds)
            print(run["status"], run["id"], run["counts"], run["error"] or "")
            return
        for name in [args.target] if args.target else TARGETS:
            _body, plan = await plan_target(client, TARGETS[name], force=args.force)
            print(name, "to read:", plan["to_extract"], plan["summary"])


if __name__ == "__main__":
    try:
        asyncio.run(amain())
    except Refused as exc:
        raise SystemExit(f"refused: {exc}") from None
