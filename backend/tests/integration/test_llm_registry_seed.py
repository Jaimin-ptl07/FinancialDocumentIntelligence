"""Seeding the prompt and model registry from code (registry R1, #117; spec
sec 5.1 and 5.9) against real PostgreSQL: deploying changes nothing, and a
code prompt edited after seeding becomes a draft, never live."""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.registry.resolver import SeedReport, seed_registry
from fdi.platform.config import get_settings
from fdi.platform.db.models import ModelConfigRow, PromptVersionRow
from fdi.shared.llm.call import Operation, Prompt
from fdi.workers.composition import ALL_PROMPTS

pytestmark = pytest.mark.integration


@pytest.fixture
async def session_factory(
    migrated_engine: AsyncEngine, stub_fdi_env: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    factory = make_session_factory(migrated_engine)
    async with factory() as s:  # a clean registry: other tests leave rows behind
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await s.commit()
    yield factory


async def _seed(factory: async_sessionmaker[AsyncSession],
                prompts: tuple[Prompt, ...] = ALL_PROMPTS) -> SeedReport:
    async with factory() as s:
        report = await seed_registry(s, get_settings(), prompts, code_revision="abc123")
        await s.commit()
    return report


async def _rows(factory: async_sessionmaker[AsyncSession], name: str) -> list[PromptVersionRow]:
    async with factory() as s:
        return await LlmRegistryRepository(s).prompt_history(name)


def _patched(name: str, text: str) -> tuple[Prompt, ...]:
    """The catalogue with prompt `name`'s code text changed to `text`."""
    return tuple(
        Prompt(p.name, p.version, text) if p.name == name else p for p in ALL_PROMPTS
    )


async def test_seed_registry_uses_the_catalogue_it_is_given(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The catalogue is injected (R3.3): exactly the prompts passed are
    seeded, nothing read from a module-level catalogue."""
    catalogue = (Prompt("fake_one", 3, "first fake prompt"),
                 Prompt("fake_two", 0, "second fake prompt"))
    async with session_factory() as s:
        report = await seed_registry(s, get_settings(), catalogue, code_revision=None)
        await s.commit()
    assert report.seeded_prompts == ["fake_one", "fake_two"]
    async with session_factory() as s:
        live = await LlmRegistryRepository(s).live_prompts()
    assert {n: (r.version, r.text) for n, r in live.items()} == {
        "fake_one": (3, "first fake prompt"), "fake_two": (0, "second fake prompt")}


async def test_seed_is_identity(session_factory: async_sessionmaker[AsyncSession]) -> None:
    report = await _seed(session_factory)
    assert len(report.seeded_prompts) == len(ALL_PROMPTS) == 15
    assert report.code_drafts == []
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        live = await repo.live_prompts()
        models = await repo.live_models()
    for p in ALL_PROMPTS:
        row = live[p.name]
        assert (row.version, row.text, row.hash, row.origin) == (
            p.version, p.text, p.hash, "seed")
    assert live["semantic_classify"].version == 0
    settings = get_settings()
    assert set(models) == {o.value for o in Operation}
    for m in models.values():
        assert m.version == 1 and m.deployment == settings.gpt_deployment
        assert m.model == settings.gpt_model and m.temperature == 0.0
        assert float(m.input_usd_per_mtok or 0) == settings.llm_input_cost_per_mtok_usd
        assert float(m.output_usd_per_mtok or 0) == settings.llm_output_cost_per_mtok_usd


async def test_seed_is_idempotent(session_factory: async_sessionmaker[AsyncSession]) -> None:
    await _seed(session_factory)
    async with session_factory() as s:
        before = sorted(r.id for r in await s.scalars(select(PromptVersionRow)))
        before_m = sorted(r.id for r in await s.scalars(select(ModelConfigRow)))
    again = await _seed(session_factory)
    assert (again.seeded_prompts, again.seeded_models, again.code_drafts) == ([], [], [])
    async with session_factory() as s:
        assert before == sorted(r.id for r in await s.scalars(select(PromptVersionRow)))
        assert before_m == sorted(r.id for r in await s.scalars(select(ModelConfigRow)))


async def test_changed_code_prompt_becomes_code_draft(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    changed = _patched("plan", "a changed plan prompt")
    report = await _seed(session_factory, changed)
    assert report.code_drafts == ["plan"]
    rows = await _rows(session_factory, "plan")
    draft = next(r for r in rows if r.status == "draft")
    live = next(r for r in rows if r.status == "live")
    assert (draft.origin, draft.text, draft.code_revision) == (
        "code", "a changed plan prompt", "abc123")
    assert draft.version == live.version + 1 and live.origin == "seed"
    async with session_factory() as s:
        events = list(await s.scalars(
            select(AuditEventRow).where(
                AuditEventRow.action == "llm_registry.code_draft",
                AuditEventRow.subject_id == draft.id)))
    assert [(e.actor_kind, e.subject_id) for e in events] == [("system", draft.id)]
    third = await _seed(session_factory, changed)  # same text again: nothing new
    assert third.code_drafts == []
    assert len(await _rows(session_factory, "plan")) == 2


async def test_different_code_draft_replaces_in_place(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    await _seed(session_factory, _patched("plan", "first"))
    await _seed(session_factory, _patched("plan", "second"))
    rows = await _rows(session_factory, "plan")
    drafts = [r for r in rows if r.status == "draft"]
    assert [(d.text, d.origin) for d in drafts] == [("second", "code")]
    assert len(rows) == 2


async def test_code_draft_discards_a_screen_draft(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    async with session_factory() as s:
        screen = await LlmRegistryRepository(s).create_prompt_draft(
            "plan", "screen text", origin="screen", user_id=None, note=None)
        screen_id, screen_version = screen.id, screen.version
        await s.commit()
    report = await _seed(session_factory, _patched("plan", "code text"))
    assert report.code_drafts == ["plan"]
    rows = {r.id: r for r in await _rows(session_factory, "plan")}
    assert rows[screen_id].status == "discarded"
    code = next(r for r in rows.values() if r.status == "draft")
    assert code.origin == "code" and code.version == screen_version + 1
    assert code.note == f"replaces screen draft v{screen_version}"
    async with session_factory() as s:
        actions = sorted(e.action for e in await s.scalars(
            select(AuditEventRow).where(AuditEventRow.subject_id.in_(list(rows)))))
    assert actions == ["llm_registry.code_draft", "llm_registry.draft_discarded"]
    # replaced in place: note carried
    await _seed(session_factory, _patched("plan", "code text, again"))
    again = next(r for r in await _rows(session_factory, "plan") if r.status == "draft")
    assert again.id == code.id and again.note == code.note


async def test_code_text_matching_a_retired_version_creates_no_draft(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    original = next(p for p in ALL_PROMPTS if p.name == "plan")
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        d = await repo.create_prompt_draft(
            "plan", "newer", origin="screen", user_id=None, note=None)
        await repo.make_live("prompt", d.id, user_id=None, eval_run_id=None)  # seed retires
        await s.commit()
    report = await _seed(session_factory)  # code still has the retired seed text
    assert report.code_drafts == []
    rows = await _rows(session_factory, "plan")
    assert {r.status for r in rows} == {"live", "retired"}
    assert next(r for r in rows if r.status == "retired").text == original.text


async def test_prod_seeds_no_code_drafts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(session_factory)
    async with session_factory() as s:
        report = await seed_registry(
            s, get_settings().model_copy(update={"env": "prod"}),
            _patched("plan", "changed in code"), code_revision="abc")
        await s.commit()
    assert report.code_drafts == []
    rows = await _rows(session_factory, "plan")
    assert [(r.status, r.origin) for r in rows] == [("live", "seed")]
