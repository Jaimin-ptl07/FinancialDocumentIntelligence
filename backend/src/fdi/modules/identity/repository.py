"""Identity's persistence: app_user and refresh_token."""

import uuid
from datetime import datetime

import sqlalchemy
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.identity.models import AppUser, RefreshToken


async def is_admin(session: AsyncSession, user_id: str) -> bool:
    """True when `user_id` is an account with `app_user.is_admin` set (the
    flag only: unlike the `AdminUserDep` gate it does not check `active`).
    Other modules' authorization checks read it here, never the ORM row."""
    user = await session.get(AppUser, user_id)
    return user is not None and user.is_admin


class UserRepository:
    """app_user + refresh_token persistence (ADR-0002). The caller owns the
    transaction -- commit is theirs, not ours.

    Emails are normalised (strip + lowercase) HERE, at the only write and read
    edges, so an Invitee created as ``Mentor@Example.ORG`` logs in as
    ``mentor@example.org`` and the unique constraint is on the canonical form.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    @staticmethod
    def _canonical(email: str) -> str:
        return email.strip().lower()

    async def create(self, *, email: str, password_hash: str, active: bool = True) -> AppUser:
        user = AppUser(
            id=str(uuid.uuid4()),
            email=self._canonical(email),
            password_hash=password_hash,
            active=active,
        )
        self._s.add(user)
        await self._s.flush()
        return user

    async def get_by_email(self, email: str) -> AppUser | None:
        stmt = select(AppUser).where(AppUser.email == self._canonical(email))
        return (await self._s.execute(stmt)).scalar_one_or_none()

    async def get(self, user_id: str) -> AppUser | None:
        return await self._s.get(AppUser, user_id)

    async def set_active(self, user_id: str, *, active: bool) -> AppUser | None:
        user = await self._s.get(AppUser, user_id)
        if user is None:
            return None
        user.active = active
        await self._s.flush()
        return user

    async def set_admin(self, user_id: str, *, admin: bool) -> AppUser | None:
        """Grant or revoke the Audit log's admin view (ADR-0018)."""
        user = await self._s.get(AppUser, user_id)
        if user is None:
            return None
        user.is_admin = admin
        await self._s.flush()
        return user

    async def list(self) -> list[AppUser]:
        stmt = select(AppUser).order_by(AppUser.created_at)
        return list((await self._s.execute(stmt)).scalars().all())

    async def store_refresh_token(
        self, *, user_id: str, token_hash: str, expires_at: datetime
    ) -> None:
        self._s.add(
            RefreshToken(
                id=str(uuid.uuid4()),
                user_id=user_id,
                token_hash=token_hash,
                expires_at=expires_at,
            )
        )
        await self._s.flush()

    async def purge_expired_refresh_tokens(self, *, now: datetime) -> int:
        """Delete rows whose TTL has passed, returning the count.

        Refresh rows are never touched again after revocation, so nothing else
        ever removes them -- without this, every login leaks one row forever.
        Called opportunistically by each session issue (login + refresh),
        which bounds the table at ~one TTL's worth of live sessions with no
        cron to forget. Revoked-but-unexpired rows are deliberately kept: the
        burn-on-refuse path in the refresh route still needs to distinguish
        "revoked" from "unknown" until the TTL would have ended them anyway.
        """
        result = await self._s.execute(
            sqlalchemy.delete(RefreshToken).where(RefreshToken.expires_at < now)
        )
        # CursorResult.rowcount is typed only on the sync flavor; asyncpg's
        # driver-level result reaches us as Result. The count is advisory (it
        # feeds nothing but logs/debug), so the runtime attribute is fine and
        # getattr keeps mypy --strict honest about it.
        return int(getattr(result, "rowcount", 0))

    async def find_refresh_token(self, token_hash: str) -> RefreshToken | None:
        return (
            await self._s.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
        ).scalar_one_or_none()

    async def revoke_refresh_token(self, token_id: str) -> None:
        token = await self._s.get(RefreshToken, token_id)
        assert token is not None
        token.revoked_at = func.now()
        await self._s.flush()
