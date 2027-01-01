#!/usr/bin/env bash
# The deploy of E2 and the way back, on a throw-away project: NEW is this checkout, OLD the
# release before the epic. Azure is a fake. Every "ok" line is checked; the first miss ends it.
set -euo pipefail
NEW=$(cd "$(dirname "$0")/.." && pwd); HERE=$NEW/rehearsal; OLD=$NEW/before
say() { printf '\n=== %s  %s\n' "$(date +%T)" "$*"; }
ok() { echo "ok: $*"; }
miss() { echo "MISS: $*"; exit 1; }
old() { RELEASE=old docker compose -p rehearse232 --env-file "$HERE/rehearsal.env" -f "$OLD/docker/compose.yml" -f "$HERE/override.yml" "$@"; }
new() { RELEASE=new docker compose -p rehearse232 --env-file "$HERE/rehearsal.env" -f "$NEW/docker/compose.yml" -f "$HERE/override.yml" -f "$HERE/override-new.yml" "$@"; }
re() { (cd "$NEW/backend" && uv run --no-sync python "$HERE/rehearse.py" "$@"); }
q() { docker exec rehearse232-postgres-1 psql -U fdi -d fdi -qtA -F ' ' -c "$1"; }
show() { docker exec rehearse232-postgres-1 psql -U fdi -d fdi -c "$1"; }
is() { local got; got=$(q "$2"); [ "$got" = "$3" ] && ok "$1: $got" || miss "$1: $got, not $3"; }
until_is() { local i got; for i in $(seq "$4"); do got=$(q "$2" || true); [ "$got" = "$3" ] && { ok "$1 after about $i s"; return; }; sleep 1; done; miss "$1: still '$got', not '$3'"; }
finished() { until_is "$1 done" "select count(distinct stage_name) from stage_run where doc_id='$2' and status='done' and stage_name in ('index','fog_reason')" 2 600; }
ended() { until_is "$1 complete" "select outcome from processing_run where doc_id='$2' order by requested_at desc limit 1" complete 600; }
sent() { grep -oE 'PDFs sent [0-9]+' "$HERE/azure.log" | tail -1 | grep -oE '[0-9]+'; }
api() { local i; for i in $(seq 120); do curl -fs -o /dev/null http://127.0.0.1:19514/health && return; sleep 2; done; miss "the API does not answer"; }
trap 'c=$?; if [ $c != 0 ]; then say "FAILED"; docker ps -a --format "{{.Names}} {{.Status}}"; for s in api worker outbox-relay migrate; do echo "--- $s"; docker logs --tail 60 rehearse232-$s-1 2>&1 | cut -c1-600; done; fi' EXIT

{ grep -vE "^(COMPOSE_DATA_ROOT|FDI_AZURE_DI_|FDI_GPT_ENDPOINT|FDI_GPT_KEY|FDI_AUTH_SECRET|FDI_EXTRACTION_SCHEMA_PATH|FDI_LANGFUSE|FDI_SENTRY|FDI_ATLAS)" "$NEW/.env.example"
  printf '%s\n' "" COMPOSE_DATA_ROOT=/unused FDI_AZURE_DI_KEY=fake FDI_AZURE_DI_MODEL=prebuilt-layout \
    FDI_AZURE_DI_API_VERSION=2024-11-30 FDI_AZURE_DI_POLLING_TIMEOUT_S=600 FDI_GPT_KEY=fake \
    FDI_AUTH_SECRET=rehearsal-only-0123456789abcdef0123456789abcdef FDI_AUTH_ACCESS_TTL_SECONDS=86400 \
    FDI_EXTRACTION_SCHEMA_PATH=docs/architecture/field-extraction-schema.v4_3.json
} > "$HERE/base.env"
(cd "$NEW/backend" && PYTHONUNBUFFERED=1 exec uv run --no-sync python "$HERE/rehearse.py" azure) > "$HERE/azure.log" 2>&1 &
for _ in $(seq 60); do [ -f "$HERE/rehearsal.env" ] && break; sleep 1; done
[ -f "$HERE/rehearsal.env" ] || { cat "$HERE/azure.log"; miss "no fake Azure"; }

say "Build both"
old build api > "$HERE/build-old.log" 2>&1 || { tail -40 "$HERE/build-old.log"; miss "old build"; }
new build api > "$HERE/build-new.log" 2>&1 || { tail -40 "$HERE/build-new.log"; miss "new build"; }

say "A. The old release, with work in hand"
old up -d --no-build; api
old exec -T api fdi-admin create-user --email admin@example.test --password correct-horse-battery-staple
old exec -T api fdi-admin grant-admin --email admin@example.test
A=$(re upload 1); finished "A" "$A"
L=$(re upload 2); finished "L" "$L"
# What the live app has: old failed steps, and steps left "running" that no message belongs to.
q "update stage_run set status='failed', error='an old failure', updated_at=now()-interval '5 days' where doc_id='$L' and stage_name='knowledge'"
q "update stage_run set status='running', updated_at=now()-interval '5 days' where doc_id='$L' and stage_name='index'"
sleep 5; FACTS=$(q "select count(*) from financial_observation"); DONE=$(q "select count(*) from stage_run where status='done'")
echo "figures before: $FACTS; steps done: $DONE"; [ "$FACTS" -gt 0 ] || miss "no figures before"

say "B2. The owner's case: nothing is waiting"
old stop; new up -d --no-build postgres rabbitmq
until_is "Postgres" "select 1" 1 90
for _ in $(seq 60); do new exec -T rabbitmq rabbitmqctl -q list_queues name messages > "$HERE/queues" 2>/dev/null && break; sleep 2; done
cat "$HERE/queues"; awk '$2+0>0{f=1} END{exit f}' "$HERE/queues" && ok "every queue is empty" || miss "messages wait"
docker exec rehearse232-postgres-1 pg_dump -U fdi -d fdi -Fc > "$HERE/before.dump"; docker exec -i rehearse232-postgres-1 pg_restore --list < "$HERE/before.dump" | tail -2
is "open jobs" "select (select count(*) from api_job where status in ('queued','running')) + (select count(*) from agent_run where status in ('queued','running','awaiting_approval')) + (select count(*) from outbox_event where published_at is null)" 0
new up -d --no-build etcd minio redis; new up -d --no-build milvus
T=$(date +%s); new run --rm -T migrate; echo "migrate took $(( $(date +%s) - T )) s with the start of its container"
is "version" "select version_num from alembic_version" 0048
is "Processing runs" "select count(*) from processing_run" 0
show "select status, error_kind, count(*) from stage_run group by 1,2 order by 1,2"
is "steps running" "select count(*) from stage_run where status='running'" 0
SENT=$(sent); new up -d --no-build; api
new exec -T api fdi-agent health || echo "health: exit $?"
new exec -T api fdi-mirror check || echo "mirror: exit $?"
echo "waiting 6 minutes: longer than the relay's repair check"; sleep 360
is "Processing runs nobody asked for" "select count(*) from processing_run" 0
is "steps done, as before" "select count(*) from stage_run where status='done'" "$DONE"
is "figures, as before" "select count(*) from financial_observation" "$FACTS"
[ "$(sent)" = "$SENT" ] && ok "no PDF was sent" || miss "PDFs sent: $(sent), not $SENT"
new logs --since 15m api worker agent-worker outbox-relay | grep -E "relay_tick_failed|dispatch_failed|publish_failed|legacy" && miss "errors in the logs" || ok "no errors in the logs"
new exec -T worker fdi-companies backfill; new exec -T worker fdi-facts backfill
is "figures after the backfills" "select count(*) from financial_observation" "$FACTS"
C=$(re upload 3); ended "C, uploaded into the new release" "$C"

say "D. Roll back, with a Batch and a Report in hand"
BATCH=$(re call POST /api/v1/batches '{"name":"Rehearsal","spending_limit_inr":1000}' | grep -oE '"id": ?"[^"]+"' | head -1 | cut -d'"' -f4); echo "Batch $BATCH"
H=$(re upload 4 "batch_id=$BATCH"); I=$(re upload 5)
until_is "I is being read" "select count(*) from stage_run where doc_id='$I' and stage_name='semantic' and status='running'" 1 300
new stop api worker agent-worker outbox-relay
NOW=$(q "select count(*) from financial_observation")
docker exec rehearse232-postgres-1 pg_dump -U fdi -d fdi -Fc > "$HERE/after.dump"
new run --rm --no-deps -T api fdi-agent close-open-steps > "$HERE/unfinished.txt"; echo "to start again:"; cat "$HERE/unfinished.txt"
grep -q "$I" "$HERE/unfinished.txt" && ok "I is listed" || miss "I is not listed"
new run --rm --no-deps -T api alembic downgrade 0040
is "version" "select version_num from alembic_version" 0040
old up -d --no-build --remove-orphans; api
is "version, with the old release running" "select version_num from alembic_version" 0040
is "figures after the way back" "select count(*) from financial_observation" "$NOW"
while read -r doc stage _; do re call POST "/docs/$doc/reprocess?from=$stage"; done < "$HERE/unfinished.txt"
finished "I, in the old release" "$I"
J=$(re upload 6); finished "J, uploaded into the old release" "$J"

say "B. Forward again, with a step cut off"
K=$(re upload 7)
until_is "K is being read" "select count(*) from stage_run where doc_id='$K' and stage_name='semantic' and status='running'" 1 300
old stop; new up -d --no-build postgres rabbitmq; until_is "Postgres" "select 1" 1 90; sleep 15
for _ in $(seq 60); do new exec -T rabbitmq rabbitmqctl -q list_queues name messages && break; sleep 2; done
new up -d --no-build etcd minio redis; new up -d --no-build milvus; new run --rm -T migrate
is "version" "select version_num from alembic_version" 0048
new up -d --no-build; api
ended "K, by its waiting message" "$K"
show "select doc_id, from_stage, outcome from processing_run"
is "Reports with a Processing run" "select count(distinct doc_id) from processing_run where doc_id <> '$K'" 0
tail -1 "$HERE/azure.log"
say "All of it passed"
