"""Retrieval's ORM models: a Report's structure graph (migration 0039, ADR-0026),
the tables behind `PostgresGraphStore` (`infrastructure/postgres_graph.py`). Neo4j
held this graph before; it is now two indexed tables per Report, deleted with the
Report by `ON DELETE CASCADE`."""

from sqlalchemy import CheckConstraint, ForeignKey, Index, PrimaryKeyConstraint, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class GraphNodeRow(Base):
    """One node of a Report's structure graph (migration 0039, ADR-0026).
    `id` is namespaced `{doc_id}:{bare_id}` by GraphLoadStage."""

    __tablename__ = "graph_node"
    __table_args__ = (
        CheckConstraint(
            "type IN ('document','section','paragraph','table','figure')",
            name="ck_graph_node_type",
        ),
        Index("ix_graph_node_doc_type", "doc_id", "type"),
    )

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str | None] = mapped_column(Text, nullable=True)


class GraphEdgeRow(Base):
    """One edge of a Report's structure graph. Both endpoints are nodes of the
    same Report; `doc_id` is carried so per-Report chain reads need no join."""

    __tablename__ = "graph_edge"
    __table_args__ = (
        PrimaryKeyConstraint("source_id", "target_id", "type", name="pk_graph_edge"),
        CheckConstraint("type IN ('CONTAINS','READING_ORDER')", name="ck_graph_edge_type"),
        Index("ix_graph_edge_target", "target_id"),
        Index("ix_graph_edge_doc_type", "doc_id", "type"),
    )

    source_id: Mapped[str] = mapped_column(
        String(80), ForeignKey("graph_node.id", ondelete="CASCADE"), nullable=False
    )
    target_id: Mapped[str] = mapped_column(
        String(80), ForeignKey("graph_node.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    doc_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("document.id", ondelete="CASCADE"), nullable=False
    )
