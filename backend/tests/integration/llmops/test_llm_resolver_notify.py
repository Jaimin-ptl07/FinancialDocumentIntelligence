"""NOTIFY invalidates another process's resolver cache (registry R2, #118)."""

import asyncio
import time
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.llmops.models import ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.registry.resolver import (
    LlmRegistry,
    fallback_versions,
    notify,
    raw_dsn,
)
from fdi.modules.llmops.services.registry.seed import seed_registry
from fdi.platform.config import get_settings
from fdi.workers.composition import ALL_PROMPTS

pytestmark = pytest.mark.integration


@pytest.fixture
async def factory(
    migrated_engine: AsyncEngine, stub_fdi_env: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    f = make_session_factory(migrated_engine)
    async with f() as s:
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
        await s.commit()
    yield f


async def test_notify_invalidates_cache(
    factory: async_sessionmaker[AsyncSession], postgres_url: str
) -> None:
    """Only a NOTIFY can make `b` see the new version: its cache is filled
    AFTER its LISTEN connection is up (connecting invalidates once on its
    own), and lives 300 s."""
    name = ALL_PROMPTS[0].name
    b = LlmRegistry(factory, refresh_seconds=300.0,
                    fallback=fallback_versions(get_settings(), ALL_PROMPTS),
                    listen_dsn=raw_dsn(postgres_url))
    try:
        await b.pin()  # starts the listener in the background
        deadline = time.monotonic() + 5.0
        while not b.listening:
            assert time.monotonic() < deadline, "LISTEN connection never came up"
            await asyncio.sleep(0.02)
        before = (await b.pin()).prompt(name)  # fills the cache after LISTEN began
        assert before.text != "a brand new text"
        assert b._fresh(), "the cache is valid: without a NOTIFY it would serve 300 s"

        async with factory() as s:
            repo = LlmRegistryRepository(s)
            draft = await repo.create_prompt_draft(
                name, "a brand new text", origin="screen", user_id=None, note=None)
            await repo.make_live("prompt", draft.id, user_id=None, eval_run_id=None)
            await notify(s)
            await s.commit()
        deadline = time.monotonic() + 1.0
        seen = before
        while time.monotonic() < deadline:
            seen = (await b.pin()).prompt(name)
            if seen.text == "a brand new text":
                break
            await asyncio.sleep(0.05)
        assert seen.text == "a brand new text"
    finally:
        await b.close()
