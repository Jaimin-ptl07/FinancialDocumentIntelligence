"""The prompt and model registry's persistence (registry R1, #117; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.1).

Two version histories -- `llm_prompt_version` per prompt name,
`llm_model_config` per Operation -- each with at most one `live` and one
`draft` row (partial unique indexes, migration 0034). Rows come back as the
ORM objects (`PromptVersionRow`, `ModelConfigRow`), as the other repositories'
rows do.

The caller owns the transaction: this module flushes, never commits, so a
version and the Audit event that records it commit together.

Version numbers are monotonic per name: a new draft takes max(version)+1 over
ALL rows of its name. A discarded draft is kept (status `discarded`), so its
number is never reused. Seeding is the one
exception -- it inserts a `live` row at the code's own version (v0 included).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.identity.models import AppUser
from fdi.modules.jobs.models import ApiJob
from fdi.modules.llmops.models import ModelConfigRow, PromptVersionRow
from fdi.shared.llm.call import prompt_hash

RegistryKind = Literal["prompt", "model"]
Origin = Literal["seed", "screen", "code", "import"]
# (input, output) USD per million tokens; None when the price is unknown.
ModelPrices = tuple[Decimal | None, Decimal | None]


def _refuse_seed_origin(origin: str) -> None:
    if origin == "seed":
        raise ValueError("a draft cannot have origin 'seed': only seed_live_* write seed rows")


class DraftConflict(Exception):
    """A draft of a different origin already holds the name's one draft slot.
    The caller decides: discard it, or surface it to the owner (spec sec 5.9)."""


class InvalidTransition(ValueError):
    """The row's status does not allow the requested change (for example
    approving a retired version, or discarding one that is live)."""


class LlmRegistryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # --- reads -----------------------------------------------------------

    async def live_prompts(self) -> dict[str, PromptVersionRow]:
        rows = await self._s.scalars(
            select(PromptVersionRow).where(PromptVersionRow.status == "live")
        )
        return {r.prompt_name: r for r in rows}

    async def live_models(self) -> dict[str, ModelConfigRow]:
        rows = await self._s.scalars(
            select(ModelConfigRow).where(ModelConfigRow.status == "live")
        )
        return {r.operation: r for r in rows}

    async def prompt_history(self, name: str) -> list[PromptVersionRow]:
        """Every version of `name`, newest first."""
        rows = await self._s.scalars(
            select(PromptVersionRow)
            .where(PromptVersionRow.prompt_name == name)
            .order_by(PromptVersionRow.version.desc())
        )
        return list(rows)

    async def model_history(self, op: str) -> list[ModelConfigRow]:
        rows = await self._s.scalars(
            select(ModelConfigRow)
            .where(ModelConfigRow.operation == op)
            .order_by(ModelConfigRow.version.desc())
        )
        return list(rows)

    async def draft_prompt(self, name: str) -> PromptVersionRow | None:
        rows = await self._s.scalars(
            select(PromptVersionRow).where(
                PromptVersionRow.prompt_name == name, PromptVersionRow.status == "draft"
            )
        )
        return rows.first()

    async def draft_model(self, op: str) -> ModelConfigRow | None:
        rows = await self._s.scalars(
            select(ModelConfigRow).where(
                ModelConfigRow.operation == op, ModelConfigRow.status == "draft"
            )
        )
        return rows.first()

    async def prompt_by_id(self, row_id: str) -> PromptVersionRow | None:
        return await self._s.get(PromptVersionRow, row_id)

    async def model_by_id(self, row_id: str) -> ModelConfigRow | None:
        return await self._s.get(ModelConfigRow, row_id)

    async def prompt_version(self, name: str, version: int) -> PromptVersionRow | None:
        """Version `version` of `name`, whatever its status (a run's pin)."""
        rows = await self._s.scalars(
            select(PromptVersionRow).where(
                PromptVersionRow.prompt_name == name, PromptVersionRow.version == version
            )
        )
        return rows.first()

    async def model_version(self, op: str, version: int) -> ModelConfigRow | None:
        """Version `version` of `op`'s model config, whatever its status."""
        rows = await self._s.scalars(
            select(ModelConfigRow).where(
                ModelConfigRow.operation == op, ModelConfigRow.version == version
            )
        )
        return rows.first()

    async def models_retired_since(self, seconds: float) -> list[ModelConfigRow]:
        """Model configs retired within the last `seconds` (by the database
        clock; a retired row's `updated_at` is when it was retired)."""
        rows = await self._s.scalars(
            select(ModelConfigRow).where(
                ModelConfigRow.status == "retired",
                ModelConfigRow.updated_at
                >= func.clock_timestamp() - func.make_interval(0, 0, 0, 0, 0, 0, seconds),
            )
        )
        return list(rows)

    async def code_draft_prompt_names(self) -> list[str]:
        """Names with a pending draft the code produced (deploy-window check)."""
        rows = await self._s.scalars(
            select(PromptVersionRow.prompt_name).where(
                PromptVersionRow.status == "draft", PromptVersionRow.origin == "code"
            )
        )
        return sorted(rows)

    # --- drafts ----------------------------------------------------------

    async def create_prompt_draft(
        self,
        name: str,
        text: str,
        *,
        origin: Origin,
        user_id: str | None,
        note: str | None,
        code_revision: str | None = None,
    ) -> PromptVersionRow:
        """The next version of `name` as a draft -- or, when `name` already
        has a draft of the same `origin`, that draft with its content
        replaced (same id and version). A draft of another origin raises
        `DraftConflict`.

        The draft is locked (FOR UPDATE) before it is rewritten and must still
        be a draft then: an edit that read it before a concurrent approval or
        discard waits for that, then raises `InvalidTransition` -- it never
        rewrites a row that went live (or was discarded) meanwhile.

        `origin="seed"` raises ValueError: only `seed_live_prompt` writes
        seed rows (a draft claiming it would pass for the deploy's own)."""
        _refuse_seed_origin(origin)
        existing = await self.draft_prompt(name)
        if existing is not None:
            existing = await self._lock_draft(PromptVersionRow, existing.id)
            if existing.origin != origin:
                raise DraftConflict(f"{name} already has a {existing.origin} draft")
            existing.text = text
            existing.hash = prompt_hash(text)
            existing.note = note
            existing.code_revision = code_revision
            existing.created_by = user_id
            existing.updated_at = func.clock_timestamp()
            await self._s.flush()
            await self._s.refresh(existing)
            return existing
        version = await self._s.scalar(
            select(func.coalesce(func.max(PromptVersionRow.version), 0) + 1).where(
                PromptVersionRow.prompt_name == name
            )
        )
        assert version is not None
        row = PromptVersionRow(
            id=str(uuid.uuid4()), prompt_name=name, version=version, text=text,
            hash=prompt_hash(text), status="draft", origin=origin,
            code_revision=code_revision, note=note, created_by=user_id,
        )
        self._s.add(row)
        await self._s.flush()
        return row

    async def create_model_draft(
        self,
        op: str,
        *,
        deployment: str,
        model: str,
        temperature: float,
        prices: ModelPrices,
        user_id: str | None,
        note: str | None,
        origin: Origin = "screen",
    ) -> ModelConfigRow:
        """As `create_prompt_draft`, for an operation's model config
        (`origin="seed"` is `seed_live_model`'s alone: ValueError)."""
        _refuse_seed_origin(origin)
        existing = await self.draft_model(op)
        if existing is not None:
            existing = await self._lock_draft(ModelConfigRow, existing.id)
            if existing.origin != origin:
                raise DraftConflict(f"{op} already has a {existing.origin} draft")
            existing.deployment = deployment
            existing.model = model
            existing.temperature = temperature
            existing.input_usd_per_mtok, existing.output_usd_per_mtok = prices
            existing.note = note
            existing.created_by = user_id
            existing.updated_at = func.clock_timestamp()
            await self._s.flush()
            await self._s.refresh(existing)
            return existing
        version = await self._s.scalar(
            select(func.coalesce(func.max(ModelConfigRow.version), 0) + 1).where(
                ModelConfigRow.operation == op
            )
        )
        assert version is not None
        row = ModelConfigRow(
            id=str(uuid.uuid4()), operation=op, version=version, deployment=deployment,
            model=model, temperature=temperature, input_usd_per_mtok=prices[0],
            output_usd_per_mtok=prices[1], status="draft", origin=origin, note=note,
            created_by=user_id,
        )
        self._s.add(row)
        await self._s.flush()
        return row

    async def discard_draft(self, kind: RegistryKind, row_id: str) -> None:
        """Mark a draft `discarded` (kept, so its number is never reused)."""
        row = await self._require(kind, row_id)
        if row.status != "draft":
            raise InvalidTransition(f"only a draft can be discarded, not {row.status}")
        row.status = "discarded"
        await self._s.flush()

    # --- promotion -------------------------------------------------------

    async def make_live(
        self,
        kind: RegistryKind,
        row_id: str,
        *,
        user_id: str | None,
        eval_run_id: str | None,
    ) -> None:
        """Approve a DRAFT: retire the name's live row and make `row_id` live,
        recording who approved it and the eval that gated it (None for a
        review-only approval)."""
        row = await self._require(kind, row_id)
        if row.status != "draft":
            raise InvalidTransition(f"only a draft can be approved, not {row.status}")
        await self._swap_live(row)
        row.approved_by = user_id
        row.approved_at = func.now()
        row.eval_run_id = eval_run_id
        await self._s.flush()
        await self._s.refresh(row)

    async def rollback(self, kind: RegistryKind, row_id: str, *, user_id: str | None) -> None:
        """Make a RETIRED version live again (spec sec 5.5: no eval). Its
        original approver, approval time and eval stay as they were;
        `user_id` is for the caller's Audit event."""
        row = await self._require(kind, row_id)
        if row.status != "retired":
            raise InvalidTransition(
                f"only a retired version can be rolled back to, not {row.status}"
            )
        await self._swap_live(row)
        await self._s.flush()
        await self._s.refresh(row)

    async def _swap_live(self, row: PromptVersionRow | ModelConfigRow) -> None:
        """Retire the current live row of `row`'s name, then make `row` live
        (retire first, so the one-live index never sees two). The retired
        row's `updated_at` becomes its retired-at time (the spend cap prices
        a just-retired model config, `models_retired_since`)."""
        if isinstance(row, PromptVersionRow):
            await self._s.execute(
                update(PromptVersionRow)
                .where(PromptVersionRow.prompt_name == row.prompt_name,
                       PromptVersionRow.status == "live")
                .values(status="retired", updated_at=func.clock_timestamp())
            )
        else:
            await self._s.execute(
                update(ModelConfigRow)
                .where(ModelConfigRow.operation == row.operation,
                       ModelConfigRow.status == "live")
                .values(status="retired", updated_at=func.clock_timestamp())
            )
        row.status = "live"

    # --- seeding ---------------------------------------------------------

    async def seed_live_prompt(
        self, name: str, version: int, text: str, *, code_revision: str | None
    ) -> PromptVersionRow:
        """Insert `name` directly as `live` at the code's own `version`
        (seeding keeps the in-code numbering, v0 included)."""
        row = PromptVersionRow(
            id=str(uuid.uuid4()), prompt_name=name, version=version, text=text,
            hash=prompt_hash(text), status="live", origin="seed",
            code_revision=code_revision,
        )
        self._s.add(row)
        await self._s.flush()
        return row

    async def seed_live_model(
        self,
        op: str,
        version: int,
        *,
        deployment: str,
        model: str,
        temperature: float,
        prices: ModelPrices,
    ) -> ModelConfigRow:
        row = ModelConfigRow(
            id=str(uuid.uuid4()), operation=op, version=version, deployment=deployment,
            model=model, temperature=temperature, input_usd_per_mtok=prices[0],
            output_usd_per_mtok=prices[1], status="live", origin="seed",
        )
        self._s.add(row)
        await self._s.flush()
        return row

    # --- an eval's progress (R3.10) --------------------------------------

    async def finished_eval_items(self, eval_id: str, *, job_kind: str) -> int:
        """How many of eval `eval_id`'s plan items have both their live AND
        draft child jobs (API jobs of kind `job_kind`) finished: one aggregate
        over the eval's child jobs. A read join on `api_job` (Option 1)."""
        item = ApiJob.params["item_id"].astext
        side = ApiJob.params["side"].astext
        finished = (
            select(item).where(
                ApiJob.kind == job_kind, ApiJob.params["eval_id"].astext == eval_id,
                side.is_not(None), ApiJob.status.in_(("succeeded", "failed")))
            .group_by(item).having(func.count(func.distinct(side)) == 2)
            .subquery())
        done = await self._s.scalar(select(func.count()).select_from(finished))
        return int(done or 0)

    # --- promotion between environments (R5 Task 5.3, spec sec 5.8) ------

    async def approved_versions(
        self, since: datetime | None
    ) -> list[PromptVersionRow | ModelConfigRow]:
        """Every version APPROVED in this environment (live or retired, origin
        screen, code or import -- never a seed row: each environment seeds
        itself), approved at or after `since`, oldest approval first."""
        out: list[PromptVersionRow | ModelConfigRow] = []
        out.extend(await self._approved(PromptVersionRow, since))
        out.extend(await self._approved(ModelConfigRow, since))
        return sorted(out, key=_approval_order)

    async def _approved[R: (PromptVersionRow, ModelConfigRow)](
        self, model: type[R], since: datetime | None
    ) -> list[R]:
        stmt = select(model).where(
            model.status.in_(("live", "retired")),
            model.origin.in_(("screen", "code", "import")),
            model.approved_at.is_not(None))
        if since is not None:
            stmt = stmt.where(model.approved_at >= since)
        return list(await self._s.scalars(stmt))

    async def insert_imported(
        self, row: PromptVersionRow | ModelConfigRow, *, live: bool
    ) -> None:
        """Add a promoted version AT ITS OWN version number (origin `import`;
        the importer never renumbers: a promoted version keeps its name,
        number and hash in every environment, which is what lets traces and
        ledgers of both refer to the same version). `live` retires the name's
        current live row first; else the row is stored `retired` (a later
        version in the same import supersedes it)."""
        row.origin = "import"
        row.status = "retired"
        self._s.add(row)
        await self._s.flush()
        if live:
            await self._swap_live(row)
            await self._s.flush()

    # --- the accounts a version names (Option 1: read-only, identity's app_user) --

    async def emails_of(self, user_ids: Collection[str]) -> dict[str, str]:
        """{user id: email} of `user_ids` (the creators and approvers a
        version names), in one query."""
        found = await self._s.execute(
            select(AppUser.id, AppUser.email).where(AppUser.id.in_(user_ids)))
        return dict(found.tuples().all())

    async def user_ids_by_email(self, emails: Collection[str]) -> dict[str, str]:
        """{email: user id} of the local accounts with `emails` (a promoted
        version's approver, matched here by email)."""
        found = await self._s.execute(
            select(AppUser.email, AppUser.id).where(AppUser.email.in_(emails)))
        return dict(found.tuples().all())

    # --- internals -------------------------------------------------------

    async def _lock_draft[R: (PromptVersionRow, ModelConfigRow)](
        self, model: type[R], row_id: str
    ) -> R:
        """`row_id` locked FOR UPDATE and re-read; `InvalidTransition` unless
        it is (still) a draft."""
        row = (await self._s.scalars(
            select(model).where(model.id == row_id)
            .with_for_update().execution_options(populate_existing=True))).first()
        if row is None or row.status != "draft":
            status = "gone" if row is None else row.status
            raise InvalidTransition(f"the draft changed while being edited: it is {status} now")
        return row

    async def _require(
        self, kind: RegistryKind, row_id: str
    ) -> PromptVersionRow | ModelConfigRow:
        row: PromptVersionRow | ModelConfigRow | None
        if kind == "prompt":
            row = await self._s.get(PromptVersionRow, row_id)
        else:
            row = await self._s.get(ModelConfigRow, row_id)
        if row is None:
            raise LookupError(f"no {kind} version {row_id}")
        return row


def _approval_order(row: PromptVersionRow | ModelConfigRow) -> tuple[datetime, str]:
    assert row.approved_at is not None  # `approved_versions` selects approved rows only
    return (row.approved_at, row.id)
