# The structure graph moves from Neo4j to Postgres: design spec

- **Date:** 2026-12-05
- **Decided with:** the project owner, 2026-12-05. They chose Postgres after a profile of the live Neo4j data. A graph engine comes back only when a concrete multi-hop need appears (§9).
- **ADR:** [ADR-0026](../../adr/0026-structure-graph-lives-in-postgres.md) (accepted).
- **Related:** SP-9 / SP-9b (graph build and Neo4j loader), RT-5 (graph retrieval), #59 (indexed, serialised loads), ADR-0006 (rebuildable projections).

## 1. Problem

Neo4j costs a whole service (a JVM, credentials, a volume, a healthcheck, a backup story) for a workload that a pair of Postgres tables serves. It also gives no transactional link to the rest of a Report's data.

### 1.1 What is in Neo4j today (measured on the dev stack, 2026-12-05)

| | Value |
|---|---|
| Reports | 5. These are all the real Reports; the other 36 `document` rows are `ping` test uploads with no pipeline runs. |
| Nodes / relationships | 32,085 / 70,283, of which about 22,061 nodes are unique (see §1.2) |
| Labels | Paragraph 22,354 · Section 5,835 · Table 2,065 · Figure 1,824 · Document 7 |
| Relationship types | `CONTAINS` 40,479 · `READING_ORDER` 29,804. There are no others. |
| Properties | `id`, `doc_id`, `type`, `label`. Paragraph `label` averages 158 chars (max 1,878). |
| Shape | A strict 2-level tree: Document → Section → {Paragraph, Table, Figure}. There are no nested sections (max `CONTAINS` depth 2) and no cross-Report edges. `READING_ORDER` is one chain of sections per Report, plus one chain of paragraphs inside each section (all 22,215 paragraph edges stay within one section). |
| Degree | p50 3, p99 23, max 1,873 (a Document node) |
| Store size | 19 MB of data, plus 514 MB of transaction logs |
| Neo4j container RAM, idle | 864 MiB |

### 1.2 The data is already wrong

The graph predates #59. No node has the `GraphNode` label, the `graph_node_id` constraint does not exist, and the only indexes are Neo4j's built-in lookup indexes. Two Reports were loaded twice by concurrent `graph_load` runs, the race the comment at `backend/src/fdi/pipeline/run.py:125-131` describes:
- `0287e264…` (TCS) is fully duplicated;
- `15a9bf23…` (RIL) is partly duplicated;
- in total, 10,024 ids appear twice.

`ensure_schema` (`backend/src/fdi/platform/graphstore.py:176`) only runs on the next `load`, and no load has happened since 2026-11-25. Every read therefore scans a whole label and returns duplicated children.

### 1.3 How the graph is used

The `GraphStore` protocol has five sync methods (`backend/src/fdi/pipeline/graphstore.py:19-30`). Every query looks at most one hop away:

| Method | Query shape | Callers |
|---|---|---|
| `load(nodes, edges)` | MERGE per label and per relationship type | `GraphLoadStage.run` (`pipeline/stages/graphload.py:79`) |
| `neighbors(node_id)` | 1 hop, both directions | `graphquery.neighbors` (`pipeline/graphquery.py:92`) → `POST /graph/neighbors` |
| `document_structure(doc_id)` | 5 one-hop queries; ordering done in Python by `order_reading_chain` (`core/graph.py:208`) | `graphquery.document_structure` (`graphquery.py:110`) → `GET /documents/{id}/graph/structure` and the agent tool `document_structure` (`pipeline/agent_tools.py:132`) |
| `reading_order(doc_id)` | 1 hop over the section chain | `graphquery.reading_order` (`graphquery.py:148`) → `GET /documents/{id}/graph/reading-order` |
| `delete_document(doc_id)` | `DETACH DELETE` by `doc_id` | `erase_report` (`pipeline/filings.py:126`), `fdi-graph repair` |

No query traverses a variable-length path, finds a shortest path or runs a graph algorithm. In `agent_tool_invocation` (5 runs, 2026-12-01..04), the agent's only graph tool, `document_structure`, was **called 0 times**.

### 1.4 A second defect this fixes

Every caller is `async`, but the protocol is sync. `graphquery.py:92/110/148`, `filings.py:126` and `graphload.py:79` call blocking Neo4j driver methods directly on the event loop, so a slow graph read stalls every other request in that API process.

## 2. Goals, non-goals, anti-goals

**Goals**
- **G1.** The five `GraphStore` operations are served from Postgres, with the same output shapes. The API views and the agent tool are unchanged.
- **G2.** Erasing a Report removes its graph **in the same transaction** as its `document` row.
- **G3.** Duplicate nodes cannot exist, by construction (a primary key, plus replace-on-load).
- **G4.** Neo4j is removed: compose (dev and prod), Settings, the `x-backend-env` allowlist, `.env.example`, the `neo4j` dependency, `fdi-graph`, the `neo4j` test marker and its tests, and the docs and runbooks.
- **G5.** Existing Reports get their graph back with **no OCR and no Azure**, rebuilt from the stored `graph` artifacts.
- **G6.** Graph calls stop blocking the event loop (§1.4).

**Non-goals**
- Changing what the graph contains (`build_graph` in `core/graph.py:66`) or the API and tool response shapes.
- Making the agent tool's result smaller. `document_structure` returns a whole Report's outline; that is a separate question (§11).
- Building any cross-Report or entity graph (see §9).

**Anti-goals**
- **A graph that can disagree with the document table.** Examples: graph rows for an erased Report, or a Report that is half-loaded after a crash.
- **A new service, extension or custom Postgres image.** The stock `postgres:18.4` image stays.

## 3. Approaches considered

| | Approach | Verdict |
|---|---|---|
| **A** | **Generic `graph_node` + `graph_edge` tables** that mirror `load(nodes, edges)` exactly. Ordering stays in `order_reading_chain`. | **Chosen** (§4.1) |
| B | One `graph_node` table with `parent_id` and `seq` (the chain flattened into a sort order at load time) | Rejected for now. It would be faster for `document_structure`, but it creates a second ordering authority next to `order_reading_chain`, makes `neighbors` synthesise edges, and needs a migration for the next edge type. Kept as an optimisation if measurements ever ask for it (§11). |
| C | Apache AGE on the same Postgres | Rejected for now. It needs a custom image, AGE only supports PG 18 from 1.7.0 (Jan 2026), and nothing needs Cypher. It is step 2 of the escalation ladder (§9). |
| D | Memgraph or FalkorDB as a drop-in | Rejected. RAM grows with the data, which is wrong for a laptop and for one-hop reads. They also carry BSL/SSPL licences. |
| E | Keep Neo4j and run `fdi-graph repair` | Rejected by the owner. It fixes §1.2 but keeps the service cost and §1.4. |

## 4. Design

### 4.1 Schema: migration `0039_structure_graph`

Head is `0038` (`backend/alembic/versions/0038_registry_promotion_evidence.py:20`), so this migration is `0039` with down-revision `0038`. Renumber if another branch merges a migration first.

```sql
CREATE TABLE graph_node (
    id      varchar(80)  PRIMARY KEY,           -- "{doc_id}:{bare_id}", e.g. "<uuid>:s12p3"
    doc_id  varchar(36)  NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    type    varchar(16)  NOT NULL
            CHECK (type IN ('document','section','paragraph','table','figure')),
    label   text         NOT NULL DEFAULT ''
);
CREATE INDEX ix_graph_node_doc_type ON graph_node (doc_id, type);

CREATE TABLE graph_edge (
    source_id varchar(80) NOT NULL REFERENCES graph_node(id) ON DELETE CASCADE,
    target_id varchar(80) NOT NULL REFERENCES graph_node(id) ON DELETE CASCADE,
    type      varchar(24) NOT NULL CHECK (type IN ('CONTAINS','READING_ORDER')),
    doc_id    varchar(36) NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    PRIMARY KEY (source_id, target_id, type)
);
CREATE INDEX ix_graph_edge_target ON graph_edge (target_id);       -- incoming neighbors
CREATE INDEX ix_graph_edge_doc_type ON graph_edge (doc_id, type);  -- per-Report chains
```

**Why these choices**
- **Mirror the protocol, not the tree.** `load` already receives a node list and an edge list (`graphload.py:72-79`), and `FakeGraphStore` stores exactly that (`pipeline/graphstore.py:33-46`). Storing the same shape means the Postgres store and the fake implement the same semantics, and `order_reading_chain` stays the only place reading order is decided (it is shared by both stores today).
- **Closed vocabularies stay closed.** The CHECK constraints replace `_cypher_label` / `_cypher_rel_type` (`platform/graphstore.py:50-77`). Injection is no longer a risk because values are bound parameters. But an unknown type still fails loudly, the same rule the allowlist enforced ("`build_graph`'s type vocabulary changed without this module being updated").
- **`doc_id` on the edge** makes per-Report chain reads a single index range, without a join to `graph_node`.
- **`ON DELETE CASCADE` from `document`** delivers G2. `erase_report` already deletes the `document` row inside the caller's transaction (`filings.py:129`), and Observations already rely on the same cascade (`filings.py:133-138`).
- **The primary key on `id`** delivers G3 together with replace-on-load (§4.2). The pre-#59 duplicate class cannot recur.
- **Sizing `id` at varchar(80):** a 36-char uuid, ':' and a bare id such as `s1234p567`, `t89` or `f12`, with headroom.

### 4.2 `PostgresGraphStore` (in `fdi.platform`)

The new module `backend/src/fdi/platform/graphstore.py` replaces `Neo4jGraphStore` in place. It is a platform module, so it does I/O, imports `fdi.core.graph` for ordering, and does **not** import `fdi.pipeline` (the `fdi-layers` contract, `backend/.importlinter:19-33`). It satisfies the protocol structurally, as `Neo4jGraphStore` does today.

**The protocol becomes async (G6).** Every caller is already an `async def` (§1.3), so changing them is mechanical: `await` at five call sites, plus `FakeGraphStore`'s methods become `async`.

```python
class GraphStore(Protocol):
    async def load(self, nodes, edges) -> dict[str, object]: ...
    async def neighbors(self, node_id: str) -> list[dict[str, object]]: ...
    async def document_structure(self, doc_id: str) -> dict[str, object]: ...
    async def reading_order(self, doc_id: str) -> list[dict[str, object]]: ...
    async def delete_document(self, doc_id: str) -> None: ...
```

**It owns an `async_sessionmaker`.** Stages get no database session (`StageContext`, `pipeline/stage.py:18-28`), so the store opens its own short transaction per call. It is built from the existing engine wiring: `api/app.py:98` and `workers/composition.py:66` construct it beside the Milvus store.

**The driver is asyncpg** through SQLAlchemy, like all application data (`pyproject.toml:11-12`). psycopg stays the checkpointer's driver only (ADR-0009). The store lives in `platform`, so the `pipeline-no-asyncpg` contract (`.importlinter:100`) is respected.

**What each method does**
- **`load`: replace, in one transaction.** It deletes the Report's nodes (edges go by cascade), then bulk-inserts the nodes and the edges. Every node in one call carries the same `doc_id`, which `GraphLoadStage` sets (`graphload.py:34-40`). It is idempotent, and a crash leaves either the old graph or the new one, never a mix.
  - **Edges whose endpoint is not among the nodes are dropped, counted and logged** (`graph.dangling_edges`), not inserted. Neo4j's `MATCH … MATCH … MERGE` silently produced nothing for such an edge (`platform/graphstore.py:94-108`), so this keeps that behaviour and makes it visible.
  - The receipt keeps its shape: `{"loaded_nodes", "loaded_edges"}`. `loaded_edges` counts the edges actually inserted.
- **`neighbors`:** one `UNION ALL` over `graph_edge` (source = id → out, target = id → in), joined to `graph_node`. The row shape is unchanged (`platform/graphstore.py:238-266`).
- **`document_structure`:** the same five reads as today, each one index range on `(doc_id, type)`:
  - document;
  - sections and the section `READING_ORDER` edges;
  - section → paragraph `CONTAINS` edges and the paragraph `READING_ORDER` edges;
  - tables and figures through `CONTAINS`.

  The result is assembled with `order_reading_chain` and `numeric_id_sort_key`, exactly as `_document_structure_tx` and `_grouped_members` do (`platform/graphstore.py:289-361`). The Python assembly moves across unchanged.
- **`reading_order`:** sections and section chain edges, then `order_reading_chain`.
- **`delete_document`:** `DELETE FROM graph_node WHERE doc_id = :d`. It is kept for reloads. `erase_report` no longer calls it, because the cascade covers erasure (G2). The `graph_store` parameter leaves `erase_report`.

**It is always configured.** Postgres is mandatory, so `from_settings` never returns `None`. Several things then go away:
- the 503 "graph retrieval is not configured" branch (`api/routes.py:1090-1099`);
- the "graph_store not configured" skip receipt in `GraphLoadStage` (`graphload.py:55-68`);
- the `GraphStore | None` optionals at `api/deps.py:167-168`, `pipeline/agent_tools.py:48` and `pipeline/agent_runs.py:204`.

Tests keep injecting `FakeGraphStore`.

### 4.3 Reloading existing Reports (G5)

- **`GraphLoadStage.version`: 2 → 3** (`graphload.py:53`). Artifact keys include the stage version (`run.py:123`), so every Report's receipt misses and its next `graph_load` really writes. This follows the RT-5 precedent in the stage docstring (`graphload.py:18-20`).
- **A new `fdi-graph backfill [--dry-run]` replaces `setup` and `repair`** (`workers/graph_cli.py`). It publishes `graph_load` for every Report with a completed `graph` run, using the same pattern `graph_cli._repair` and `mirror_cli._replay` already use (`graph_cli.py:61-102`, `mirror_cli.py:98`). The version bump makes the receipt deletion unnecessary. The input is the stored `graph` artifact, so there is no OCR and no Azure. For 5 Reports this takes seconds.
- **`fdi-mirror replay` stops replaying `graph_load`.** `SIDE_EFFECT_STAGES` becomes `("index",)` (`mirror_cli.py:57`). The graph now travels inside the Postgres dump that deploy day already restores (`docs/operations/deploy-day-runbook.md`). Update the module docstring and `tests/integration/test_mirror_cli.py:218` to match.

### 4.4 Removing Neo4j (G4)

| Where | Change |
|---|---|
| `docker/compose.yml` | Remove the `neo4j` service, the `FDI_NEO4J_*` lines in `x-backend-env` and the `neo4jdata` volume |
| `docker/compose.prod.yml:198-208,246` | Remove the `neo4j` service and volume |
| `backend/src/fdi/platform/config.py:179-188` | Remove `neo4j_uri`, `neo4j_user`, `neo4j_password` and update the comment block. The config validator and `tests/unit/test_config.py` follow. |
| `.env.example:103-110` | Remove the Neo4j block |
| `backend/pyproject.toml` | Remove `neo4j>=5.26` (line 27) and the `neo4j` marker (line 129). Repoint the `fdi-graph` script comment (line 85). Run `uv lock`. |
| `backend/src/fdi/platform/graphstore.py` | Replace with `PostgresGraphStore` |
| `backend/src/fdi/workers/graph_cli.py` | `backfill` only (§4.3) |
| Tests | Delete `tests/neo4j/` and `tests/unit/test_neo4j_graphstore*.py`. Rewrite `tests/unit/test_optional_backends.py::test_graph_load_without_neo4j_reports_a_skip_instead_of_raising`. Add the tests in §6. |
| Docstrings and messages | `api/routes.py:559,1096`, `pipeline/filings.py:117-122`, `pipeline/llm_eval.py:44`, `pipeline/run.py:129` (keep the history, reword it) |
| Docs | `README.md` (the service loop at line 14 and the profile table at line 45, which is already stale: it lists a `graph` profile that compose no longer has), `docs/architecture/{pipeline-end-to-end,retrieval-roadmap,ingestion-roadmap}.md`, `docs/operations/deploy-day-runbook.md`, and a pointer in `docs/architecture/2026-11-21-agent-system-design.md:60` |

`CONTEXT.md` needs no glossary change: "Report", "Evidence" and the rest are unaffected.

## 5. Scale

At today's density a Report adds about 4.4k nodes and roughly 10k edges (an estimate, after removing duplicates).

| Corpus | Nodes | Edges | Approx. table + index size |
|---|---|---|---|
| 5 Reports (now) | 22k | ~50k | < 20 MB |
| 2,500 Reports (500 companies × 5 years) | ~11M | ~25M | ~6 GB |
| 50,000 Reports (all listed Indian companies × 10 years) | ~220M | ~500M | ~110 GB |

Every read is scoped to one Report, so a read touches 4–6k rows through `(doc_id, type)` whatever the corpus size. Load and delete are per Report as well. Mitigations are listed but **not built now**:
- **Hash-partition both tables on `doc_id`,** once deletes or vacuum show up in measurements (in the tens-of-millions-of-rows range).
- **Stop storing the full paragraph text in `label`.** The text already lives in the `ast` artifact. Keep a prefix, or none, if size matters at the 50k scale.

## 6. Testing

- **Contract parity.** One parametrised suite runs the five operations against `FakeGraphStore` and `PostgresGraphStore` on the same fixture graph and asserts identical output. The fixture is built by `build_graph` from a small AST, with deliberately out-of-lexical-order ids (`s10` vs `s2`) so ordering is really exercised.
- **Integration (real Postgres, existing Docker fixtures):**
  - replace-on-load: loading the same Report twice leaves the same row counts, and no duplicates are possible;
  - a dangling edge is dropped and counted;
  - erasing the `document` row cascades the graph away inside the caller's transaction;
  - an unknown node or edge type is rejected (CHECK);
  - two different Reports with the same bare ids do not collide (the successor of `test_real_load_two_documents_do_not_collide`).
- **Stage:** `GraphLoadStage` v3 writes through an injected store; the "not configured" branch is gone.
- **CLI:** `fdi-graph backfill --dry-run` lists every Report with a completed `graph` run. A real run dispatches `graph_load` (same harness as `test_mirror_cli.py`).
- **API and agent tool:** the existing graph route tests and `tests/integration/test_agent_tools.py` pass unchanged apart from the async fake.
- **Gates:** `lint-imports` (no `platform → pipeline` import), ruff, mypy, the frontend OpenAPI snapshot check (the API schema must not change; confirm with the snapshot drift check).

## 7. Rollout

1. Merge. Deploy runs `alembic upgrade head` (the `migrate` service), which creates the empty tables.
2. Run `fdi-graph backfill` in a worker container. Check that per-Report node counts match the `graph` artifacts' receipts.
3. Neo4j is gone from compose, so its container simply stops existing. **The Neo4j data directory (`${COMPOSE_DATA_ROOT}/neo4j`) is left on disk** for one release, then deleted by hand. The runbook says so.

**Rollback:** revert the PR (Neo4j comes back with its old, still-present volume) and `alembic downgrade 0038` (drops the two tables). Nothing else depends on the new tables, and no data is lost either way: the graph is a projection of the `graph` artifacts.

## 8. Implementation order (one PR)

1. Migration `0039` and ORM models.
2. Make the protocol async, update `FakeGraphStore` and the five call sites.
3. `PostgresGraphStore` with the parity and integration tests.
4. Wiring in `api/app.py` and `workers/composition.py`; remove the optional/503 paths.
5. `GraphLoadStage` v3, `fdi-graph backfill`, and the `fdi-mirror` change.
6. Remove Neo4j from compose, Settings, env, dependencies, tests and docs.
7. ADR-0026 accepted; update the docs.

## 9. When a graph engine comes back: the escalation ladder

Postgres stays the **source of truth** for anything graph-shaped. A future need climbs this ladder one rung at a time, and only on a measured or concrete requirement:

1. **Recursive queries in Postgres** (`WITH RECURSIVE`) over new entity tables. This covers ownership chains (subsidiary → parent, a few levels), shared directors and key management, related-party links and auditor networks at about 1M entities and a few million edges, for 2–4 hops.
2. **Apache AGE on the same Postgres** when Cypher's expressiveness is wanted for variable-length patterns. It costs a custom image with a pinned AGE build, and the data stays in the same database.
3. **A dedicated engine (Memgraph or Neo4j) as a read-only projection rebuilt from Postgres,** in the ADR-0006 style: rebuildable, never written to directly, droppable without data loss. This is justified only by graph algorithms (centrality, community detection, GraphRAG-style summarisation) or deep traversal under latency targets that rungs 1–2 miss.

Each rung is its own ADR that supersedes or extends ADR-0026.

## 10. Acceptance criteria

- The stack boots with no `neo4j` service. `grep -ri neo4j` finds nothing in `backend/src`, `docker/`, `.env.example`, `pyproject.toml` or the runbooks, except historical notes in ADRs and specs.
- On the dev corpus, after `fdi-graph backfill`, `GET /documents/{id}/graph/structure` returns the same sections, paragraphs, tables and figures, in the same order, as the de-duplicated Neo4j data did for the 5 Reports. This is checked by a one-off comparison script run before Neo4j is removed, and its output goes in the PR description.
- Erasing a Report leaves no `graph_node` or `graph_edge` rows for it.
- `lint-imports`, ruff, mypy, unit and integration suites are green, and the OpenAPI snapshot is unchanged.

## 11. Open questions — decided 2026-12-05 (owner took every default)

As built, three details differ from §4: `graph_node.label` is nullable (a missing label stays `None`, as in the fake store); the reads are two index ranges per Report (its nodes, its edges) rather than five queries; and `AgentContext` / `RuntimeDeps` / `JobServices` keep `graph_store` optional (16 test sites pass `None`; production always wires one). `FDI_NEO4J_*` are tolerated as retired variables so existing `.env` files keep booting. `fdi-graph backfill` also takes `--force`.

The questions, with the decisions taken:

1. **Keep `POST /graph/neighbors` and `GET …/graph/reading-order`?** Only the API exposes them, and only for debugging; the agent uses `document_structure` alone. *Default: keep (parity, cheap).*
2. **When should the Neo4j data directory be deleted?** *Default: one release after merge, by hand, per the runbook.*
3. **`document_structure` returns a whole Report's outline** (thousands of paragraph labels) to the agent. Do we cap or summarise it? *Default: out of scope here; open a separate issue if wanted.*
4. **Should `parent_id`/`seq` be denormalised** (Approach B) for speed? *Default: no, until a measurement shows `document_structure` is slow.*
