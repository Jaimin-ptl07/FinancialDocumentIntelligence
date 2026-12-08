"""LlmRegistryRepository (registry R1, #117) against real PostgreSQL: the
one-live / one-draft invariants live in the database, and `make_live` retires
the previous live row and records who approved it."""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.identity.repository import UserRepository
from fdi.platform.db.llm_registry_repository import (
    DraftConflict,
    InvalidTransition,
    LlmRegistryRepository,
)
from fdi.platform.db.models import PromptVersionRow
from fdi.shared.llm.call import prompt_hash

pytestmark = pytest.mark.integration

PRICES = (Decimal("2.0000"), Decimal("8.0000"))


@pytest.fixture
def session_factory(migrated_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_session_factory(migrated_engine)


async def _user(session: AsyncSession) -> str:
    user = await UserRepository(session).create(
        email=f"reg-{uuid.uuid4().hex}@example.test", password_hash="x"
    )
    return user.id


def _row(name: str, version: int, status: str) -> PromptVersionRow:
    return PromptVersionRow(
        id=str(uuid.uuid4()), prompt_name=name, version=version, text="t",
        hash=prompt_hash("t"), status=status, origin="seed",
    )


async def test_one_live_one_draft_per_name(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    name = f"p-{uuid.uuid4().hex[:8]}"
    async with session_factory() as s:
        s.add_all([_row(name, 1, "retired"), _row(name, 2, "retired"), _row(name, 3, "live")])
        await s.commit()  # two retired rows are fine
    async with session_factory() as s:
        s.add(_row(name, 4, "live"))
        with pytest.raises(IntegrityError):
            await s.commit()
    async with session_factory() as s:
        s.add_all([_row(name, 4, "draft")])
        await s.commit()
        s.add(_row(name, 5, "draft"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_make_live_retires_previous_and_records_approver(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    name = f"p-{uuid.uuid4().hex[:8]}"
    eval_run = str(uuid.uuid4())
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        user = await _user(s)
        first = await repo.seed_live_prompt(name, 0, "v0 text", code_revision="abc")
        assert (first.version, first.status, first.origin) == (0, "live", "seed")
        assert first.hash == prompt_hash("v0 text")
        draft = await repo.create_prompt_draft(
            name, "new text", origin="screen", user_id=user, note="why"
        )
        assert (draft.version, draft.status) == (1, "draft")
        await repo.make_live("prompt", draft.id, user_id=user, eval_run_id=eval_run)
        await s.commit()

    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        live = (await repo.live_prompts())[name]
        assert live.version == 1 and live.text == "new text"
        assert live.approved_by == user and live.approved_at is not None
        assert live.eval_run_id == eval_run
        history = await repo.prompt_history(name)
        assert [(r.version, r.status) for r in history] == [(1, "live"), (0, "retired")]
        assert await repo.draft_prompt(name) is None


async def test_draft_same_origin_replaces_in_place_other_origin_conflicts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    name = f"p-{uuid.uuid4().hex[:8]}"
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        user = await _user(s)
        await repo.seed_live_prompt(name, 2, "live", code_revision=None)
        d1 = await repo.create_prompt_draft(name, "a", origin="screen", user_id=user, note=None)
        d1_updated = d1.updated_at
        d2 = await repo.create_prompt_draft(name, "b", origin="screen", user_id=user, note="n")
        assert d2.id == d1.id and d2.version == 3 and d2.text == "b"
        assert d2.hash == prompt_hash("b") and d2.note == "n"
        assert d2.updated_at > d1_updated
        with pytest.raises(DraftConflict):
            await repo.create_prompt_draft(
                name, "c", origin="code", user_id=None, note=None, code_revision="r1"
            )
        await repo.discard_draft("prompt", d2.id)
        assert await repo.draft_prompt(name) is None
        d3 = await repo.create_prompt_draft(
            name, "c", origin="code", user_id=None, note=None, code_revision="r1"
        )
        assert d3.version == 4 and d3.code_revision == "r1"  # v3 is never reused
        history = await repo.prompt_history(name)
        assert [(r.version, r.status) for r in history] == [
            (4, "draft"), (3, "discarded"), (2, "live")]
        assert (await repo.live_prompts())[name].version == 2


async def test_only_seeding_writes_seed_rows(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Task 5.0 (7): `origin="seed"` is what `seed_live_*` write -- a draft
    claiming it would pass for the deploy's own seeding."""
    name, op = f"p-{uuid.uuid4().hex[:8]}", f"op-{uuid.uuid4().hex[:8]}"
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        with pytest.raises(ValueError, match="seed"):
            await repo.create_prompt_draft(name, "t", origin="seed", user_id=None, note=None)
        with pytest.raises(ValueError, match="seed"):
            await repo.create_model_draft(
                op, deployment="d", model="m", temperature=0.0,
                prices=(Decimal("1"), Decimal("2")), user_id=None, note=None, origin="seed")
        assert await repo.draft_prompt(name) is None
        assert await repo.draft_model(op) is None
        await s.rollback()


async def test_model_config_lifecycle(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    op = f"op-{uuid.uuid4().hex[:8]}"
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        user = await _user(s)
        v1 = await repo.seed_live_model(
            op, 1, deployment="gpt-a", model="gpt-4.1", temperature=0.0, prices=PRICES
        )
        assert v1.status == "live" and v1.input_usd_per_mtok == Decimal("2.0000")
        draft = await repo.create_model_draft(
            op, deployment="gpt-b", model="gpt-5", temperature=0.2, prices=(None, None),
            user_id=user, note=None,
        )
        assert draft.version == 2 and draft.input_usd_per_mtok is None
        again = await repo.create_model_draft(
            op, deployment="gpt-c", model="gpt-5", temperature=0.2, prices=PRICES,
            user_id=user, note="n",
        )
        assert again.id == draft.id and again.deployment == "gpt-c"
        await repo.make_live("model", again.id, user_id=user, eval_run_id=None)
        live = (await repo.live_models())[op]
        assert live.version == 2 and live.approved_by == user
        assert [(r.version, r.status) for r in await repo.model_history(op)] == [
            (2, "live"), (1, "retired")]
        assert await repo.draft_model(op) is None


async def test_transitions_are_guarded_and_rollback_keeps_approval(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    name = f"p-{uuid.uuid4().hex[:8]}"
    eval_run = str(uuid.uuid4())
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        user = await _user(s)
        other = await _user(s)
        v0 = await repo.seed_live_prompt(name, 0, "zero", code_revision=None)
        d = await repo.create_prompt_draft(name, "one", origin="screen", user_id=user, note=None)
        await repo.make_live("prompt", d.id, user_id=user, eval_run_id=eval_run)
        assert v0.status == "retired" and v0.approved_by is None
        for bad in (d.id, v0.id):  # make_live only takes drafts
            with pytest.raises(InvalidTransition):
                await repo.make_live("prompt", bad, user_id=other, eval_run_id=None)
        with pytest.raises(LookupError):
            await repo.make_live("prompt", str(uuid.uuid4()), user_id=other, eval_run_id=None)
        with pytest.raises(InvalidTransition):  # discard only takes drafts
            await repo.discard_draft("prompt", d.id)
        with pytest.raises(LookupError):
            await repo.discard_draft("prompt", str(uuid.uuid4()))
        with pytest.raises(InvalidTransition):  # rollback only takes retired rows
            await repo.rollback("prompt", d.id, user_id=other)
        v2 = await repo.create_prompt_draft(name, "two", origin="screen", user_id=user, note=None)
        await repo.make_live("prompt", v2.id, user_id=user, eval_run_id=None)
        await repo.rollback("prompt", d.id, user_id=other)  # back to v1
        live = (await repo.live_prompts())[name]
        assert live.id == d.id and live.approved_by == user and live.eval_run_id == eval_run
        assert v2.status == "retired"
