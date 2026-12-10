"""The structure graph lives in Postgres (#133, ADR-0026; spec
docs/superpowers/specs/2026-12-05-graph-to-postgres-design.md sec 4.1)

`graph_node` and `graph_edge` replace Neo4j as the store behind the
`GraphStore` protocol. They mirror `load(nodes, edges)` exactly: ordering stays
in `fdi.modules.documents.domain.graph.order_reading_chain`. Both reference `document(id) ON DELETE
CASCADE`, so erasing a Report removes its graph in the same transaction, and
`graph_node.id` (namespaced `{doc_id}:{bare_id}`) is the primary key, so the
pre-#59 duplicate class cannot recur. Node and edge types are closed
vocabularies (CHECK), replacing the old Cypher label allowlist.

The tables start empty: `fdi-graph backfill` reloads every Report from its
stored `graph` artifact (GraphLoadStage v3). Downgrade drops both tables; the
graph is a projection of those artifacts, so nothing is lost.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "graph_node",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column(
            "doc_id", sa.String(36),
            sa.ForeignKey("document.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "type IN ('document','section','paragraph','table','figure')",
            name="ck_graph_node_type",
        ),
    )
    op.create_index("ix_graph_node_doc_type", "graph_node", ["doc_id", "type"])

    op.create_table(
        "graph_edge",
        sa.Column(
            "source_id", sa.String(80),
            sa.ForeignKey("graph_node.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "target_id", sa.String(80),
            sa.ForeignKey("graph_node.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("type", sa.String(24), nullable=False),
        sa.Column(
            "doc_id", sa.String(36),
            sa.ForeignKey("document.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.PrimaryKeyConstraint("source_id", "target_id", "type", name="pk_graph_edge"),
        sa.CheckConstraint("type IN ('CONTAINS','READING_ORDER')", name="ck_graph_edge_type"),
    )
    op.create_index("ix_graph_edge_target", "graph_edge", ["target_id"])
    op.create_index("ix_graph_edge_doc_type", "graph_edge", ["doc_id", "type"])


def downgrade() -> None:
    op.drop_table("graph_edge")
    op.drop_table("graph_node")
