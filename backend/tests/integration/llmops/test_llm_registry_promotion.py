"""Promotion from `local` to `prod` (registry R5 Task 5.3, #121; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.8)
against real PostgreSQL.

Drafts are edited, evaluated and approved on `local`. `export_approved`
writes the versions approved there -- with their evidence -- as a JSON
bundle; `import_approved` makes them live on `prod` at the SAME name, number
and hash, with origin `import` and an `llm_registry.promoted` Audit event
each. Prod does not re-run the eval. A version already present with the same
hash is skipped; the same name and number with a different hash refuses the
whole import. In prod the drafting and eval routes answer 409; rollback stays.

One database plays both environments: "prod" is the registry wiped and
seeded again, as a fresh prod deploy leaves it."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from fdi.infrastructure.db.engine import make_session_factory
from fdi.modules.audit.domain.events import MAX_DETAILS_BYTES, bound_details
from fdi.modules.audit.models import AuditEventRow
from fdi.modules.identity.repository import UserRepository
from fdi.modules.llmops.domain.gate import prompts_of
from fdi.modules.llmops.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.registry import gate, promotion, resolver
from fdi.modules.llmops.services.registry.gate import PROD_REFUSAL, GateRefused, approve, rollback
from fdi.modules.llmops.services.registry.promotion import (
    MAX_SUMMARY_ITEMS,
    PROMOTED,
    PromotionRefused,
    evidence_summary,
    export_approved,
    import_approved,
)
from fdi.modules.llmops.services.registry.rules import draft_fingerprint
from fdi.modules.llmops.services.registry.seed import seed_registry
from fdi.pipeline.agent_prompts import SYNTHESIZE
from fdi.platform.config import get_settings
from fdi.shared.llm.call import Operation, prompt_hash
from fdi.workers.composition import ALL_PROMPTS

pytestmark = pytest.mark.integration

BASE = "/api/v1/admin/llm-registry"
PRICES = (Decimal("0.4000"), Decimal("1.6000"))
DRAFTING_REFUSAL = "drafting is done on local; promote with registry-export/import"
_STARTED: dict[object, datetime] = {}


async def _reset_and_seed(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as s:
        await s.execute(delete(LlmEvalRun))
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await seed_registry(s, get_settings(), ALL_PROMPTS, code_revision=None)
        await s.commit()


@pytest.fixture
async def session_factory(
    migrated_engine: AsyncEngine, stub_fdi_env: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    factory = make_session_factory(migrated_engine)
    await _reset_and_seed(factory)
    async with factory() as s:
        _STARTED[factory] = (await s.execute(text("SELECT clock_timestamp()"))).scalar_one()
    yield factory
    _STARTED.pop(factory, None)
    async with factory() as s:  # leave no odd live config for the next module
        await s.execute(delete(LlmEvalRun))
        await s.execute(delete(PromptVersionRow))
        await s.execute(delete(ModelConfigRow))
        await s.commit()


async def _admin(factory: async_sessionmaker[AsyncSession]) -> tuple[str, str]:
    """(id, email) of a fresh admin."""
    email = f"promote-{uuid.uuid4().hex}@example.test"
    async with factory() as s:
        user = await UserRepository(s).create(email=email, password_hash="x")
        await s.execute(text("UPDATE app_user SET is_admin = true WHERE id = :id"),
                        {"id": user.id})
        await s.commit()
    return user.id, email


@pytest.fixture
async def admin(session_factory: async_sessionmaker[AsyncSession]) -> tuple[str, str]:
    return await _admin(session_factory)


@pytest.fixture
def notified(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = resolver.notify

    async def spy(session: AsyncSession) -> None:
        calls.append(1)
        await real(session)

    # The gate (approve, rollback) and the import each call it.
    monkeypatch.setattr(gate, "notify", spy)
    monkeypatch.setattr(promotion, "notify", spy)
    return calls


# --------------------------------------------------------------------------
# Helpers: approve on "local"
# --------------------------------------------------------------------------


async def _approve_prompt(factory: async_sessionmaker[AsyncSession], name: str, body: str,
                          user: str, *, with_eval: bool = False,
                          scores: dict[str, Any] | None = None) -> PromptVersionRow:
    async with factory() as s:
        draft = await LlmRegistryRepository(s).create_prompt_draft(
            name, body, origin="screen", user_id=user, note=f"note for {body[:12]}")
        await s.commit()
    if with_eval:
        await _passing_eval(factory, "prompt", draft, PROMPT_OP[name], user, scores=scores)
    async with factory() as s:
        await approve(s, kind="prompt", row_id=draft.id, user_id=user, note="ship it")
        await s.commit()
        row = await LlmRegistryRepository(s).prompt_by_id(draft.id)
        assert row is not None and row.status == "live"
        return row


async def _approve_model(factory: async_sessionmaker[AsyncSession], op: Operation,
                         user: str) -> ModelConfigRow:
    async with factory() as s:
        draft = await LlmRegistryRepository(s).create_model_draft(
            op.value, deployment="gpt-promoted", model="gpt-4.1-mini", temperature=0.2,
            prices=PRICES, user_id=user, note="cheaper")
        await s.commit()
    async with factory() as s:
        await approve(s, kind="model", row_id=draft.id, user_id=user, note=None)
        await s.commit()
        row = await LlmRegistryRepository(s).model_by_id(draft.id)
        assert row is not None and row.status == "live"
        return row


PROMPT_OP = {"synthesize": Operation.SYNTHESIZE,
             "semantic_classify": Operation.SEMANTIC_CLASSIFY}


async def _passing_eval(factory: async_sessionmaker[AsyncSession], kind: str, draft: Any,
                        op: Operation, user: str,
                        scores: dict[str, Any] | None = None) -> str:
    async with factory() as s:
        repo = LlmRegistryRepository(s)
        prompts, models = await repo.live_prompts(), await repo.live_models()
    live = {f"prompt:{n}": prompts[n].version for n in prompts_of(op) if n in prompts}
    live[f"model:{op.value}"] = models[op.value].version
    eval_id = str(uuid.uuid4())
    async with factory() as s:
        s.add(LlmEvalRun(
            id=eval_id, kind=kind, draft_row_id=draft.id, operation=op.value,
            plan={"kind": "s1", "items": ["q1"]}, status="passed",
            versions={"live_versions": live,
                      "draft_fingerprint": draft_fingerprint(kind, draft),  # type: ignore[arg-type]
                      "code_revision": "test"},
            verdict={"passed": True, "drops": [], "regressed_items": []},
            scores=scores or {"live": {"fact_lookup": {"accuracy": 0.9}},
                              "draft": {"fact_lookup": {"accuracy": 0.95}}},
            finished_at=datetime.now(UTC), created_by=user))
        await s.commit()
    return eval_id


async def _export(factory: async_sessionmaker[AsyncSession],
                  since: datetime | None = None) -> dict[str, Any]:
    async with factory() as s:
        bundle = await export_approved(s, since)
    # Through JSON, as the file carries it.
    return json.loads(json.dumps(bundle))  # type: ignore[no-any-return]


async def _promoted(factory: async_sessionmaker[AsyncSession]) -> list[AuditEventRow]:
    """This test's promotions (the Audit table is append-only and shared):
    those since the `session_factory` fixture started it."""
    async with factory() as s:
        return list((await s.scalars(
            select(AuditEventRow).where(AuditEventRow.action == PROMOTED,
                                        AuditEventRow.occurred_at >= _STARTED[factory])
            .order_by(AuditEventRow.occurred_at, AuditEventRow.id))).all())


async def _prompt(factory: async_sessionmaker[AsyncSession], name: str,
                  version: int) -> PromptVersionRow | None:
    async with factory() as s:
        return await LlmRegistryRepository(s).prompt_version(name, version)


async def _model(factory: async_sessionmaker[AsyncSession], op: str,
                 version: int) -> ModelConfigRow | None:
    async with factory() as s:
        return await LlmRegistryRepository(s).model_version(op, version)


# --------------------------------------------------------------------------
# Round trip
# --------------------------------------------------------------------------


async def test_export_import_round_trip_keeps_name_version_hash(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
    notified: list[int],
) -> None:
    user, email = admin
    synth = await _approve_prompt(session_factory, "synthesize", SYNTHESIZE.text + "\nBe brief.",
                                  user, with_eval=True)
    first = await _approve_prompt(session_factory, "semantic_classify", "Classify: one.", user)
    second = await _approve_prompt(session_factory, "semantic_classify", "Classify: two.", user)
    model = await _approve_model(session_factory, Operation.SEMANTIC_CLASSIFY, user)
    assert (first.version, second.version, model.version) == (1, 2, 2)

    bundle = await _export(session_factory)
    assert bundle["format"] == 1 and bundle["source_env"] == get_settings().env
    assert datetime.fromisoformat(bundle["exported_at"])
    versions = bundle["versions"]
    # Seed rows are not exported (prod seeds itself); order is approval order.
    assert [(v["kind"], v["name_or_op"], v["version"]) for v in versions] == [
        ("prompt", "synthesize", synth.version), ("prompt", "semantic_classify", 1),
        ("prompt", "semantic_classify", 2), ("model", "semantic.classify", 2)]
    by_key = {(v["name_or_op"], v["version"]): v for v in versions}
    s_entry = by_key[("synthesize", synth.version)]
    assert s_entry["text"] == synth.text and s_entry["hash"] == synth.hash
    assert s_entry["approved_by_email"] == email and s_entry["note"] == synth.note
    assert s_entry["eval"]["verdict"]["passed"] is True
    assert s_entry["eval"]["scores"]["draft"]["fact_lookup"]["accuracy"] == 0.95
    assert s_entry["eval"]["versions"]["code_revision"] == "test"
    assert by_key[("semantic_classify", 1)]["eval"] is None  # review-only
    m_entry = by_key[("semantic.classify", 2)]
    assert m_entry["config"] == {
        "deployment": "gpt-promoted", "model": "gpt-4.1-mini", "temperature": 0.2,
        "input_usd_per_mtok": "0.4000", "output_usd_per_mtok": "1.6000"}
    assert m_entry["hash"] == draft_fingerprint("model", model)
    assert "text" not in m_entry and "config" not in s_entry

    # `since` keeps only what was approved at or after it.
    later = await _export(session_factory, since=second.approved_at)
    assert [(v["name_or_op"], v["version"]) for v in later["versions"]] == [
        ("semantic_classify", 2), ("semantic.classify", 2)]

    # "prod": a fresh deploy, seeded from code, then the import.
    await _reset_and_seed(session_factory)
    notified.clear()
    async with session_factory() as s:
        report = await import_approved(s, bundle, user_id=None)
        await s.commit()
    assert report.imported == [f"prompt synthesize v{synth.version}",
                               "prompt semantic_classify v1", "prompt semantic_classify v2",
                               "model semantic.classify v2"]
    assert report.skipped == []
    assert notified == [1]

    got = await _prompt(session_factory, "synthesize", synth.version)
    assert got is not None
    assert (got.text, got.hash, got.status, got.origin) == (synth.text, synth.hash, "live",
                                                            "import")
    assert got.approved_by == user and got.approved_at == synth.approved_at
    assert got.note == synth.note
    v1 = await _prompt(session_factory, "semantic_classify", 1)
    v2 = await _prompt(session_factory, "semantic_classify", 2)
    seed = await _prompt(session_factory, "semantic_classify", 0)
    assert v1 is not None and v2 is not None and seed is not None
    assert (v1.status, v2.status, seed.status) == ("retired", "live", "retired")
    assert (v1.hash, v2.hash) == (first.hash, second.hash)
    m = await _model(session_factory, "semantic.classify", 2)
    assert m is not None and m.status == "live" and m.origin == "import"
    assert draft_fingerprint("model", m) == draft_fingerprint("model", model)
    seed_model = await _model(session_factory, "semantic.classify", 1)
    assert seed_model is not None and seed_model.status == "retired"

    events = await _promoted(session_factory)
    assert [e.subject_id for e in events] == [got.id, v1.id, v2.id, m.id]
    assert all(e.actor_kind == "system" and e.user_id is None for e in events)
    synth_event = events[0]
    assert synth_event.details["approved_by_email"] == email
    assert synth_event.details["eval"]["passed"] is True  # type: ignore[index]
    assert synth_event.details["eval"]["eval_id"] == s_entry["eval"]["id"]  # type: ignore[index]
    assert got.promotion_evidence == s_entry["eval"]
    assert synth_event.details["hash"] == synth.hash
    assert synth_event.details["source_env"] == bundle["source_env"]
    assert events[1].details["eval"] is None

    # Idempotent: the same bundle again changes nothing.
    async with session_factory() as s:
        again = await import_approved(s, bundle, user_id=None)
        await s.commit()
    assert again.imported == [] and len(again.skipped) == 4
    assert len(await _promoted(session_factory)) == 4
    assert notified == [1]


async def test_import_maps_the_approver_by_email_and_records_the_importer(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    user, _ = admin
    await _approve_prompt(session_factory, "semantic_classify", "Classify: mapped.", user)
    bundle = await _export(session_factory)
    bundle["versions"][0]["approved_by_email"] = "nobody-here@example.test"
    importer, _ = await _admin(session_factory)
    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        await import_approved(s, bundle, user_id=importer)
        await s.commit()
    row = await _prompt(session_factory, "semantic_classify", 1)
    assert row is not None and row.approved_by is None and row.created_by == importer
    [event] = await _promoted(session_factory)
    assert event.user_id == importer and event.actor_kind == "system"
    assert event.details["approved_by_email"] == "nobody-here@example.test"


async def test_import_refuses_a_non_admin_importer(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    await _approve_prompt(session_factory, "semantic_classify", "Classify: x.", admin[0])
    bundle = await _export(session_factory)
    async with session_factory() as s:
        plain = await UserRepository(s).create(
            email=f"plain-{uuid.uuid4().hex}@example.test", password_hash="x")
        await s.commit()
    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        with pytest.raises(PermissionError):
            await import_approved(s, bundle, user_id=plain.id)


# --------------------------------------------------------------------------
# Refusals
# --------------------------------------------------------------------------


async def test_import_refuses_conflicting_hash(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
    notified: list[int],
) -> None:
    user, _ = admin
    await _approve_model(session_factory, Operation.SEMANTIC_CLASSIFY, user)
    local = await _approve_prompt(session_factory, "semantic_classify", "Classify: local.", user)
    bundle = await _export(session_factory)
    # Model first, then the conflicting prompt: nothing may be written.
    assert [v["kind"] for v in bundle["versions"]] == ["model", "prompt"]

    # "prod" drifted: its own semantic_classify v1 holds other text.
    await _reset_and_seed(session_factory)
    drifted = await _approve_prompt(session_factory, "semantic_classify", "Classify: prod.", user)
    assert drifted.version == local.version and drifted.hash != local.hash
    notified.clear()

    async with session_factory() as s:
        with pytest.raises(PromotionRefused) as err:
            await import_approved(s, bundle, user_id=None)
        await s.commit()  # even a caller that commits writes nothing
    reason = str(err.value)
    assert "semantic_classify v1" in reason and drifted.hash in reason and local.hash in reason
    assert "renumber" in reason
    assert await _model(session_factory, "semantic.classify", 2) is None
    assert await _promoted(session_factory) == []
    assert notified == []


@pytest.mark.parametrize("tamper, why", [
    (lambda b: b.update(format=2), "format"),
    (lambda b: b["versions"][0].update(text="Classify: edited."), "hash"),
    (lambda b: b["versions"][1]["config"].update(input_usd_per_mtok=None), "prices"),
    (lambda b: b["versions"][1]["config"].update(temperature=5), "temperature"),
    (lambda b: b["versions"][0].update(name_or_op="no_such_prompt"), "operation"),
    (lambda b: b["versions"].append(dict(b["versions"][0])), "twice"),
    (lambda b: b["versions"][0].update(approved_at="2026-12-01T10:00:00"), "offset"),
    (lambda b: b["versions"][0].update(text="x" * 100_001, hash=prompt_hash("x" * 100_001)),
     "100,000"),
    (lambda b: b["versions"][0].update(text=" \n ", hash=prompt_hash(" \n ")), "no text"),
    (lambda b: b["versions"][0].update(eval=["not", "an", "object"]), "eval"),
])
async def test_import_refuses_a_bad_bundle(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
    tamper: Any, why: str,
) -> None:
    user, _ = admin
    await _approve_prompt(session_factory, "semantic_classify", "Classify: fine.", user)
    await _approve_model(session_factory, Operation.SEMANTIC_CLASSIFY, user)
    bundle = await _export(session_factory)
    tamper(bundle)
    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        with pytest.raises(PromotionRefused, match=why):
            await import_approved(s, bundle, user_id=None)
    assert await _prompt(session_factory, "semantic_classify", 1) is None
    assert await _promoted(session_factory) == []


S1_KINDS = ("fact_lookup", "calculation", "cross_company", "research", "unanswerable")


def _s1_side(accuracy: float, items: int) -> dict[str, Any]:
    """One side of an S1 eval's scores, shaped as `llm_eval._s1_side` writes it."""
    ids = [f"s1-{i:03d}" for i in range(items)]
    return {
        "per_kind": {k: {"accuracy": accuracy, "citation_validity": 1.0, "completion_rate": 1.0,
                         "run": items // len(S1_KINDS), "correct": 18, "failed": 0}
                     for k in S1_KINDS},
        "items": {i: n % 7 != 0 for n, i in enumerate(ids)},
        "reasons": {i: "cited page 12 of the standalone report; the consolidated figure was "
                       "expected" for n, i in enumerate(ids) if n % 3 == 0},
    }


async def test_promotion_keeps_a_full_s1_evidence_block_across_two_hops(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    user, _ = admin
    scores = {"live": _s1_side(0.9, 100), "draft": _s1_side(0.95, 100)}
    await _approve_prompt(session_factory, "synthesize", SYNTHESIZE.text + "\nCite pages.",
                          user, with_eval=True, scores=scores)
    bundle = await _export(session_factory)
    [entry] = bundle["versions"]
    full = entry["eval"]
    assert len(json.dumps(full)) > MAX_DETAILS_BYTES  # a realistic block outgrows the bound

    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        await import_approved(s, bundle, user_id=None)
        await s.commit()
    row = await _prompt(session_factory, "synthesize", entry["version"])
    assert row is not None and row.eval_run_id is None
    assert row.promotion_evidence == full  # the whole block, items and reasons included

    [event] = await _promoted(session_factory)
    assert "_truncated" not in event.details
    summary = event.details["eval"]
    assert summary == {
        "eval_id": full["id"], "passed": True, "drops": [], "drops_total": 0,
        "regressed_items": [], "regressed_total": 0, "versions": full["versions"],
        "per_kind": {"live": scores["live"]["per_kind"], "draft": scores["draft"]["per_kind"]}}

    # A second hop: prod re-exports the imported row with the same evidence.
    again = await _export(session_factory)
    assert again["versions"][0]["eval"] == full
    assert again["versions"][0]["hash"] == entry["hash"]


def test_evidence_summary_caps_drops_and_regressed_items() -> None:
    many = [f"s1-{i:03d}" for i in range(500)]
    summary = evidence_summary({
        "id": "e1", "versions": {"code_revision": "abc"},
        "verdict": {"passed": False, "drops": [f"kind{i}.accuracy 1.00 to 0.50" for i in range(40)],
                    "regressed_items": many},
        "scores": {"live": _s1_side(0.9, 500), "draft": _s1_side(0.5, 500)}})
    assert summary is not None
    assert len(summary["regressed_items"]) == len(summary["drops"]) == MAX_SUMMARY_ITEMS
    assert (summary["regressed_total"], summary["drops_total"]) == (500, 40)
    assert set(summary["per_kind"]["live"]) == set(S1_KINDS)
    assert len(json.dumps(summary)) < MAX_DETAILS_BYTES
    assert evidence_summary(None) is None
    assert "per_kind_truncated" not in summary  # five kinds: nothing omitted


def test_evidence_summary_always_fits_the_audit_bound() -> None:
    """A FOG eval's per-kind scores are keyed per issuer: unbounded. The
    summary keeps at most `MAX_SUMMARY_ITEMS` kinds -- those with drops
    first, then by name -- fewer when long names would overflow, and passes
    `bound_details` whole beside the event's other details at their limits."""
    kinds = [f"Issuer number {i:03d} Limited (consolidated)" for i in range(200)]

    def side(accuracy: float) -> dict[str, Any]:
        return {"per_kind": {k: {"accuracy": accuracy, "citation_validity": 1.0,
                                 "completion_rate": 1.0, "run": 12, "correct": 11, "failed": 1}
                             for k in kinds}}

    with_drops = kinds[100:]  # 200 drops over these 100 kinds
    summary = evidence_summary({
        "id": "e1", "versions": {"code_revision": "abc", "operation": "fog.mapping"},
        "verdict": {"passed": False,
                    "drops": [f"{k}.accuracy 1.00→0.50" for k in with_drops]
                    + [f"{k}.citation_validity 1.00→0.90" for k in with_drops],
                    "regressed_items": [f"item-{i:04d}" for i in range(500)]},
        "scores": {"live": side(1.0), "draft": side(0.5)}})
    assert summary is not None
    kept = list(summary["per_kind"]["live"])
    assert kept == list(summary["per_kind"]["draft"])
    assert 0 < len(kept) <= MAX_SUMMARY_ITEMS
    assert kept == sorted(with_drops)[:len(kept)]  # kinds with drops first, by name
    assert summary["per_kind_truncated"] == 200 - len(kept)
    assert (summary["drops_total"], summary["regressed_total"]) == (200, 500)
    assert len(summary["drops"]) <= MAX_SUMMARY_ITEMS
    details = {"kind": "model", "name": "fog.mapping", "version": 12, "hash": "f" * 12,
               "status": "live", "previous_live": 11, "approved_by_email": "e" * 320,
               "approved_at": "2026-12-01T10:00:00.123456+00:00", "note": "n" * 5_000,
               "source_env": "local", "exported_at": "2026-12-02T10:00:00.123456+00:00",
               "eval": summary}
    bounded = bound_details(details)
    assert "_truncated" not in bounded and bounded["eval"] == summary

    # Long names and huge strings still fit: fewer kinds, clipped strings.
    huge = [f"{'Issuer ' * 300}{i}" for i in range(200)]
    worst = evidence_summary({
        "id": "x" * 5_000, "versions": {"blob": "v" * 50_000},
        "verdict": {"passed": False, "drops": [f"{k}.accuracy" for k in huge],
                    "regressed_items": ["r" * 5_000] * 500},
        "scores": {s: {"per_kind": {k: {"accuracy": 1.0} for k in huge}}
                   for s in ("live", "draft")}})
    assert worst is not None and worst["versions_truncated"] is True
    assert "_truncated" not in bound_details(details | {"eval": worst})


async def test_export_after_local_rollback_promotes_the_rolled_back_to_version(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    """Local: approve v1, approve v2, roll back to v1. The bundle is in
    approval order (v1, v2) but carries each version's local status, and
    prod makes v1 -- live on local -- live, not the last approved."""
    user, _ = admin
    name = "semantic_classify"
    v1 = await _approve_prompt(session_factory, name, "Classify: one.", user)
    v2 = await _approve_prompt(session_factory, name, "Classify: two.", user)
    async with session_factory() as s:
        await rollback(s, kind="prompt", name_or_op=name, version=v1.version, user_id=user)
        await s.commit()

    bundle = await _export(session_factory)
    assert [(v["version"], v["status"]) for v in bundle["versions"]] == [
        (v1.version, "live"), (v2.version, "retired")]

    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        report = await import_approved(s, bundle, user_id=None)
        await s.commit()
    assert report.imported == [f"prompt {name} v{v1.version}", f"prompt {name} v{v2.version}"]
    got1 = await _prompt(session_factory, name, v1.version)
    got2 = await _prompt(session_factory, name, v2.version)
    assert got1 is not None and got2 is not None
    assert (got1.status, got2.status) == ("live", "retired")
    events = await _promoted(session_factory)
    assert [e.details["status"] for e in events] == ["live", "retired"]

    # An older bundle without `status` keeps the old rule: the last entry.
    for entry in bundle["versions"]:
        del entry["status"]
    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        await import_approved(s, bundle, user_id=None)
        await s.commit()
    got2 = await _prompt(session_factory, name, v2.version)
    assert got2 is not None and got2.status == "live"


async def test_since_export_after_a_local_rollback_promotes_nothing_live(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    """Local: v1 live, approve v2, roll back to v1; `--since` v2's approval
    exports only [v2 retired]. Prod must not make v2 live: it goes in
    retired, live there is unchanged, and the report says why."""
    user, _ = admin
    name = "semantic_classify"
    v1 = await _approve_prompt(session_factory, name, "Classify: one.", user)
    v2 = await _approve_prompt(session_factory, name, "Classify: two.", user)
    async with session_factory() as s:
        await rollback(s, kind="prompt", name_or_op=name, version=v1.version, user_id=user)
        await s.commit()
    bundle = await _export(session_factory, since=v2.approved_at)
    assert [(v["version"], v["status"]) for v in bundle["versions"]] == [
        (v2.version, "retired")]

    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        seeded = (await LlmRegistryRepository(s).live_prompts())[name]
        report = await import_approved(s, bundle, user_id=None)
        await s.commit()
    assert report.imported == [f"prompt {name} v{v2.version}"]
    assert report.notes == [
        f"prompt {name}: no live version in the bundle; live here unchanged"]
    got = await _prompt(session_factory, name, v2.version)
    assert got is not None and got.status == "retired"
    async with session_factory() as s:
        assert (await LlmRegistryRepository(s).live_prompts())[name].id == seeded.id


async def test_import_warns_when_the_sources_live_version_is_retired_here(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    """Prod has v1 and v2 (v2 live); local rolled back to v1. The import
    leaves prod's live alone and says to roll back there to match."""
    user, _ = admin
    name = "semantic_classify"
    v1 = await _approve_prompt(session_factory, name, "Classify: one.", user)
    v2 = await _approve_prompt(session_factory, name, "Classify: two.", user)
    first = await _export(session_factory)  # v1 retired, v2 live
    async with session_factory() as s:
        await rollback(s, kind="prompt", name_or_op=name, version=v1.version, user_id=user)
        await s.commit()
    second = await _export(session_factory)  # v1 live, v2 retired

    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        await import_approved(s, first, user_id=None)
        await s.commit()
        report = await import_approved(s, second, user_id=None)
        await s.commit()
    assert report.imported == [] and len(report.skipped) == 2
    assert report.notes == [
        f"prompt {name} v{v1.version} is live on the source but retired here; live here "
        "unchanged -- roll back here to match"]
    live = await _prompt(session_factory, name, v2.version)
    assert live is not None and live.status == "live"


async def test_a_long_note_never_crowds_the_evidence_out_of_the_promoted_event(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    """The note is clipped to 300 characters on the Audit event (the whole
    note stays on the row), so a 1,000-emoji note (4,000 bytes) still
    leaves room for the evidence summary."""
    user, _ = admin
    kinds = [f"Issuer number {i:03d} Limited (consolidated)" for i in range(200)]

    def side(accuracy: float) -> dict[str, Any]:
        return {"per_kind": {k: {"accuracy": accuracy, "citation_validity": 1.0,
                                 "completion_rate": 1.0, "run": 12, "correct": 11, "failed": 1}
                             for k in kinds}}

    await _approve_prompt(session_factory, "semantic_classify", "Classify: noted.", user)
    bundle = await _export(session_factory)
    [entry] = bundle["versions"]
    note = "😀" * 1_000
    evidence = {"id": str(uuid.uuid4()), "versions": {"code_revision": "abc"},
                "verdict": {"passed": True, "drops": [], "regressed_items": []},
                "scores": {"live": side(0.9), "draft": side(0.95)}}
    entry["note"], entry["eval"] = note, evidence

    await _reset_and_seed(session_factory)
    async with session_factory() as s:
        await import_approved(s, bundle, user_id=None)
        await s.commit()
    row = await _prompt(session_factory, "semantic_classify", entry["version"])
    assert row is not None and row.note == note
    [event] = await _promoted(session_factory)
    assert "_truncated" not in event.details
    assert event.details["eval"] == evidence_summary(evidence)
    assert len(event.details["note"]) == 300  # type: ignore[arg-type]


async def test_import_refuses_a_same_hash_version_that_never_went_live_here(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str],
) -> None:
    user, _ = admin
    local = await _approve_prompt(session_factory, "semantic_classify", "Classify: same.", user)
    bundle = await _export(session_factory)
    await _reset_and_seed(session_factory)
    async with session_factory() as s:  # the same text sits here as an unapproved draft
        draft = await LlmRegistryRepository(s).create_prompt_draft(
            "semantic_classify", local.text, origin="screen", user_id=user, note=None)
        await s.commit()
    assert (draft.version, draft.hash) == (local.version, local.hash)
    async with session_factory() as s:
        with pytest.raises(PromotionRefused, match="same hash but as a draft"):
            await import_approved(s, bundle, user_id=None)
    row = await _prompt(session_factory, "semantic_classify", local.version)
    assert row is not None and row.status == "draft"
    assert await _promoted(session_factory) == []


# --------------------------------------------------------------------------
# Prod mode
# --------------------------------------------------------------------------


async def test_prod_refuses_drafting_and_evals_but_allows_rollback(
    make_client, session_factory, invitee, monkeypatch
) -> None:
    async with session_factory() as s:
        repo = UserRepository(s)
        user = await repo.get_by_email(invitee[0])
        assert user is not None
        await repo.set_admin(user.id, admin=True)
        await s.commit()
    assert PROD_REFUSAL == DRAFTING_REFUSAL
    name = "semantic_classify"
    await _approve_prompt(session_factory, name, "Classify: approved locally.", user.id)

    monkeypatch.setenv("FDI_ENV", "prod")
    get_settings.cache_clear()
    async with make_client(invitee) as client:
        refused = [
            await client.put(f"{BASE}/prompts/{name}/draft",
                             json={"text": "edited in prod", "note": None}),
            await client.put(f"{BASE}/models/synthesize/draft",
                             json={"deployment": "d", "model": "gpt-4.1", "temperature": 0}),
            await client.post(f"{BASE}/prompt/{name}/draft/eval", json={"include_judge": False}),
        ]
        assert [r.status_code for r in refused] == [409] * 3, [r.text for r in refused]
        assert all(r.json()["detail"] == DRAFTING_REFUSAL for r in refused)

        r = await client.post(f"{BASE}/prompt/{name}/rollback", json={"version": 0})
        assert r.status_code == 200, r.text
    row = await _prompt(session_factory, name, 0)
    assert row is not None and row.status == "live"


# --------------------------------------------------------------------------
# The CLI
# --------------------------------------------------------------------------


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, postgres_url: str, stub_fdi_env: None) -> Any:
    monkeypatch.setenv("FDI_DATABASE_URL", postgres_url)
    get_settings.cache_clear()
    from fdi.workers.agent_cli import amain  # reads Settings at import

    yield amain
    get_settings.cache_clear()


async def test_cli_exports_and_imports_a_bundle(
    session_factory: async_sessionmaker[AsyncSession], admin: tuple[str, str], cli: Any,
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    user, email = admin
    row = await _approve_prompt(session_factory, "semantic_classify", "Classify: cli.", user)
    out = tmp_path / "bundle.json"
    assert await cli(["registry-export", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["versions"][0]["hash"] == row.hash
    assert await cli(["registry-export", "--out", str(tmp_path / "none.json"),
                      "--since", "2999-01-01T00:00:00+00:00"]) == 0
    assert json.loads((tmp_path / "none.json").read_text(encoding="utf-8"))["versions"] == []

    await _reset_and_seed(session_factory)
    assert await cli(["registry-import", str(out), "--as-email", email]) == 0
    assert "imported prompt semantic_classify v1" in capsys.readouterr().out
    got = await _prompt(session_factory, "semantic_classify", 1)
    assert got is not None and got.status == "live" and got.created_by == user
    [event] = await _promoted(session_factory)
    assert (event.user_id, event.actor_kind) == (user, "system")

    assert await cli(["registry-import", str(out)]) == 0  # idempotent
    assert "skipped prompt semantic_classify v1" in capsys.readouterr().out

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"format": 9, "versions": []}), encoding="utf-8")
    assert await cli(["registry-import", str(bad)]) == 1
    assert "format" in capsys.readouterr().out
    assert await cli(["registry-import", str(out), "--as-email", "ghost@example.test"]) == 1


async def test_cli_import_reports_a_concurrent_change_of_live(
    session_factory: async_sessionmaker[AsyncSession], cli: Any, tmp_path: Path,
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A prod rollback racing the import's change of live (`swap_live` raises
    `GateRefused`) is a clean exit 1 with the reason, not a traceback."""
    from fdi.workers import agent_cli

    async def racing(*_: object, **__: object) -> None:
        raise GateRefused(gate.CONCURRENT)

    monkeypatch.setattr(agent_cli, "import_approved", racing)
    out = tmp_path / "bundle.json"
    out.write_text(json.dumps({"format": 1, "versions": []}), encoding="utf-8")
    assert await cli(["registry-import", str(out)]) == 1
    assert f"import refused: {gate.CONCURRENT}" in capsys.readouterr().out
