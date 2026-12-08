"""Approve, discard and roll back through the eval gate (registry R4, #120;
spec docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md
sec 5.4 and 5.5) against real PostgreSQL.

A draft whose operation has an eval goes live only on that draft's latest
eval having PASSED on evidence that is still fresh: live's versions for the
operation and the draft itself are what the eval compared. There is no
override. Review-only operations approve on review alone. Rollback needs no
eval. Every step is an Audit event, and every change of live notifies the
resolvers.

The registry tables are shared with other modules, so each test seeds them;
eval runs are inserted directly (the `llm_eval` job has its own tests)."""

import asyncio
import re
import uuid
from collections.abc import AsyncIterator, Awaitable
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.identity.repository import UserRepository
from fdi.modules.llmops.domain.gate import prompts_of
from fdi.modules.llmops.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import InvalidTransition, LlmRegistryRepository
from fdi.modules.llmops.services.registry import gate, resolver
from fdi.modules.llmops.services.registry.gate import (
    ABANDONED,
    EVAL_DEADLINE_SECONDS,
    PROD_REFUSAL,
    GateRefused,
    NotAdmin,
    approve,
    discard,
    gate_status,
    rollback,
)
from fdi.modules.llmops.services.registry.resolver import RETIRED_PRICE_WINDOW_SECONDS
from fdi.modules.llmops.services.registry.rules import draft_fingerprint
from fdi.modules.llmops.services.registry.seed import seed_registry
from fdi.pipeline.agent_prompts import SYNTHESIZE
from fdi.pipeline.spend import SpendCap, admit_spend, dearest_live_usd_per_mtok
from fdi.platform.config import Settings, get_settings
from fdi.shared.llm.call import Operation
from fdi.workers.composition import ALL_PROMPTS

pytestmark = pytest.mark.integration

PRICES = (Decimal("2.0000"), Decimal("8.0000"))


@pytest.fixture
async def session_factory(
    migrated_engine: AsyncEngine, stub_fdi_env: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """The registry as a fresh deploy leaves it: every code prompt live, every
    operation's model config v1 live."""
    factory = make_session_factory(migrated_engine)
    async with factory() as s:
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
        await s.commit()
    yield factory
    async with factory() as s:  # leave no odd live config for the next module
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await s.commit()


@pytest.fixture
async def admin(session_factory: async_sessionmaker[AsyncSession]) -> str:
    async with session_factory() as s:
        user = await UserRepository(s).create(
            email=f"gate-{uuid.uuid4().hex}@example.test", password_hash="x")
        await s.execute(text("UPDATE app_user SET is_admin = true WHERE id = :id"),
                        {"id": user.id})
        await s.commit()
    return user.id


@pytest.fixture
def notified(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many times the gate called `notify` (it runs in the caller's
    transaction, so it is observed here rather than over LISTEN)."""
    calls: list[int] = []
    real = resolver.notify

    async def spy(session: AsyncSession) -> None:
        calls.append(1)
        await real(session)

    monkeypatch.setattr(gate, "notify", spy)
    return calls


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


async def _prompt_draft(factory: async_sessionmaker[AsyncSession], name: str, body: str,
                        user: str) -> PromptVersionRow:
    async with factory() as s:
        row = await LlmRegistryRepository(s).create_prompt_draft(
            name, body, origin="screen", user_id=user, note="try this")
        await s.commit()
    return row


async def _model_draft(factory: async_sessionmaker[AsyncSession], op: Operation, user: str,
                       prices: tuple[Decimal | None, Decimal | None] = PRICES,
                       deployment: str = "gpt-gate-draft") -> ModelConfigRow:
    async with factory() as s:
        row = await LlmRegistryRepository(s).create_model_draft(
            op.value, deployment=deployment, model="gpt-4.1-mini", temperature=0.0,
            prices=prices, user_id=user, note="cheaper")
        await s.commit()
    return row


async def _live_now(factory: async_sessionmaker[AsyncSession], op: Operation) -> dict[str, int]:
    """Live's versions for `op`, flat, as the eval job records them."""
    async with factory() as s:
        repo = LlmRegistryRepository(s)
        prompts, models = await repo.live_prompts(), await repo.live_models()
    flat = {f"prompt:{n}": prompts[n].version for n in prompts_of(op) if n in prompts}
    if op.value in models:
        flat[f"model:{op.value}"] = models[op.value].version
    return flat


async def _eval(factory: async_sessionmaker[AsyncSession], kind: str, draft: object,
                op: Operation, *, status: str, user: str,
                live_versions: dict[str, int] | None = None,
                fingerprint: str | None = None) -> str:
    """An `llm_eval_run` row as the job leaves it. Recorded versions default
    to live's NOW and the draft's current fingerprint (fresh evidence)."""
    passed = status == "passed"
    eval_id = str(uuid.uuid4())
    async with factory() as s:
        s.add(LlmEvalRun(
            id=eval_id, kind=kind, draft_row_id=draft.id, operation=op.value,  # type: ignore[attr-defined]
            plan={"kind": "s1", "items": ["q1"]}, status=status,
            versions={
                "live_versions": live_versions if live_versions is not None
                else await _live_now(factory, op),
                "draft_fingerprint": fingerprint or draft_fingerprint(kind, draft),  # type: ignore[arg-type]
                "code_revision": "test",
            },
            verdict=({"passed": passed,
                      "drops": [] if passed else ["fact_lookup.accuracy 1.00→0.50"],
                      "regressed_items": []} if status in ("passed", "failed") else None),
            finished_at=datetime.now(UTC) if status in ("passed", "failed") else None,
            created_by=user))
        await s.commit()
    return eval_id


async def _approve(factory: async_sessionmaker[AsyncSession], kind: str, row_id: str,
                   user: str, note: str = "ship it") -> None:
    async with factory() as s:
        await approve(s, kind=kind, row_id=row_id, user_id=user, note=note)  # type: ignore[arg-type]
        await s.commit()


async def _refused(factory: async_sessionmaker[AsyncSession], kind: str, row_id: str,
                   user: str) -> str:
    async with factory() as s:
        with pytest.raises(GateRefused) as err:
            await approve(s, kind=kind, row_id=row_id, user_id=user, note=None)  # type: ignore[arg-type]
        await s.rollback()
    return err.value.reason


async def _status(factory: async_sessionmaker[AsyncSession], kind: str, row_id: str) -> str:
    async with factory() as s:
        repo = LlmRegistryRepository(s)
        row = (await repo.prompt_by_id(row_id) if kind == "prompt"
               else await repo.model_by_id(row_id))
        assert row is not None
        return row.status


async def _audits(factory: async_sessionmaker[AsyncSession], action: str,
                  subject_id: str) -> list[AuditEventRow]:
    async with factory() as s:
        rows = await s.scalars(select(AuditEventRow).where(
            AuditEventRow.action == action, AuditEventRow.subject_id == subject_id))
        return list(rows)


# --------------------------------------------------------------------------
# Approve
# --------------------------------------------------------------------------


async def test_approve_requires_passed_fresh_eval(
    session_factory: async_sessionmaker[AsyncSession], admin: str, notified: list[int],
) -> None:
    op = Operation.SYNTHESIZE
    draft = await _prompt_draft(session_factory, "synthesize",
                                SYNTHESIZE.text + "\nGate test.", admin)
    live_before = (await _live_now(session_factory, op))["prompt:synthesize"]

    assert "no eval" in await _refused(session_factory, "prompt", draft.id, admin)

    await _eval(session_factory, "prompt", draft, op, status="failed", user=admin)
    assert "did not pass" in await _refused(session_factory, "prompt", draft.id, admin)

    await _eval(session_factory, "prompt", draft, op, status="running", user=admin)
    assert "eval still running" in await _refused(session_factory, "prompt", draft.id, admin)
    assert await _status(session_factory, "prompt", draft.id) == "draft"
    assert notified == []

    passed = await _eval(session_factory, "prompt", draft, op, status="passed", user=admin)
    await _approve(session_factory, "prompt", draft.id, admin)

    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        row = await repo.prompt_by_id(draft.id)
        old = await repo.prompt_version("synthesize", live_before)
        assert row is not None and old is not None
        assert (row.status, row.eval_run_id, row.approved_by) == ("live", passed, admin)
        assert old.status == "retired"
    [event] = await _audits(session_factory, "llm_registry.approved", draft.id)
    assert event.user_id == admin
    assert event.details["eval_run_id"] == passed
    assert event.details["note"] == "ship it"
    assert event.details["versions"] == {"approved": draft.version, "previous_live": live_before}
    assert notified == [1]

    # A live row is not a draft: approving it again is refused.
    assert "only a draft" in await _refused(session_factory, "prompt", draft.id, admin)


async def test_approve_refuses_when_live_moved_during_eval(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    """The review focus: the eval compared the draft with live model config
    v1, but while it ran another approval moved live to v2. The eval then
    reports `passed` -- and approval still refuses, as stale."""
    op = Operation.SYNTHESIZE
    draft = await _prompt_draft(session_factory, "synthesize",
                                SYNTHESIZE.text + "\nGate test.", admin)
    recorded = await _live_now(session_factory, op)  # what the eval pinned at start
    assert recorded["model:synthesize"] == 1

    # Meanwhile, live's model config for the operation moves.
    model = await _model_draft(session_factory, op, admin)
    async with session_factory() as s:
        await LlmRegistryRepository(s).make_live("model", model.id, user_id=admin,
                                                 eval_run_id=None)
        await s.commit()
    assert (await _live_now(session_factory, op))["model:synthesize"] == 2

    await _eval(session_factory, "prompt", draft, op, status="passed", user=admin,
                live_versions=recorded)
    reason = await _refused(session_factory, "prompt", draft.id, admin)
    assert "stale" in reason
    assert await _status(session_factory, "prompt", draft.id) == "draft"

    # A fresh eval against live now, then the draft is edited: stale again.
    await _eval(session_factory, "prompt", draft, op, status="passed", user=admin)
    edited = await _prompt_draft(session_factory, "synthesize",
                                 SYNTHESIZE.text + "\nGate test, edited.", admin)
    assert edited.id == draft.id
    assert "stale" in await _refused(session_factory, "prompt", draft.id, admin)

    # Fresh evidence for the edited draft: approved.
    fresh = await _eval(session_factory, "prompt", edited, op, status="passed", user=admin)
    await _approve(session_factory, "prompt", draft.id, admin)
    async with session_factory() as s:
        row = await LlmRegistryRepository(s).prompt_by_id(draft.id)
        assert row is not None and (row.status, row.eval_run_id) == ("live", fresh)


async def test_a_model_draft_is_gated_by_its_eval_and_its_config(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    op = Operation.SYNTHESIZE  # gated by an eval (ask.turn is review-only since C1)
    draft = await _model_draft(session_factory, op, admin, prices=(None, Decimal("8")))
    await _eval(session_factory, "model", draft, op, status="passed", user=admin)
    assert "prices are required" in await _refused(session_factory, "model", draft.id, admin)

    fixed = await _model_draft(session_factory, op, admin)  # edited in place
    assert fixed.id == draft.id
    assert "stale" in await _refused(session_factory, "model", draft.id, admin)
    passed = await _eval(session_factory, "model", fixed, op, status="passed", user=admin)
    await _approve(session_factory, "model", draft.id, admin)
    async with session_factory() as s:
        row = await LlmRegistryRepository(s).model_by_id(draft.id)
        assert row is not None and (row.status, row.eval_run_id) == ("live", passed)


async def test_review_only_approves_without_eval(
    session_factory: async_sessionmaker[AsyncSession], admin: str, notified: list[int],
) -> None:
    draft = await _prompt_draft(session_factory, "semantic_classify", "Classify: v1.", admin)
    await _approve(session_factory, "prompt", draft.id, admin, note="reviewed by hand")
    assert await _status(session_factory, "prompt", draft.id) == "live"
    [event] = await _audits(session_factory, "llm_registry.approved", draft.id)
    assert event.details["eval_run_id"] is None
    assert event.details["note"] == "reviewed by hand"
    assert notified == [1]

    # Review-only, but a model config is still checked.
    bad = await _model_draft(session_factory, Operation.EVAL_JUDGE, admin,
                             prices=(None, None))
    assert "prices are required" in await _refused(session_factory, "model", bad.id, admin)
    good = await _model_draft(session_factory, Operation.EVAL_JUDGE, admin)
    await _approve(session_factory, "model", good.id, admin)
    assert await _status(session_factory, "model", good.id) == "live"


async def test_only_an_admin_may_approve(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    async with session_factory() as s:
        user = await UserRepository(s).create(
            email=f"not-admin-{uuid.uuid4().hex}@example.test", password_hash="x")
        await s.commit()
    draft = await _prompt_draft(session_factory, "semantic_classify", "Classify: v1.", admin)
    async with session_factory() as s:
        with pytest.raises(NotAdmin):  # a 403, not a gate refusal (409)
            await approve(s, kind="prompt", row_id=draft.id, user_id=user.id, note=None)
        with pytest.raises(NotAdmin):
            await rollback(s, kind="prompt", name_or_op="semantic_classify", version=0,
                           user_id=user.id)
        with pytest.raises(NotAdmin):
            await discard(s, kind="prompt", row_id=draft.id, user_id=user.id)
    assert not issubclass(NotAdmin, GateRefused)


async def test_approvals_racing_a_rollback_are_refused(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    """One approval and one rollback of the same name at once: the second to
    reach the one-live index is refused ("live changed concurrently"), never
    a second live row."""
    first = await _prompt_draft(session_factory, "semantic_classify", "Classify: v1.", admin)
    await _approve(session_factory, "prompt", first.id, admin)  # v0 retired, v1 live
    second = await _prompt_draft(session_factory, "semantic_classify", "Classify: v2.", admin)

    async with session_factory() as a, session_factory() as b:
        await rollback(a, kind="prompt", name_or_op="semantic_classify", version=0,
                       user_id=admin)  # holds v1's row lock, not committed

        async def approve_b() -> None:
            await approve(b, kind="prompt", row_id=second.id, user_id=admin, note=None)

        racing = asyncio.create_task(approve_b())
        await asyncio.sleep(0.5)  # b waits on a's locks
        assert not racing.done()
        await a.commit()
        with pytest.raises(GateRefused) as err:
            await racing
        assert err.value.reason == "live changed concurrently"
        await b.rollback()

    async with session_factory() as s:
        live = await LlmRegistryRepository(s).live_prompts()
    assert live["semantic_classify"].version == 0
    assert await _status(session_factory, "prompt", second.id) == "draft"


async def test_the_one_live_index_refuses_a_concurrent_swap(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate locks the operation's live rows, so changes of one operation
    queue behind each other. With NO live row to lock (the prompt's and the
    model config's every version retired), two changes meet only at the
    one-live index: the loser's IntegrityError becomes
    `GateRefused("live changed concurrently")`."""
    async with session_factory() as s:
        await s.execute(text("UPDATE llm_prompt_version SET status = 'retired'"
                             " WHERE prompt_name = 'semantic_classify'"))
        await s.execute(text("UPDATE llm_model_config SET status = 'retired'"
                             " WHERE operation = 'semantic.classify'"))
        await s.commit()
    draft = await _prompt_draft(session_factory, "semantic_classify", "Classify: v1.", admin)

    # b checks the gate first, then a rolls back before b swaps live.
    b_checked, a_flushed = asyncio.Event(), asyncio.Event()
    real_make_live = LlmRegistryRepository.make_live

    async def make_live_after_a(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        b_checked.set()
        await a_flushed.wait()
        await real_make_live(self, *args, **kwargs)

    monkeypatch.setattr(LlmRegistryRepository, "make_live", make_live_after_a)
    async with session_factory() as a, session_factory() as b:

        async def approve_b() -> None:
            await approve(b, kind="prompt", row_id=draft.id, user_id=admin, note=None)

        racing = asyncio.create_task(approve_b())
        await asyncio.wait_for(b_checked.wait(), 10)
        await asyncio.wait_for(rollback(  # v0 live, not committed
            a, kind="prompt", name_or_op="semantic_classify", version=0, user_id=admin), 10)
        a_flushed.set()
        await asyncio.sleep(0.5)  # b waits on the index entry a holds
        assert not racing.done()
        await a.commit()
        with pytest.raises(GateRefused) as err:
            await racing
        assert err.value.reason == "live changed concurrently"
        # The savepoint rolled back; b's transaction is still usable.
        assert (await b.execute(text("SELECT 1"))).scalar_one() == 1
        await b.rollback()

    assert await _status(session_factory, "prompt", draft.id) == "draft"


@pytest.mark.parametrize("kind", ["prompt", "model"])
async def test_an_edit_racing_an_approval_never_rewrites_live(
    session_factory: async_sessionmaker[AsyncSession], admin: str, kind: str,
) -> None:
    """An edit that read the draft before an approval and writes after it
    must fail: the row it would rewrite is live now, approved without that
    edit."""
    if kind == "prompt":
        draft_id = (await _prompt_draft(session_factory, "semantic_classify",
                                        "Classify: v1.", admin)).id
    else:
        draft_id = (await _model_draft(session_factory, Operation.EVAL_JUDGE, admin)).id

    async with session_factory() as a, session_factory() as b:
        await approve(a, kind=kind, row_id=draft_id, user_id=admin,  # type: ignore[arg-type]
                      note=None)  # holds the draft's lock, not committed

        async def edit_b() -> None:
            repo = LlmRegistryRepository(b)
            if kind == "prompt":
                await repo.create_prompt_draft("semantic_classify", "Classify: edited.",
                                               origin="screen", user_id=admin, note="late")
            else:
                await repo.create_model_draft(
                    "eval.judge", deployment="late-edit", model="gpt-late", temperature=1.0,
                    prices=(Decimal("99"), Decimal("99")), user_id=admin, note="late")

        racing = asyncio.create_task(edit_b())
        await asyncio.sleep(0.5)  # b read the draft, then waits on a's lock
        assert not racing.done()
        await a.commit()
        with pytest.raises(InvalidTransition):
            await asyncio.wait_for(racing, 10)
        await b.rollback()

    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        if kind == "prompt":
            prow = await repo.prompt_by_id(draft_id)
            assert prow is not None and (prow.status, prow.text) == ("live", "Classify: v1.")
        else:
            mrow = await repo.model_by_id(draft_id)
            assert mrow is not None
            assert (mrow.status, mrow.deployment, mrow.input_usd_per_mtok) == (
                "live", "gpt-gate-draft", PRICES[0])


async def test_only_the_one_live_index_reads_as_a_concurrent_change(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Any other integrity error inside a swap is a bug, re-raised as is."""
    async with session_factory() as s:
        def duplicate() -> Awaitable[None]:
            s.add(PromptVersionRow(  # (name, version) taken: not the one-live index
                id=str(uuid.uuid4()), prompt_name="synthesize", version=SYNTHESIZE.version,
                text="dup", hash="dup", status="retired", origin="screen"))
            return s.flush()

        with pytest.raises(IntegrityError):
            await gate._swap(s, duplicate)  # noqa: SLF001
        await s.rollback()


# --------------------------------------------------------------------------
# Roll back and discard
# --------------------------------------------------------------------------


async def test_rollback_restores_and_audits(
    session_factory: async_sessionmaker[AsyncSession], admin: str, notified: list[int],
) -> None:
    draft = await _prompt_draft(session_factory, "semantic_classify", "Classify: v1.", admin)
    await _approve(session_factory, "prompt", draft.id, admin)
    notified.clear()

    async with session_factory() as s:
        await rollback(s, kind="prompt", name_or_op="semantic_classify", version=0,
                       user_id=admin)
        await s.commit()
    async with session_factory() as s:
        repo = LlmRegistryRepository(s)
        v0 = await repo.prompt_version("semantic_classify", 0)
        v1 = await repo.prompt_version("semantic_classify", 1)
        assert v0 is not None and v1 is not None
        assert (v0.status, v1.status) == ("live", "retired")
        assert v0.approved_by is None  # the seed's approval, unchanged
    [event] = await _audits(session_factory, "llm_registry.rolled_back", v0.id)
    assert event.user_id == admin
    assert event.details["versions"] == {"restored": 0, "previous_live": 1}
    assert notified == [1]

    # Only a retired version can be rolled back to.
    async with session_factory() as s:
        with pytest.raises(GateRefused, match="retired"):
            await rollback(s, kind="prompt", name_or_op="semantic_classify", version=0,
                           user_id=admin)
        with pytest.raises(LookupError):
            await rollback(s, kind="prompt", name_or_op="semantic_classify", version=99,
                           user_id=admin)

    # A model config rollback is checked first: a retired config without
    # prices never comes back.
    async with session_factory() as s:
        s.add(ModelConfigRow(
            id=str(uuid.uuid4()), operation="eval.judge", version=7, deployment="old",
            model="gpt-old", temperature=0.0, input_usd_per_mtok=None,
            output_usd_per_mtok=None, status="retired", origin="screen"))
        await s.commit()
    async with session_factory() as s:
        with pytest.raises(GateRefused, match="prices are required"):
            await rollback(s, kind="model", name_or_op="eval.judge", version=7,
                           user_id=admin)


async def test_discard_audits(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    draft = await _prompt_draft(session_factory, "synthesize", "A draft to throw away.", admin)
    async with session_factory() as s:
        await discard(s, kind="prompt", row_id=draft.id, user_id=admin)
        await s.commit()
    assert await _status(session_factory, "prompt", draft.id) == "discarded"
    [event] = await _audits(session_factory, "llm_registry.discarded", draft.id)
    assert event.user_id == admin
    async with session_factory() as s:
        with pytest.raises(GateRefused, match="draft"):
            await discard(s, kind="prompt", row_id=draft.id, user_id=admin)


# --------------------------------------------------------------------------
# The gate as data; prod (R4 final review M5, M6)
# --------------------------------------------------------------------------


async def _gate(factory: async_sessionmaker[AsyncSession], kind: str, row_id: str,  # type: ignore[no-untyped-def]
                settings: Settings | None = None):
    async with factory() as s:
        repo = LlmRegistryRepository(s)
        row = (await repo.prompt_by_id(row_id) if kind == "prompt"
               else await repo.model_by_id(row_id))
        status = await gate_status(s, kind, row, settings=settings)  # type: ignore[arg-type]
        await s.rollback()
    return status


async def test_gate_status_reports_what_approve_decides(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    review = await _prompt_draft(session_factory, "semantic_classify", "Classify: v2.", admin)
    g = await _gate(session_factory, "prompt", review.id)
    assert (g.eval_needed, g.approvable, g.problems) == (False, True, ())

    op = Operation.SYNTHESIZE
    draft = await _prompt_draft(session_factory, "synthesize", "Synthesize: gated.", admin)
    g = await _gate(session_factory, "prompt", draft.id)
    assert g.eval_needed and not g.approvable and g.latest_eval_id is None
    assert g.problems == (f"no eval of this draft: {op.value} is gated by an eval; run one",)
    assert g.problems[0] == await _refused(session_factory, "prompt", draft.id, admin)

    failed = await _eval(session_factory, "prompt", draft, op, status="failed", user=admin)
    g = await _gate(session_factory, "prompt", draft.id)
    assert (g.latest_eval_id, g.latest_eval_status, g.passed, g.fresh) == (
        failed, "failed", False, True)
    assert g.problems[0] == await _refused(session_factory, "prompt", draft.id, admin)

    passed = await _eval(session_factory, "prompt", draft, op, status="passed", user=admin)
    g = await _gate(session_factory, "prompt", draft.id)
    assert (g.latest_eval_id, g.passed, g.fresh, g.approvable) == (passed, True, True, True)

    bad = await _model_draft(session_factory, Operation.EVAL_JUDGE, admin, prices=(None, None))
    g = await _gate(session_factory, "model", bad.id)
    assert not g.eval_needed and len(g.problems) == 1 and "prices are required" in g.problems[0]


async def test_gate_status_reports_the_prod_refusal(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    """Task 5.0 (2): in prod `approve` refuses every draft, so the gate as
    data must say so -- even of a draft that would approve in local."""
    prod = get_settings().model_copy(update={"env": "prod"})
    review = await _prompt_draft(session_factory, "semantic_classify", "Classify: v3.", admin)
    assert (await _gate(session_factory, "prompt", review.id)).approvable
    g = await _gate(session_factory, "prompt", review.id, settings=prod)
    assert (g.approvable, g.problems) == (False, (PROD_REFUSAL,))

    op = Operation.SYNTHESIZE
    draft = await _prompt_draft(session_factory, "synthesize", "Synthesize: prod.", admin)
    await _eval(session_factory, "prompt", draft, op, status="passed", user=admin)
    g = await _gate(session_factory, "prompt", draft.id, settings=prod)
    assert g.passed and g.fresh and not g.approvable and PROD_REFUSAL in g.problems


async def test_an_abandoned_eval_reads_as_failed_at_the_gate(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    """Task 5.0 (6): a run still `running` past the eval deadline is dead --
    the gate reads it as failed ("abandoned"), never as still running."""
    op = Operation.SYNTHESIZE
    draft = await _prompt_draft(session_factory, "synthesize", "Synthesize: stuck.", admin)
    stuck = await _eval(session_factory, "prompt", draft, op, status="running", user=admin)
    g = await _gate(session_factory, "prompt", draft.id)
    assert g.latest_eval_status == "running" and g.problems == ("eval still running",)
    async with session_factory() as s:
        await s.execute(text("UPDATE llm_eval_run SET created_at = now() - make_interval("
                             "secs => :secs) WHERE id = :id"),
                        {"id": stuck, "secs": EVAL_DEADLINE_SECONDS + 60})
        await s.commit()
    g = await _gate(session_factory, "prompt", draft.id)
    assert (g.latest_eval_id, g.latest_eval_status, g.passed) == (stuck, "failed", False)
    assert g.problems == (f"the latest eval did not pass ({ABANDONED}); there is no override",)
    assert g.problems[0] == await _refused(session_factory, "prompt", draft.id, admin)


async def test_approve_and_discard_are_refused_in_prod_rollback_is_not(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    prod = get_settings().model_copy(update={"env": "prod"})
    draft = await _prompt_draft(session_factory, "semantic_classify", "Classify: prod.", admin)
    async with session_factory() as s:
        with pytest.raises(GateRefused, match=re.escape(PROD_REFUSAL)):
            await approve(s, kind="prompt", row_id=draft.id, user_id=admin, note=None,
                          settings=prod)
        with pytest.raises(GateRefused, match=re.escape(PROD_REFUSAL)):
            await discard(s, kind="prompt", row_id=draft.id, user_id=admin, settings=prod)
        await s.rollback()
    assert await _status(session_factory, "prompt", draft.id) == "draft"
    # Rollback stays allowed in prod (spec sec 5.8): it takes no settings.
    await _approve(session_factory, "prompt", draft.id, admin)
    async with session_factory() as s:
        await rollback(s, kind="prompt", name_or_op="semantic_classify", version=0,
                       user_id=admin)
        await s.commit()
    assert await _status(session_factory, "prompt", draft.id) == "retired"


# --------------------------------------------------------------------------
# The approval window's spend (carried from R3)
# --------------------------------------------------------------------------


async def test_the_allowance_keeps_a_just_retired_dearer_price(
    session_factory: async_sessionmaker[AsyncSession], admin: str,
) -> None:
    """After a cheaper config is approved, workers may still pin the dearer
    one until their resolver refreshes; so for the resolver's longest window
    the allowance is still bought at the retired dearer price."""
    cap = SpendCap(cap_inr=100.0, input_usd_per_mtok=2.5, output_usd_per_mtok=10.0,
                   usd_to_inr=95.0)
    dear = await _model_draft(session_factory, Operation.EVAL_JUDGE, admin,
                              prices=(Decimal("30"), Decimal("60")), deployment="dear")
    await _approve(session_factory, "model", dear.id, admin)
    cheap = await _model_draft(session_factory, Operation.EVAL_JUDGE, admin,
                               prices=(Decimal("0.1"), Decimal("0.4")), deployment="cheap")
    await _approve(session_factory, "model", cheap.id, admin)
    assert await _status(session_factory, "model", dear.id) == "retired"

    async def allowance() -> int | None:
        async with session_factory() as s:
            got = await admit_spend(s, admin, cap)
            await s.rollback()
        return got

    assert await allowance() == replace(cap, dearest_usd_per_mtok=60.0).tokens_for(100.0)

    # Retired longer ago than the window: only live and settings prices count.
    async with session_factory() as s:
        await s.execute(
            text("UPDATE llm_model_config SET updated_at = now() - make_interval(secs => :s)"
                 " WHERE id = :id"),
            {"s": RETIRED_PRICE_WINDOW_SECONDS + 1, "id": dear.id})
        await s.commit()
    async with session_factory() as s:
        live_only = dearest_live_usd_per_mtok(await LlmRegistryRepository(s).live_models(), cap)
    assert live_only < 60.0
    assert await allowance() == replace(cap, dearest_usd_per_mtok=live_only).tokens_for(100.0)
