"""Identity's ORM models: the Invitee account and its refresh-token sessions (ADR-0002)."""

from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from fdi.infrastructure.db.base import Base


class AppUser(Base):
    """An Invitee's account (ADR-0002). `app_user`, not `user`: USER is a
    reserved word in PostgreSQL, and quoting it forever to keep a prettier
    name buys nothing. There is no self-signup and no role column yet --
    accounts exist only because an admin CLI created them, and roles are the
    product path ADR-0002 deliberately defers.

    `password_hash` is an argon2id string (fdi.core.security); it is
    never the password, and no view ever serialises this row."""

    __tablename__ = "app_user"
    __table_args__ = (UniqueConstraint("email", name="uq_app_user_email"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # RFC 5321's forward-mailbox ceiling (64 local + @ + 255 domain), not
    # the folklore 254, so no legal address is rejected by the column.
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(nullable=False, server_default=true())
    # UX7 (migration 0027, ADR-0018): an admin sees every Invitee's Audit
    # events; everyone else sees only their own. Granted only by
    # `fdi-admin grant-admin`, like accounts themselves.
    is_admin: Mapped[bool] = mapped_column(nullable=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RefreshToken(Base):
    """One live refresh-token session row (ADR-0002).

    The cookie carries the raw token; this row stores only its SHA-256.
    Rotation is `revoked_at IS NULL -> revoked_at = now()` plus a fresh row,
    so replaying a rotated-or-logged-out token finds `revoked_at` set and
    fails. Rows are per-LOGIN, not per-user: the same Invitee may hold
    several concurrent sessions (laptop + phone), each dying independently."""

    __tablename__ = "refresh_token"
    # A unique INDEX, as migration 0010 created it -- not a unique constraint.
    __table_args__ = (Index("uq_refresh_token_hash", "token_hash", unique=True),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("app_user.id"), index=True, nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
