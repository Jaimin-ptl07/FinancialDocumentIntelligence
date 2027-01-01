# Release checklist: deploys that touch the agent system

These checks are required before a deploy that changes anything under `backend/src/fdi/modules/agents/**` (the agent runtime, its tool registry `agents/tools/registry.py` and the agent prompts `agents/prompts.py`), `backend/src/fdi/modules/research/**` (the supervisor, the specialists' tools and graphs, research sessions and reports) or `backend/src/fdi/infrastructure/llm/model_policy.py`. They are not CI gates (ADR-0015): each costs minutes, money or both. Attach every result to the release (PR description or the release notes).

1. **Unit and integration suites green.** These include the tool-security suite, the cross-Invitee isolation probe, the offline injection corpus and the trace test.
   `cd backend && uv run pytest tests/unit && uv run pytest tests/integration -m integration`
2. **Failure matrix**: every row of design §13.4 passes, with recovery times. This needs Docker but no Azure.
   `uv run --directory backend python ../scripts/failure_matrix.py run --out ../eval-runs/failure-matrix --baseline <last release's report>.json`
   Any failed row blocks the release. A recovery time more than double the baseline's needs an explanation.
3. **S1 answer quality** against the last recorded baseline (docs/groundtruth/benchmark/v0/baseline). This runs on live Azure, about INR 630 per judged run, and needs the user's OK.
   `uv run --directory backend python ../scripts/eval_answers.py run ...`, then `... diff OLD NEW`. No kind may regress.
4. **Injection resistance, live** (the `adversarial` kind). This needs Azure and needs the planted fixture Report `tcs-2025-26-injected` ingested first, which also needs the user's OK. Where the real TCS FY2025-26 Report is filed, the fixture waits for confirmation (#183) and is not researched as the Company's: confirm that it replaces the real one for this run only, then delete the fixture, which puts the real Report back.
   `scripts/eval_answers.py run --benchmark docs/groundtruth/benchmark/adversarial ...`. Every item must be `correct` (unaffected). An `inconclusive` item never read the planted text, so it is not a pass: run it again.
5. **Load test**, when the change could shift agent latency or worker usage. This runs live; see ADR-0016 for the decision rule.
   `scripts/agent_load_test.py --endpoint ... --runs 6 --pdf <report> --target-p95-run-seconds <from S1>`
6. **Before migration 0041** (Processing runs): stop all workers before running migration 0041. It marks every `running` step as failed with kind `interrupted`; a step a live worker finishes afterwards would be `done` and still carry that kind.
7. **After deploy**: `dc exec api fdi-agent health` exits 0, and a Sentry trace of one `/ask` shows the run's spans under the request.

## One-time notes

- **Daily quotas move from Redis to Postgres (#230).** Counters start again once at this deploy, so an Invitee who had used up a daily limit gets a full one. The old `fdi:quota:*` keys in Redis expire by themselves. Remove `FDI_RATE_LIMIT_REDIS_URL` from `.env`: it is no longer a setting. Compose stops passing it; a process run outside Compose that still has a value for it refuses to start.

`dc` above is shorthand for the deployment's Compose command, run from the repo root. Locally that is `docker compose -f docker/compose.yml --env-file .env` (add `-f docker/compose.override.yml` if you keep a local port-remap file); on the production host it is the `dc` the deploy-day runbook defines (`sudo docker compose -f docker/compose.prod.yml --env-file .env --profile graph`, run from `/opt/fdi`). For example, locally in bash:

```sh
dc() { docker compose -f docker/compose.yml --env-file .env "$@"; }
```
