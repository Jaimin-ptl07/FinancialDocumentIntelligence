"""NOTIFY invalidates another process's resolver cache (registry R2, #118)."""

import asyncio
import time
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.pipeline.agent_prompts import ALL_PROMPTS
from fdi.pipeline.llm_registry import (
    LlmRegistry,
    fallback_versions,
    notify,
    raw_dsn,
    seed_registry,
)
from fdi.platform.config import get_settings
from fdi.platform.db.engine import make_session_factory
from fdi.platform.db.llm_registry_repository import LlmRegistryRepository
from fdi.platform.db.models import ModelConfigRow, PromptVersionRow

pytestmark = pytest.mark.integration


@pytest.fixture
async def factory(
    migrated_engine: AsyncEngine, stub_fdi_env: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    f = make_session_factory(migrated_engine)
    async with f() as s:
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await seed_registry(s, get_settings(), code_revision=None)
        await s.commit()
    yield f


async def test_notify_invalidates_cache(
    factory: async_sessionmaker[AsyncSession], postgres_url: str
) -> None:
    name = ALL_PROMPTS[0].name
    dsn = raw_dsn(postgres_url)
    fb = fallback_versions(get_settings())
    a = LlmRegistry(factory, refresh_seconds=300.0, fallback=fb, listen_dsn=dsn)
    b = LlmRegistry(factory, refresh_seconds=300.0, fallback=fb, listen_dsn=dsn)
    try:
        before = (await b.pin()).prompt(name)
        assert before.text != "a brand new text"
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
            seen = (await b.pin()).prompt(name)  # 300 s cache: only NOTIFY can change it
            if seen.text == "a brand new text":
                break
            await asyncio.sleep(0.05)
        assert seen.text == "a brand new text"
        assert (await a.pin()).prompt(name).text == "a brand new text"
    finally:
        await a.close()
        await b.close()
