"""Companies' ORM models: the Company registry (`company`, its hand-entered
identifiers and manual-change log), the Invitee's Report link/coverage changes
(`report_link_change`), and Workspaces (an Invitee's set of Companies).
Timestamps are server-side: the DB clock is the single source of truth."""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class Company(Base):
    """A Company, identified by its CIN (ADR-0003). One CIN, one Company."""

    __tablename__ = "company"
    __table_args__ = (UniqueConstraint("cin", name="uq_company_cin"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    cin: Mapped[str] = mapped_column(String(21), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Free text an Invitee enters (UX2, #83, migration 0029); never identity.
    sector: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ReportLinkChange(Base):
    """One Invitee's confirm or correction of a Report's Company or Fiscal
    year -- who and when (S2.3). Append only; goes with its Report."""

    __tablename__ = "report_link_change"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    doc_id: Mapped[str] = mapped_column(
        ForeignKey("document.id", ondelete="CASCADE"), nullable=False, index=True
    )
    invitee_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    # clock_timestamp(): two changes in one transaction keep their order.
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class CompanyIdentifier(Base):
    """A hand-entered name or code a Company is known by (S2.4): an NSE
    symbol, BSE code, ISIN or alias. `key` is what makes two identifiers of a
    kind the same (`fdi.modules.companies.domain.names.identifier_key`), so "RIL" and
    "r.i.l" cannot both be aliases; it is unique per kind across all
    Companies -- one ticker, one Company."""

    __tablename__ = "company_identifier"
    __table_args__ = (
        UniqueConstraint("kind", "key", name="uq_company_identifier_kind_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    company_id: Mapped[str] = mapped_column(
        ForeignKey("company.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class CompanyChange(Base):
    """One manual change to a Company -- who made it and when (S2.4). Append
    only: a removed identifier's row is gone, its removal stays here -- and a
    Company with a history cannot be deleted out from under it (RESTRICT)."""

    __tablename__ = "company_change"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    company_id: Mapped[str] = mapped_column(
        ForeignKey("company.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    invitee_id: Mapped[str] = mapped_column(ForeignKey("app_user.id"), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    # clock_timestamp(), not now(): two changes in one transaction still
    # get distinct, ordered times.
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class Workspace(Base):
    """An Invitee's working set of Companies (S2.5): a focus list, never an
    access boundary (#16). Owned by one Invitee and visible only to them;
    nothing reads it to decide who may see a Company or Report."""

    __tablename__ = "workspace"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WorkspaceCompany(Base):
    """One Company in one Workspace. Both foreign keys cascade: deleting the
    Workspace or the Company removes the membership, never the other side."""

    __tablename__ = "workspace_company"

    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspace.id", ondelete="CASCADE"), primary_key=True
    )
    company_id: Mapped[str] = mapped_column(
        ForeignKey("company.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
