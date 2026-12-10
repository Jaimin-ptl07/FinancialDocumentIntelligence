"""The registry's seed (registry R1, #117; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.1, 5.9).

`seed_registry` is the deploy step (`fdi-agent seed-registry`, beside
`alembic upgrade head`). It is idempotent and never changes what is live:

* a prompt name with no rows becomes `live` at the code's own version
  (v0 included) with identical text; an Operation with no model config gets
  a v1 `live` one from today's settings -- so deploying changes nothing;
* an in-code prompt whose text differs from EVERY registry version of its
  name (any status) becomes a `draft` with origin `code`; an existing code
  draft is replaced in place, a screen draft is discarded and noted.

Each code draft and each discard writes an Audit event (actor `system`).
The caller owns the transaction.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.llmops.repository import LlmRegistryRepository
from fdi.modules.llmops.services.registry.rules import PROMPT_SUBJECT
from fdi.platform.config import Settings
from fdi.shared.llm.call import Operation, Prompt

log = structlog.get_logger(__name__)

# Serialises concurrent seeds (two `migrate` runs, a seed beside a boot).
SEED_LOCK_KEY = 7_117_117
MAX_CODE_REVISION = 40  # llm_prompt_version.code_revision is varchar(40)
CODE_DRAFT = "llm_registry.code_draft"
DRAFT_DISCARDED = "llm_registry.draft_discarded"


@dataclass(slots=True)
class SeedReport:
    seeded_prompts: list[str] = field(default_factory=list)
    seeded_models: list[str] = field(default_factory=list)
    code_drafts: list[str] = field(default_factory=list)


def resolve_code_revision(option: str | None, settings: Settings) -> str | None:
    """`--code-revision`, else the build's git sha (`FDI_RELEASE`)."""
    revision = option or settings.release
    return revision[:MAX_CODE_REVISION] if revision else None


async def seed_registry(
    session: AsyncSession,
    settings: Settings,
    prompts: Sequence[Prompt],
    *,
    code_revision: str | None,
) -> SeedReport:
    """Seed the live versions from code and turn changed code prompts into
    drafts (every in-code Prompt: `prompts`, the catalogue the composition
    root assembles from each module's `PROMPTS`).

    In prod (spec sec 5.8: no drafting there; promoted versions keep their
    name, number and hash) only missing names/operations are seeded; a prompt
    whose code differs from the registry is logged, never drafted."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": SEED_LOCK_KEY})
    repo = LlmRegistryRepository(session)
    report = SeedReport()
    for prompt in prompts:
        history = await repo.prompt_history(prompt.name)
        if not history:
            await repo.seed_live_prompt(
                prompt.name, prompt.version, prompt.text, code_revision=code_revision)
            report.seeded_prompts.append(prompt.name)
        elif all(row.hash != prompt.hash for row in history):
            if settings.env == "prod":
                live = next((row for row in history if row.status == "live"), None)
                log.warning("llm_registry.prod_code_drift", prompt=prompt.name,
                            code_hash=prompt.hash, live_hash=live.hash if live else None)
                continue
            await _code_draft(session, repo, prompt, code_revision)
            report.code_drafts.append(prompt.name)
    prices = (Decimal(str(settings.llm_input_cost_per_mtok_usd)),
              Decimal(str(settings.llm_output_cost_per_mtok_usd)))
    for op in Operation:
        if not await repo.model_history(op.value):
            await repo.seed_live_model(
                op.value, 1, deployment=settings.gpt_deployment, model=settings.gpt_model,
                temperature=0.0, prices=prices)
            report.seeded_models.append(op.value)
    return report


async def _code_draft(
    session: AsyncSession, repo: LlmRegistryRepository, prompt: Prompt,
    code_revision: str | None,
) -> None:
    note: str | None = None
    existing = await repo.draft_prompt(prompt.name)
    if existing is not None and existing.origin == "code":
        note = existing.note  # a replace in place keeps "replaces screen draft vN"
    if existing is not None and existing.origin != "code":
        await repo.discard_draft("prompt", existing.id)
        note = f"replaces {existing.origin} draft v{existing.version}"
        record_audit(
            session, action=DRAFT_DISCARDED, path=AuditPath.REGISTRY,
            subject_type=PROMPT_SUBJECT, subject_id=existing.id, user_id=None,
            actor_kind=ActorKind.SYSTEM,
            summary=f"Discarded the {existing.origin} draft v{existing.version} of "
                    f"prompt {prompt.name}: the code changed it",
            details={"prompt_name": prompt.name, "version": existing.version,
                     "origin": existing.origin, "code_revision": code_revision},
        )
    updated = existing is not None
    row = await repo.create_prompt_draft(
        prompt.name, prompt.text, origin="code", user_id=None, note=note,
        code_revision=code_revision)
    record_audit(
        session, action=CODE_DRAFT, path=AuditPath.REGISTRY,
        subject_type=PROMPT_SUBJECT, subject_id=row.id, user_id=None,
        actor_kind=ActorKind.SYSTEM,
        summary=f"Prompt {prompt.name} changed in code: draft v{row.version} "
                f"{'updated' if updated else 'created'}",
        details={"prompt_name": prompt.name, "version": row.version, "hash": row.hash,
                 "code_revision": code_revision},
    )
