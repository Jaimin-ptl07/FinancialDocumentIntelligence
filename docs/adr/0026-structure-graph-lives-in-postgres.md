---
status: accepted
---

# The structure graph lives in Postgres; a graph engine returns only for a concrete multi-hop need

Each Report's structure graph is Document → Section → {Paragraph, Table, Figure}, with `CONTAINS` and `READING_ORDER` edges. It is built by `build_graph` (SP-9) and has been projected into Neo4j by `GraphLoadStage` (SP-9b, RT-5). A profile of the live data on 2026-12-05 found:
- a strict 2-level tree with no cross-Report edges;
- 32,085 nodes and 70,283 relationships for 5 Reports, in a 19 MB store, on a container using 864 MiB of RAM;
- only one-hop queries in the five `GraphStore` operations;
- zero calls of the agent's `document_structure` tool in recorded runs.

The data was also wrong. It predates #59, so it has no id constraint, and 10,024 node ids appear twice from concurrent loads. Every caller is async while the store is sync, so graph reads blocked the event loop. Spec: `docs/superpowers/specs/2026-12-05-graph-to-postgres-design.md`.

## Decisions

- **The graph is stored in two Postgres tables, `graph_node` and `graph_edge`,** which mirror `GraphStore.load(nodes, edges)` exactly (migration `0039_structure_graph`).
  - `graph_node.id` (`{doc_id}:{bare_id}`) is the primary key. Combined with replace-on-load, duplicate nodes cannot exist.
  - Node and edge types are closed by CHECK constraints. They replace the Cypher label allowlist, and an unknown type still fails loudly.
  - Both tables reference `document(id) ON DELETE CASCADE`. Erasing a Report removes its graph in the same transaction as its row.
- **Reading order stays in `fdi.core.graph.order_reading_chain`.** It is not flattened into a stored sort order, so the fake store and the Postgres store share one ordering authority.
- **The `GraphStore` protocol becomes async.** `PostgresGraphStore` lives in `fdi.platform`, uses asyncpg like all application data, and owns a session factory, because stages have no session. The production wiring (API and workers) always supplies one. The agent and job context objects keep `graph_store` optional, so tests that never touch the graph need no store and the agent tool still reports "not configured" cleanly.
- **A missing label stays `None`.** `graph_node.label` is nullable rather than `NOT NULL DEFAULT ''`, so the Postgres store returns exactly what the fake store and Neo4j did.
- **Existing `.env` files keep booting.** `FDI_NEO4J_*` are listed as retired variables, which the unknown-`FDI_` check ignores; a typo of a live variable still fails.
- **Existing Reports are reloaded from their stored `graph` artifacts:** a `graph_load` version bump plus `fdi-graph backfill`. There is no OCR and no Azure.
- **Neo4j is removed:** compose (dev and prod), Settings, the env allowlist, the `neo4j` dependency and test marker, and `fdi-graph setup/repair`. `fdi-mirror replay` no longer replays `graph_load`, because the graph travels in the Postgres dump.
- **Postgres stays the source of truth for anything graph-shaped.** A future need climbs this ladder one rung at a time, each rung on a concrete requirement and with its own ADR:
  1. Recursive queries (`WITH RECURSIVE`) over Postgres tables. These cover entity graphs such as ownership chains, shared directors, related parties and auditors, at about a million entities and 2–4 hops.
  2. Apache AGE on the same database, when Cypher's variable-length patterns are worth a custom image.
  3. A dedicated engine (Memgraph or Neo4j) as a read-only projection rebuilt from Postgres, in the style of ADR-0006: droppable without data loss. It is justified only by graph algorithms or deep traversal under latency targets the first two rungs miss.

## Considered options

- **Generic node and edge tables in Postgres** (chosen). They are the same shape as the protocol and the fake, need no new service, are transactional with the document, and get indexed reads.
- **A single node table with `parent_id` and `seq`.** It would be faster for `document_structure`, but it adds a second ordering authority and needs a migration for every new edge type. It stays available as an optimisation if a measurement asks for it.
- **Apache AGE now.** It needs a custom Postgres image, its PG 18 support is recent (1.7.0, January 2026), and nothing needs Cypher today.
- **Memgraph or FalkorDB.** Their RAM grows with the data, which is wrong for a laptop and for one-hop reads, and they carry BSL/SSPL licences.
- **Keep Neo4j and repair it** (`fdi-graph repair`). That fixes the duplicates but keeps the service cost and the blocking reads.

## Consequences

- One service fewer in dev and prod, and about 0.9 GB of RAM back on a laptop.
- The graph is backed up, restored and mirrored with Postgres. Deploy day no longer rebuilds it.
- At about 50,000 Reports the two tables reach roughly 220M and 500M rows (about 110 GB). Reads stay per Report and indexed. Partitioning on `doc_id`, and dropping full paragraph text from `label`, are the planned mitigations when measurements call for them.
- This supersedes the Neo4j choice of SP-9b. It is consistent with the agent system design's "Neo4j: optional — introduce when graph traversal has a concrete use case".
