# Running FDI on a laptop

`docker/compose.laptop.yml` is an overlay for one person running the whole stack on one machine. It never goes on a reachable host: it inherits `compose.yml`'s published ports (ADR-0001).

```sh
dcl() { docker compose -f docker/compose.yml -f docker/compose.override.yml \
          -f docker/compose.laptop.yml --env-file .env "$@"; }
dcl up -d                       # app
dcl exec api fdi-mirror replay  # once, after the first start: fill the new Milvus
```

To send traces to Langfuse, start `observability/compose.yml` first and add `-f docker/compose.obs.yml` as the last file (see `llm-observability.md`).

## What the overlay changes

| Change | Why it is safe here | Undo |
|---|---|---|
| **One worker for both queues.** `worker` consumes `celery,fdi.agent`; `agent-worker` moves to the `split-workers` profile. | The split (ADR-0008, ADR-0016) stops research from starving ingestion under load, and one user on a laptop isn't load. Time limits are set per task (`fdi.workers.app`), so agent runs keep theirs. An agent run can wait behind an ingestion when both worker processes are busy. | `--profile split-workers` and drop the `worker` command override |
| **Milvus uses its built-in etcd and local disk.** The `etcd` container doesn't start, and Milvus no longer writes segments into MinIO. | It's Milvus's own `standalone_embed` layout. The data lives in a **separate** volume, `milvus-embedded`, so the external-etcd data in `F:/fdi-data/{etcd,milvus}` and MinIO is left alone. | Leave out the overlay |
| **A memory limit on every service.** Values are at or below `compose.prod.yml`, except where measured to need more. | A runaway container can no longer take over the Docker VM. | n/a |
| **Neo4j heap 384m, page cache 64m, limit 1 GiB.** | Unset, Neo4j sizes itself from the host's RAM: ~860 MiB for a 19 MB graph. It needs the 1 GiB because the healthcheck's `cypher-shell` is a second JVM in the same container; at 768m the check took 8 s against a 10 s timeout. The service goes away with #133. | n/a |
| **RabbitMQ: Erlang `+sbwt none`.** | Erlang's schedulers stop spinning while idle. | n/a |

### Milvus: built-in vs external etcd

The two layouts are two separate indexes. A Report ingested in one isn't in the other. Pick one, and after switching run `fdi-mirror replay` in the mode you switched to. It deletes the `index` (and `graph_load`) receipts and runs those stages again from the stored embeddings, with no Azure calls. `fdi-retrieval reindex` does **not** work for this: it sees the existing receipts as cache hits and writes nothing.

## Measured (2026-12-05, 5 Reports, idle)

| Container | Before | Laptop overlay | Limit |
|---|---|---|---|
| neo4j | 864 MiB (no limit) | 738 MiB | 1 GiB |
| worker (+ agent queue) | two containers | 570 MiB | 2.5 GiB |
| api | n/a | 275 MiB | 1.5 GiB |
| outbox-relay | 149 MiB | 236 MiB warm | 384 MiB |
| milvus (+ built-in etcd) | milvus + etcd containers | 223 MiB | 2 GiB |
| rabbitmq | n/a | 158 MiB | 512 MiB |
| minio | n/a | 110 MiB | 384 MiB |
| postgres | n/a | 35 MiB | 768 MiB |
| redis | n/a | 8 MiB | 128 MiB |
| **App total** | | **~2.4 GiB** | |
| obs-clickhouse | **1.22 GiB** | **156–257 MiB** | 1 GiB (was 2) |
| langfuse-web / worker | 674 / 451 MiB | 616 / 409 MiB | 1 GiB each |
| obs-postgres / minio / redis | 69 / 103 / 18 MiB | 39 / 69 / 8 MiB | 384 / 384 / 128 MiB |
| **Obs total** | **~2.5 GiB** | **~1.3 GiB** | |

The ClickHouse change is in `llm-observability.md` under "ClickHouse sizing".

## WSL2 (Docker Desktop on Windows)

Docker Desktop's VM grows to the size WSL2 allows (9.6 GiB on this machine) and does not hand memory back by itself. Put this in `%UserProfile%\.wslconfig` and run `wsl --shutdown`:

```ini
[wsl2]
memory=8GB            # the VM's ceiling; the stack above fits with room for builds
swap=4GB
[experimental]
autoMemoryReclaim=gradual   # return freed page cache to Windows
sparseVhd=true              # shrink the virtual disk when files are deleted
```

## Not in this overlay

- **Langfuse sharing the app's Postgres, MinIO or Redis.** Rejected: it would save ~160 MiB, but two Compose projects can't wait on each other's services, and the app's MinIO is the CVE-accepted archived image (ADR-0001). Separate stores, per ADR-0024.
- **Removing Neo4j.** That's #133: the structure graph moves into Postgres.
