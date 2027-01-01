# Deploy-day runbook — the Gated demo

The checklist for standing up the FDI **Gated demo** (see `CONTEXT.md`) on a fresh VM, from an
empty cloud account to a passing go-live smoke test. Follow it top to bottom; every step is a
command to run or a box to tick. You need: this repository, a browser, and a terminal.

What gets deployed is fixed by the repo — `docker/compose.prod.yml` (topology), `docker/Caddyfile`
(the only public surface), ADR-0001 (archived MinIO, mirrored) and ADR-0002 (the JWT gate). This
runbook does not change any of it; if a step here disagrees with those files, the files win and
this runbook has a bug.

Conventions used below:

- `DOMAIN` — the public hostname you buy in §2 (e.g. `fdi.example.com`).
- `VM_IP` — the VM's public IPv4 address.
- **Dev box** — the machine that holds today's corpus (dev compose stack). **VM** — the new host.
- On the VM, everything runs from the clone at `/opt/fdi`, as root (via `sudo`), because `.env`
  is root-owned (§3). Define this once per shell:

  ```bash
  cd /opt/fdi
  dc() { sudo docker compose -f docker/compose.prod.yml --env-file .env --profile graph "$@"; }
  ```

---

## 0. Before deploy day

- [ ] The commit you will deploy is merged to `main` and CI is green on it, **including the image
      publish jobs** (T9). Note its short SHA — CI tags images `sha-<short>` and `latest`.
- [ ] Both images exist for that tag (run anywhere logged in to GHCR, see §4):
      ```bash
      docker manifest inspect ghcr.io/jaimin-ptl07/fdi-backend:sha-<short>
      docker manifest inspect ghcr.io/jaimin-ptl07/fdi-frontend:sha-<short>
      ```
- [ ] You have, ready to paste: Azure Document Intelligence endpoint/key, Azure OpenAI
      endpoint/key/deployment, an optional Sentry DSN, and the email addresses of the Invitees.
- [ ] Pick one **Public filing** PDF that is **not** in the dev corpus, for the fresh-document
      validation (§8). Public filings only — the Gated demo has no handling for private documents.

---

## 1. VM: size, vendor, provision

### Sizing constraint (why ~16 GB, and why not Azure)

The demo ships the **full stack**, graph/vector tier included — it is the headline. The memory
ceilings in `docker/compose.prod.yml` add up to:

| Service | mem limit | Service | mem limit |
|---|---|---|---|
| worker | 3 G | postgres | 1 G |
| milvus | 3 G | minio, rabbitmq, frontend | 512 M each |
| api (BGE in-process) | 2 G | redis, etcd, edge, outbox-relay | 256 M each |
| agent-worker | 2 G | **total** | **≈ 13.5 G** |

These are ceilings, not steady usage. Plus the OS and Docker itself ⇒ **16 GB RAM
is the floor** for the full stack. Budget is
**≤ $30/month**.

| Option | RAM | Approx. monthly | Verdict |
|---|---|---|---|
| Azure B2s | 4 GB | ~$30 | **Too small** — cannot hold even Milvus + worker + api. |
| Azure B4ms / D4s-class | 16 GB | ~$120+ | Fits, but 4× the budget. |
| **Hetzner-class x86 (e.g. CX42 / CPX41 tier)** | 16 GB, 8 vCPU | ~€15–30 | **Chosen class.** Fits RAM and budget. |
| Hetzner ARM (CAX31) | 16 GB | cheaper | **Not usable**: the mirrored MinIO image (ADR-0001) is `amd64` only. |

The OCR and LLM work stays on Azure (Document Intelligence + OpenAI) regardless of where the VM
lives — that is a network call, not a reason to host on Azure. Prices drift; re-check on the day,
but the constraint is the table above: **x86_64, ≥ 16 GB RAM, ≥ 80 GB disk, ≤ $30**.

### Provision

- [ ] Create the VM: **Ubuntu 24.04 LTS, x86_64, 16 GB RAM, ≥ 80 GB disk**, your SSH key, a
      region near the audience. Note `VM_IP`.
- [ ] Cloud firewall (the provider's, not `ufw` — Docker's published ports bypass `ufw`):
      inbound **22/tcp** (ideally your IP only), **80/tcp**, **443/tcp**, **443/udp**. Nothing else.
- [ ] SSH in and install Docker Engine + the compose plugin:
      ```bash
      sudo apt-get update && sudo apt-get -y upgrade
      curl -fsSL https://get.docker.com | sudo sh
      sudo docker compose version   # must print v2.24+ (compose.prod.yml uses !reset)
      ```
- [ ] Set log retention. Every service logs to the host journal (`logging: journald` in
      `docker/compose.prod.yml`), so retention is decided here — this step is the single source
      of the numbers: **30 days, capped at 4 GB**, kept on disk across reboots, and **no rate
      limit** (dockerd writes every container's lines as one journal client, so the default
      10 000-lines/30 s budget would silently drop lines from a traceback storm — exactly the
      incident you need to read later; the size cap is the disk protection):
      ```bash
      sudo mkdir -p /etc/systemd/journald.conf.d
      printf '[Journal]\nStorage=persistent\nMaxRetentionSec=30day\nSystemMaxUse=4G\nRateLimitIntervalSec=0\n' |
        sudo tee /etc/systemd/journald.conf.d/fdi.conf
      sudo systemctl restart systemd-journald
      sudo systemd-analyze cat-config systemd/journald.conf | grep -E 'MaxRetentionSec|SystemMaxUse|RateLimit'
      ```
      The size cap wins if a service gets very chatty; if `journalctl --disk-usage` sits near
      4 GB with well under 14 days kept, raise `SystemMaxUse` (the 80 GB disk has room).
- [ ] Nothing else gets installed on the VM: every tool below runs inside a stack container
      (`pg_restore` in `postgres`, `mc` in the mirrored MinIO image, `fdi-admin` / `fdi-mirror`
      in `api`).
- [ ] Clone the repo at the deploy commit:
      ```bash
      sudo git clone https://github.com/jaimin-ptl07/FinancialDocumentIntelligence.git /opt/fdi
      cd /opt/fdi && sudo git checkout <short-sha>
      ```

---

## 2. Domain and DNS

- [ ] Buy the domain (any registrar). Decide the hostname: `DOMAIN`.
- [ ] Create DNS records: `A DOMAIN → VM_IP` (and `AAAA` if the VM has IPv6 and the firewall
      allows it). TTL 300 for deploy day.
- [ ] Wait until it resolves from outside **before** first boot — Caddy requests the certificate
      on start, and repeated failures hit the CA's rate limits:
      ```bash
      dig +short DOMAIN        # must print VM_IP
      ```

---

## 3. Secrets: `.env` placement

One `.env`, on the host, read by Compose at runtime, never baked into an image, never committed.

- [ ] Create it from the template and lock it down:
      ```bash
      cd /opt/fdi
      sudo cp .env.example .env
      sudo chown root:root .env && sudo chmod 600 .env
      sudo ls -l .env           # -rw------- 1 root root
      sudoedit .env
      ```
- [ ] Set, in `.env` (everything else may keep the template value):

  | Variable | Production value |
  |---|---|
  | `EDGE_DOMAIN` | `DOMAIN` |
  | `IMAGE_TAG` | `sha-<short>` from §0 (pin it; do not deploy `latest`) |
  | `POSTGRES_PASSWORD` | new random value; **same** value inside `FDI_DATABASE_URL` |
  | `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` | new random values; **same** values in `FDI_S3_ACCESS_KEY` / `FDI_S3_SECRET_KEY` |
  | `RABBITMQ_DEFAULT_USER` / `RABBITMQ_DEFAULT_PASS` | new random values; **same** values inside `FDI_BROKER_URL` |
  | `FDI_AUTH_SECRET` | `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` |
  | `FDI_AZURE_DI_ENDPOINT` / `FDI_AZURE_DI_KEY` | from Azure |
  | `FDI_GPT_ENDPOINT` / `FDI_GPT_KEY` / `FDI_GPT_DEPLOYMENT` / `FDI_GPT_MODEL` | from Azure. `FDI_GPT_DEPLOYMENT` / `FDI_GPT_MODEL` only seed the model config of an operation the registry does not have yet and serve a registry outage; once seeded, change the live model through the prompt & model registry, not here (workers log `llm_registry.settings_drift` when they disagree) |
  | `FDI_SENTRY_DSN` | the Sentry project DSN (optional; blank = off) |
  | `COMPOSE_DATA_ROOT` | leave as is — production uses plain named volumes and ignores it (deleting it only adds warnings) |

  Generate random values with `openssl rand -hex 24`. Use hex (no `@ : / %`) so they can sit
  inside the connection URLs without escaping. `FDI_S3_PUBLIC_ENDPOINT`, `FDI_S3_PUBLIC_SECURE`,
  `FDI_AUTH_COOKIE_PATH` and `FDI_CORS_ORIGINS` are pinned by `compose.prod.yml` — what `.env` says
  for them is overridden.
- [ ] Validate the file renders (catches typos and missing required vars without starting anything):
      ```bash
      dc config --quiet && echo OK
      ```
      `OK` is the pass signal. Warnings that an optional variable "is not set" are expected;
      an error (e.g. `EDGE_DOMAIN is required`) is not.

---

## 4. Registry login and image pull

The backend, frontend and mirrored MinIO images live in GHCR under `jaimin-ptl07`. If the
packages are private, the VM needs a read-only token.

- [ ] On GitHub: *Settings → Developer settings → Personal access tokens (classic)* → a token with
      **only** `read:packages`, expiry ≈ the demo's lifetime.
- [ ] Log in on the VM (root's Docker config, since compose runs as root) and pull:
      ```bash
      echo '<token>' | sudo docker login ghcr.io -u jaimin-ptl07 --password-stdin
      dc pull
      ```
      `dc pull` must finish without errors for every service. If a backend/frontend tag is
      missing, CI has not published that commit — fix that (§0); building on the VM
      (`dc build`) works but is slow and is not the plan.

---

## 5. Data mirror

The demo ships the dev corpus instead of re-paying Azure to re-extract it. Three parts:
**database dump**, **object-store sync**, then **rebuild the vector tier** from what was
copied (Milvus is not copied — it is derived; the structure graph lives in Postgres since
ADR-0026, so it arrives with the dump). Finish with the **consistency check**.

### 5a. Dev box: quiesce and export

Run from the repo root on the dev box, with the dev stack up. (`dcd` = the dev compose; drop the
override file if you do not use one.)

```bash
dcd() { docker compose -f docker/compose.yml -f docker/compose.override.yml --env-file .env "$@"; }
mkdir -p mirror/artifacts
```

- [ ] Stop the worker so no stage is mid-write while you copy:
      ```bash
      dcd stop worker
      ```
- [ ] Make sure the dev `api` runs this commit's image (`fdi-mirror` ships with it):
      `dcd up -d --build api`.
- [ ] Confirm the dev corpus is itself consistent — a gap here would only be copied across:
      ```bash
      dcd exec api fdi-mirror check        # must end "0 missing"
      ```
- [ ] Dump Postgres (custom format):
      ```bash
      dcd exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > mirror/fdi.dump
      ```
- [ ] Export the artifact bucket with `mc`, which ships inside the mirrored MinIO image. The bucket
      is `FDI_S3_BUCKET` (default `artifacts`). Only that bucket — Milvus's own bucket is rebuilt,
      not copied. (On Windows run this from Git Bash with `MSYS_NO_PATHCONV=1` prefixed, or from
      PowerShell with `${PWD}`.)
      ```bash
      MINIO_IMAGE=$(dcd config --images | grep /minio:)
      docker run --rm --network fdi_default --env-file .env \
        -v "$PWD/mirror/artifacts:/export" --entrypoint sh "$MINIO_IMAGE" -c \
        'mc alias set src http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" &&
         mc mirror --overwrite "src/$FDI_S3_BUCKET" /export'
      ```
- [ ] Note the object count for later: `find mirror/artifacts -type f | wc -l`.
- [ ] Restart the dev worker if you still need it: `dcd start worker`.
- [ ] Copy to the VM (the bundle contains filings and extracted data; keep it off shared storage):
      ```bash
      tar -czf fdi-mirror.tgz -C mirror .
      scp fdi-mirror.tgz <ssh-user>@VM_IP:/tmp/      # Hetzner's default user is root; Ubuntu cloud images use `ubuntu`
      ```

### 5b. VM: import

- [ ] Unpack and start **only** the stores:
      ```bash
      cd /opt/fdi
      sudo mv /tmp/fdi-mirror.tgz . && sudo mkdir -p mirror && sudo tar -xzf fdi-mirror.tgz -C mirror
      dc up -d postgres minio
      ```
- [ ] Restore the database into the fresh Postgres (`--no-owner`: the VM's DB user differs from
      dev's). Then let the one-shot `migrate` apply anything newer than the dump:
      ```bash
      dc exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner' < mirror/fdi.dump
      dc run --rm migrate
      ```
- [ ] Import the artifact bucket (MinIO publishes no port, so `mc` joins the compose network):
      ```bash
      MINIO_IMAGE=$(dc config --images | grep /minio:)
      sudo docker run --rm --network fdi_default --env-file .env \
        -v "/opt/fdi/mirror/artifacts:/import:ro" --entrypoint sh "$MINIO_IMAGE" -c \
        'mc alias set dst http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" &&
         mc mb --ignore-existing "dst/$FDI_S3_BUCKET" &&
         mc mirror --overwrite /import "dst/$FDI_S3_BUCKET" &&
         mc ls --recursive "dst/$FDI_S3_BUCKET" | wc -l'
      ```
      The printed count must equal the dev count from 5a.
- [ ] Bring up the rest of the stack:
      ```bash
      dc up -d
      dc ps          # every service running/healthy; `migrate` exited 0
      ```

### 5c. Stage-run / artifact consistency check

Every `done` stage-run row names the object its stage wrote; every document's source PDF sits at
its checksum key. This verifies every one of those objects made it across:

- [ ] ```bash
      dc exec api fdi-mirror check
      ```
      Must end `0 missing` (exit 0). Any `MISSING <doc_id> <stage|source> <key>` line means the
      sync is incomplete: re-run the import `mc mirror` in 5b (it is idempotent) and check again. If
      the key is missing on the dev box too, it was never there — fix it on dev, re-export.

### 5d. Rebuild the vector tier

The restored rows say `index` is done, but the new Milvus is empty.
`fdi-mirror replay` deletes the receipts of `index` and queues it again, reusing the mirrored
embeddings (no Azure cost). It is the only stage that writes outside the bucket and Postgres, and
nothing in the DAG runs after it, so re-running `embedding` itself is unnecessary. (The
structure graph needs nothing here: its `graph_node`/`graph_edge` rows came with the dump.) Replay is safe to repeat: if it stops partway, `check`
reports the receipts it already deleted as `MISSING` — run `replay` again and it queues every
one of them. It returns once all are queued in Postgres, broker or no broker; the workers and
`outbox-relay` then run `FDI_STEP_LIMIT_TOTAL` (2) at a time.

- [ ] Preview, then run:
      ```bash
      dc exec api fdi-mirror replay --dry-run     # one line per <doc_id> <stage>
      dc exec api fdi-mirror replay               # prints a correlation_id
      ```
- [ ] Wait for the worker to drain (`dc logs -f worker`, filter on the printed correlation_id),
      then confirm nothing failed and the receipts are back:
      ```bash
      dc exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c \
        "select stage_name, status, count(*), max(updated_at) from stage_run group by 1, 2 order by 1, 2"'
      dc exec api fdi-mirror check                # back to "0 missing"
      ```
      Look at the `index` rows: a `failed` group whose `max` is after the replay
      means a rebuild failed — `select doc_id, error from stage_run where status = 'failed' order by
      updated_at desc limit 5` (in `psql`) says why.
- [ ] Nothing to set up for the structure graph: its `graph_node` / `graph_edge` rows came with
      the dump, and `migrate` owns their schema (ADR-0026). To confirm, check that
      `GET /api/documents/<doc_id>/graph/structure` returns sections for a mirrored Report (§8
      shows how to get a token). If a Report's graph is missing, reload it from its stored
      `graph` artifact (no Azure): `dc exec worker fdi-graph backfill --dry-run`, then
      `dc exec worker fdi-graph backfill`. It loads every Report's graph again.
- [ ] Remove the bundle from the VM once 5c and 5d pass: `sudo rm -rf mirror fdi-mirror.tgz`.

---

## 6. Accounts

The dump carried over the dev box's accounts.

- [ ] Review and deactivate any that should not exist here:
      ```bash
      dc exec api fdi-admin list-users
      dc exec api fdi-admin deactivate-user --email <dev-account>
      ```
- [ ] Create your own operator account and each Invitee (omit `--password` to generate one; it
      is printed **once** — paste it straight into the invitation):
      ```bash
      dc exec api fdi-admin create-user --email you@example.com
      dc exec api fdi-admin create-user --email invitee@example.org
      ```

---

## 7. Edge and health

- [ ] `https://DOMAIN` loads in a browser with a valid certificate (padlock, issuer Let's Encrypt
      or ZeroSSL). If not: `dc logs edge` — ACME errors almost always mean DNS (§2) or the firewall (§1).
- [ ] Probes answer without a token:
      ```bash
      curl -fsS https://DOMAIN/api/health      # {"status":"ok"}
      curl -fsS https://DOMAIN/api/ready       # 200; a 503 names the failing dependency
      ```
- [ ] The gate is closed to anonymous callers:
      ```bash
      curl -s -o /dev/null -w '%{http_code}\n' https://DOMAIN/api/documents   # 401
      ```
- [ ] Nothing but the edge is reachable from outside (run from your laptop, not the VM):
      ```bash
      for p in 5432 6379 5672 15672 9000 9001 2379 19530 8000 3000; do
        nc -z -w 3 VM_IP $p && echo "OPEN $p  <-- wrong"; done; echo done
      ```

---

## 8. Fresh-document validation

Proves the deployed pipeline end to end on the new host — real Azure calls, real worker, the new
Milvus and the Postgres structure graph — rather than only serving mirrored results.

- [ ] Log in at `https://DOMAIN` with your operator account.
- [ ] Upload the Public filing chosen in §0: **Companies** → open (or create) its Company →
      **Reports** → **Upload report**. Processing starts on its own. Watch its stages progress until every
      stage — including `ocr`, `semantic`, `embedding`, `index`, `graph_load` and `fog_reason` —
      shows done.
      A failed stage shows its error; the correlation id it carries finds the same failure in
      `dc logs worker` and (if configured) in Sentry.
- [ ] Open the document: the PDF preview loads, and an artifact/provenance view loads (these are
      the presigned URLs travelling through the edge to MinIO — ADR-0001 amendment).
- [ ] On the new document's report view, click **Read figures** (the extraction job): the job goes queued → running →
      succeeded and fields fill in with page citations.
- [ ] Ask the corpus a question through the API (`POST /ask`, which retrieves over Milvus and the
      structure graph — so an answer citing a **mirrored** filing proves 5d rebuilt the vector
      tier; the **Research** chat in the UI is the same check by hand). On any machine with
      `curl` and `python3`:
      ```bash
      D=https://DOMAIN; read -rp 'email: ' EM; read -rsp 'password: ' PW; echo
      T=$(curl -fsS "$D/api/auth/login" -H 'content-type: application/json' \
            -d "{\"email\":\"$EM\",\"password\":\"$PW\"}" |
        python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
      J=$(curl -fsS "$D/api/ask" -H "authorization: Bearer $T" -H 'content-type: application/json' \
            -d '{"question":"What was <mirrored company> total revenue in <year>?"}' |
        python3 -c 'import json,sys; print(json.load(sys.stdin)["job_id"])')
      curl -fsS "$D/api/jobs/$J" -H "authorization: Bearer $T"          # repeat until "succeeded"
      curl -fsS "$D/api/jobs/$J/result" -H "authorization: Bearer $T"   # answer + citations
      ```
      Ask one question about the mirrored filing and one about the new one; both answers must cite
      the right document. (The token lasts ~15 minutes; log in again if a call returns 401.)
- [ ] `dc exec api fdi-mirror check` still ends `0 missing`.

---

## 9. Snapshots

- [ ] Take a provider snapshot of the VM **now** — the known-good, mirrored, validated state.
      Label it `fdi-golive-<date>-<short-sha>`.
- [ ] Enable the provider's automatic backups (Hetzner: ~20 % of the server price) or schedule a
      weekly snapshot. A snapshot of a running VM can catch Postgres mid-write; for a guaranteed
      clean point, `dc stop` first, snapshot, `dc up -d`.
- [ ] Optional belt-and-braces: a nightly database dump kept off the VM:
      ```bash
      dc exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > fdi-$(date +%F).dump
      ```

---

## 10. Uptime check

- [ ] In an external monitor (UptimeRobot, Better Stack, or similar — free tier is enough), add an
      HTTPS keyword check on `https://DOMAIN/api/health` expecting `ok`, every 5 minutes, alerting
      your email.
- [ ] Add a second check on `https://DOMAIN/api/ready` expecting HTTP 200 — it fails when Postgres,
      MinIO or RabbitMQ is down even if the API process is up.
- [ ] Confirm both show "up", and that the certificate-expiry alert (if the tool offers one) is on.

---

## 11. Go-live smoke checklist

Run it as an **Invitee** would, in a private browser window, after everything above:

- [ ] **Login** — `https://DOMAIN` redirects to the login page; a wrong password is refused; the
      Invitee credentials get in.
- [ ] **Upload** — add a small Public filing PDF to a Company (**Reports** → **Upload report**); it appears in
      that Company's Reports tab.
- [ ] **Job completes** — its pipeline stages reach done; **Read figures** on its report view moves
      queued → running → succeeded.
- [ ] **Preview loads** — the PDF preview and an artifact view open without errors.
- [ ] **Session** — leave the tab idle past 15 minutes, click around: still signed in (silent
      refresh). **Sign out** returns to the login page, and reloading any page asks for login again.
- [ ] `dc logs --since 30m api worker | grep -i error` shows nothing unexpected; Sentry (if
      configured) has no new issues.
- [ ] Logs reach the host journal (retention depends on it, §1):
      `sudo journalctl CONTAINER_NAME=fdi-api-1 -n 3` prints recent api lines.

When every box is ticked, send the invitations.

---

## Day-2 reference

| Task | Command |
|---|---|
| Status | `dc ps` |
| Logs (host journal, retention per §1) | Recent: `dc logs -f --since 1h api worker` (Docker's local cache — small, and lost on recreate). Anything older: `journalctl CONTAINER_NAME=fdi-worker-1 --since -7d` |
| Log retention depth | `journalctl --disk-usage`; oldest kept line: `journalctl -o short-iso \| head -1` — should reach ≥ 14 days back once the box is that old |
| Upgrade to a new commit | `git fetch && git checkout <sha>`, set `IMAGE_TAG=sha-<short>` in `.env`, `dc pull && dc up -d` |
| Revoke an Invitee | `dc exec api fdi-admin deactivate-user --email <x>` (refresh refused at once; access token expires ≤ 15 min) |
| Re-verify storage | `dc exec api fdi-mirror check` |
| Reload structure graphs (ADR-0026) | `dc exec worker fdi-graph backfill [--dry-run] [--force]` (from the stored `graph` artifacts; it can be repeated, and `--force` is not needed) |
| A Report does not move on | Its steps: `select stage_name, status, attempt, error_kind, error, available_at, dispatched_at, owed_since, heartbeat_at from stage_run where doc_id = '<id>' order by created_at`. `owed_since` is when a step was first due that could not be started then, or that an outage had queued again. `queued` and never sent: two others are running, a service it needs is away (next row), or RabbitMQ is down (`step.publish_failed` in `dc logs outbox-relay`). `running` with a `heartbeat_at` older than `FDI_STEP_LEASE_SECONDS` (120): its worker was lost, and the relay queues it again, three attempts in all; for `semantic` and `fog_mapping` the count starts again when it had new answers saved (`select count(*), max(created_at) from paid_answer where doc_id = '<id>'` shows how far it is). `queued` with an `attempt` above 1: the row before it failed (`error_kind`, `error`), and it is tried again at `available_at`. `queued` with an `error`: it could not be started (`error` says why, MinIO for example). It uses no attempt and is sent again at `available_at`, after a wait that grows to at most 15 minutes, until it starts. Nothing open: the relay's repair check settles the run within 5 minutes, if it has one. Otherwise `POST /docs/<id>/reprocess?from=<stage>`. The same request makes a step that waits for its `available_at` due at once: use it after removing the cause |
| Azure, MinIO or Milvus is away | `select * from service_health where state <> 'closed'` shows which, since when (`unavailable_since`), the last error, and when the next step tries it (`retry_at`). In `dc logs worker outbox-relay`: one `service.breaker_opened` when it starts and one `service.breaker_closed` when it is over, with `service.still_unavailable` for each try between. The steps that need it wait, use no attempt, and go on by themselves, as a rule within 10 minutes of its return, or after the wait the service asked for. It takes one such wait longer each time the step that tries it ends without having asked the service, and up to 5 minutes longer if that step's worker or message is lost. While `azure_ocr` is away each try sends a PDF, unless Azure has accepted that one already, and may be charged for if Azure answers 500, 502 or 504: `select count(*) from ocr_usage_event where uncertain` shows how many charges are uncertain. To try it now: `update service_health set retry_at = now() where state = 'open'`. A step that waited 24 hours stops as `unavailable`: restart it as the next row says. To switch the breakers off, set `FDI_CIRCUIT_BREAKERS_ENABLED=false` in `.env` and `dc up -d api worker outbox-relay` (all three read it): every failure then uses an attempt again, and nothing stops for waiting a day |
| A Report was deleted but something may be left | Its files go after its rows, so an API that is killed in between, or that loses the reply to the commit, leaves all of them and no `may_be_left` line. To find them, list the deleted Reports: `select subject_id as doc_id, details->>'checksum' as checksum, occurred_at from audit_event where action = 'report.deleted' order by occurred_at desc` (`checksum` is empty for those deleted before #223), and look in the MinIO bucket for `artifacts/<doc_id>/`, `extractions/<doc_id>/` and `documents/<checksum>.pdf`; in Milvus for entries with `doc_id == "<doc_id>"`. What failed without a crash is logged: `dc logs api worker \| grep may_be_left`: `report.files_may_be_left` (the API) has the `doc_id` and the `checksum`, `report.vectors_may_be_left` and the worker's `step.leavings_may_be_left` the `doc_id`. Once MinIO or Milvus is back, delete by hand what is under `artifacts/<doc_id>/` and `extractions/<doc_id>/`, and the entries with `doc_id == "<doc_id>"`. Delete `documents/<checksum>.pdf` only if `select id from document where checksum = '<checksum>'` finds nothing: the same PDF may have been uploaded again |
| `ocr` stopped with `uncertain_charge` | Azure was sent the PDF twice and gave no result; each may have been charged. `select state, pages, submitted_at, updated_at, token is not null as has_token from ocr_operation where doc_id = '<id>' order by submitted_at` shows both (do not print `token`: it gives access to the result). Compare with the Azure portal. Reprocessing from `ocr` does not send it again: that needs a Retry by a person, `POST /api/v1/reports/<id>/processing/retry`. Each Retry may be charged twice; `GET /api/v1/reports/<id>/processing` shows the cost first (`retry_cost_inr`), which the Retry has to send as `accepted_cost_inr` |
| `semantic` stops with `sections failed to classify` and `error_kind` `code_error` | More than 5% of the sections (at least 2) got a reply that is no label. Replies are saved, so a restart reads the same ones and stops again, at no cost. Make another prompt version or model for `semantic.classify` live, then `POST /docs/<doc_id>/reprocess?from=semantic`: every section is asked again and paid for |
| Find and restart stopped Reports | As an admin, open Processing: it lists every step that stopped, with the technical error, and retries the chosen ones or all of one kind after showing the cost. Without the screen: `select r.doc_id, r.outcome, s.stage_name, s.error_kind, s.attempt, s.error from processing_run r join stage_run s on s.processing_run_id = r.id where r.outcome in ('stopped', 'with_gaps') and s.status = 'failed' and not exists (select 1 from processing_run n where n.doc_id = r.doc_id and n.requested_at > r.requested_at) and not exists (select 1 from stage_run l where l.processing_run_id = r.id and l.stage_name = s.stage_name and l.created_at > s.created_at) order by r.finished_at;` lists, for the latest run of each Report, the steps that stopped and why. Remove the cause: `refused` is a key, a permission or a PDF that Azure does not read; `unavailable` and `rate_limited` a service; `missing_input` a stored result that has gone (restore it, or ask for its stage, which costs money for `ocr`, and for what `semantic` and `fog_mapping` have no saved answer for); `code_error` a bug. Then `POST /docs/<doc_id>/reprocess?from=<stage_name>`. What follows the step runs by itself, and what is stored is not paid for again |
| A Report of a Batch does not move on | `select b.id, b.name, b.status, b.pause_reason, r.doc_id from processing_batch b join processing_run r on r.batch_id = b.id where r.finished_at is null order by b.created_at, r.requested_at`. `draft` and `paused`: its steps stay `queued` until an admin starts or resumes the Batch (on its page under Processing, or `POST /api/v1/batches/<id>/start` or `/resume`), and no other request can start them (409 with the Batch's name). `running`: everyday uploads go first, and all Batches together get one step fewer than `FDI_STEP_LIMIT_TOTAL`, so one at a time with the default of 2. A Batch goes Report by Report, in the order they were added. An everyday request that joined a running Batch's Report (a free one, or for a step the Batch makes anyway) waits with it once the Batch is paused; the Report's page then names the Batch. A Batch keeps the result of a step whose prompt, model or version has changed, without looking whether its file is still in MinIO. If it is gone, what reads it stops with `missing_input`: an everyday reprocess from that step repairs it (and pays), another Batch does not. In a paused Batch only an `ocr` whose PDF Azure has accepted still runs: its result is paid for and is gone after a day |
| A Batch stopped at its spending limit | `paused` with the reason `spending_limit`. Nothing failed: what is free is finished first, and each step that has to pay waits with its saved answers. `GET /api/v1/batches/<id>` shows `spent_inr`, `spending_limit_inr` and `estimated_ocr_inr` (what the PDFs still to be read will cost, with 500 pages for each that was never sent). To go on, use the Batch's page under Processing ("Raise the limit", then "Resume"), or raise the limit (`PATCH /api/v1/batches/<id>` with `{"spending_limit_inr": <more>}`), then `POST /api/v1/batches/<id>/resume`: raising alone starts nothing, and Resume answers 409 and names the amount while the limit is too low. `more_needed_inr` in the same reply says by about how much: what the next step in line still needs, which for a PDF is its expected cost. A later PDF may stop the Batch again. After a pause by a person, Resume does not answer 409 but leaves the Batch `paused` at its limit, with its free steps going on. The steps in line, with the amount of each PDF: `select r.doc_id, s.gaps->>'needs_inr' as needs_inr from processing_run r join stage_run s on s.processing_run_id = r.id where r.batch_id = '<id>' and r.finished_at is null and s.status = 'queued' and s.error_kind = 'spending_limit' order by r.requested_at, r.id`. Why it stopped is in the Audit log (`batch.paused`). It can have spent a little more than the limit: one model call for each step of a Batch that was running. The Azure bill can be higher still: `paid_call.not_saved` in `dc logs worker` is an answer that was paid for and could not be recorded, and a request that timed out may be charged for without any trace here. With `FDI_STEP_LIMIT_TOTAL` above 2 it can also stop early, for the estimate of a PDF that is being read; if `more_needed_inr` is null afterwards, just resume it. To stop its free steps too, pause it (`POST /api/v1/batches/<id>/pause`). To stop for good, leave it paused; its finished Reports are not touched |
| Run more steps at once | Set `FDI_STEP_LIMIT_TOTAL` in `.env` for more than 2, with enough `FDI_WORKER_CONCURRENCY`, then `dc up -d api worker outbox-relay`: all three send steps, and the worker also refuses one beyond it, so all must know it |
| The relay restarted itself | `relay.stuck` in its log: a connection to Postgres had gone silent, and nothing was recovered for `FDI_RELAY_STUCK_AFTER_SECONDS` (600). It carries on by itself. If it repeats, look at the network between the containers |
| Roll back | restore the §9 snapshot, or check out the previous SHA and set its `IMAGE_TAG`. To a release before #216, first run the steps under "Roll back" in [release-checklist.md](release-checklist.md): steps that are queued in Postgres would otherwise stay there |

## Upgrading a host that ran Neo4j (ADR-0026, #133)

The structure graph moved from Neo4j into Postgres (`graph_node` / `graph_edge`, migration 0039).
On a host deployed before that change:

1. Deploy as usual. `migrate` creates the two empty tables; there is no `neo4j` service any more,
   so its container simply stops existing. `FDI_NEO4J_*` lines left in `.env` are ignored.
2. Reload every Report's graph from its stored `graph` artifact (no Azure):
   ```bash
   dc exec worker fdi-graph backfill --dry-run   # lists one line per Report
   dc exec worker fdi-graph backfill
   ```
3. Check: `GET /documents/<id>/graph/structure` returns sections for a Report.
4. **One release later**, delete the old Neo4j data by hand (the `neo4jdata` volume in prod;
   `${COMPOSE_DATA_ROOT}/neo4j` on a dev box). Until then a revert can still bring Neo4j back.

## Agent system (S6–S10)

**Services.** The agent system adds two:
- `agent-worker` runs Agent runs from queue `fdi.agent`; size it with `FDI_AGENT_WORKER_CONCURRENCY`.
- `outbox-relay` (`fdi-agent relay`) publishes queued work, sends the steps of Reports and recovers the lost ones, re-dispatches runs whose worker was lost, purges checkpoints, summarises old run activity and checks the alerts every minute.

**Deploy step.** `migrate` runs `alembic upgrade head && fdi-agent setup-checkpoints && fdi-agent seed-registry`. All are idempotent. `seed-registry` seeds the prompt/model registry from code; prod seeds no code drafts. Changing a prompt or model, promoting it from local and rolling it back: [LLM observability, Changing prompts and models](llm-observability.md#changing-prompts-and-models) (ADR-0025).

| Task | Command |
|---|---|
| Health of the agent system | `dc exec api fdi-agent health`: prints stuck runs, the outbox backlog, the failure rate, today's spend and the alerts on Reports (next rows); exits 1 if any alert holds |
| Alert `stopped_steps` | Steps stopped in the last 24 hours. Open Processing, remove the cause and retry. It clears when they are retried, or after the 24 hours |
| Alert `service_unavailable` | See "Azure, MinIO or Milvus is away". It clears by itself once the service is back |
| Alert `processing_backlog` | Nothing has moved for an hour; a long queue alone does not alert. The text says which: "cannot be started": `select doc_id, stage_name, owed_since, error from stage_run where status = 'queued' and error is not null and available_at > now()` says why; `AccessDenied` is MinIO refusing the key. "lost their worker": the sweep of `outbox-relay` does not work, see its log. "are due and none starts": a place is free and no worker takes a step: look at `dc ps worker` and its log, at RabbitMQ, and for `step.publish_failed` in the log of `outbox-relay`. It also fires during a long step if `FDI_WORKER_CONCURRENCY` is below `FDI_STEP_LIMIT_TOTAL`: that is a misconfiguration, as the free place has no worker; raise the one or lower the other. It is sent again if a cause is added |
| Outbox relay alive | `dc logs --since 10m outbox-relay` shows `outbox.published` and no repeated `outbox.relay_tick_failed`; `fdi-agent health` shows no `outbox_backlog` |
| A run looks stuck | `fdi-agent health` lists stuck run ids. If its worker died, the relay re-dispatches it within one lease (`FDI_AGENT_LEASE_SECONDS`) and it resumes from its checkpoint. If its worker is alive but wedged, run `dc exec api fdi-agent fail-run <run_id> --reason "<why>"`. The Invitee sees the run failed and can resume it. |
| Resume a failed run (for an Invitee) | `POST /api/v1/agent-runs/{run_id}/resume` as that Invitee. Runs whose checkpoints were purged (after `FDI_AGENT_CHECKPOINT_RETENTION_DAYS`) cannot be resumed. |
| Spend | `dc exec api fdi-agent costs --days 7`: per day, per Invitee and per completed Agent task |
| Change the daily spend cap | Set `FDI_DAILY_COST_CAP_INR` in `.env` (0 = off), then `dc up -d api`. New submissions use it; runs already queued keep the allowance they were given. |
| Find a request's trace | Sentry → Performance → search `fdi.correlation_id:<id>` (the id in a problem+json `instance`, or the `X-Request-ID` header), or `fdi.agent_run_id:<run_id>`. Logs: `journalctl CONTAINER_NAME=fdi-agent-worker-1 \| grep <run_id>`. |
| Retention | Checkpoints: 14 days after a run ends (`fdi-agent purge-checkpoints`). Run events and tool audit: 180 days, then summarised onto the run (`fdi-agent purge-activity`). Conversations, Research sessions and Research reports: kept until the Invitee deletes them. |
| Before a deploy touching agents | docs/operations/release-checklist.md |
