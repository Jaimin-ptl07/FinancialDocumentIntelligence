"""The registry gate (registry R4, #120; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.5):
`approve` (a draft goes live only on its latest eval having passed on fresh
evidence, or on review alone for a review-only operation), `rollback` (a
retired version, no eval) and `discard`. Each writes an Audit event; approve
and rollback NOTIFY. They flush, never commit: the caller owns the
transaction.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

import structlog
from sqlalchemy import ColumnElement, Interval, func, literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.audit import record_audit
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.identity import is_admin
from fdi.modules.llmops.domain.gate import EVAL_FOR, is_stale, prompts_of
from fdi.modules.llmops.models import LlmEvalRun, ModelConfigRow, PromptVersionRow
from fdi.modules.llmops.repository import LlmRegistryRepository, RegistryKind
from fdi.modules.llmops.services.registry.resolver import notify
from fdi.modules.llmops.services.registry.rules import (
    MODEL_SUBJECT,
    PROMPT_SUBJECT,
    draft_fingerprint,
    operation_for,
    validate_model_config,
)
from fdi.platform.config import Settings, get_settings
from fdi.shared.llm.call import Operation

log = structlog.get_logger(__name__)

# --- the gate: approve, roll back, discard (R4) ----------------------------

APPROVED: Final = "llm_registry.approved"
ROLLED_BACK: Final = "llm_registry.rolled_back"
DISCARDED: Final = "llm_registry.discarded"
CONCURRENT: Final = "live changed concurrently"


class GateRefused(Exception):
    """The registry gate refused a change of live (spec sec 5.5); `reason`
    says why, in words the admin screen can show. There is no override."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NotAdmin(PermissionError):
    """The user may not change the registry (an admin-only act; a 403, where
    `GateRefused` is a 409)."""


# The partial unique indexes that allow one live row per name (migration 0034).
ONE_LIVE_INDEXES: Final = frozenset(
    {"uq_llm_prompt_version_one_live", "uq_llm_model_config_one_live"})


# The ONE prod refusal (spec sec 5.8): the gate functions and the drafting
# and eval routes all answer with it.
PROD_REFUSAL: Final = "drafting is done on local; promote with registry-export/import"
# The longest one eval may take, from its row's `created_at` (R4 final review
# I2): items x the per-item wait could otherwise hold a job slot and both
# agent slots for a day. A full S1 eval (about 100 items, two runs each,
# minutes per run) fits in 4 hours. The ONE source of the deadline (Task
# 5.0): the worker fails an eval that runs past it (`llm_eval.run_eval`),
# `start_eval` reaps a row still queued or running past it -- and stops
# counting it as the eval in flight -- and the gate reads such a row as
# failed with `ABANDONED`, never as still running.
EVAL_DEADLINE_SECONDS: Final = 4 * 3_600.0
ABANDONED: Final = "abandoned (deadline passed)"
# An eval run in one of these is not finished (yet).
UNFINISHED: Final = ("queued", "running")


def eval_past_deadline() -> ColumnElement[bool]:
    """SQL: the `llm_eval_run` row was created more than
    `EVAL_DEADLINE_SECONDS` ago (by the database clock)."""
    return LlmEvalRun.created_at <= func.now() - literal(
        timedelta(seconds=EVAL_DEADLINE_SECONDS), Interval)


def _refuse_in_prod(settings: Settings | None) -> None:
    """Spec sec 5.8: prod takes rollbacks and promotions only; approving or
    discarding a draft happens in local and is promoted."""
    if (settings or get_settings()).env == "prod":
        raise GateRefused(PROD_REFUSAL)


async def approve(
    session: AsyncSession,
    *,
    kind: RegistryKind,
    row_id: str,
    user_id: str,
    note: str | None,
    settings: Settings | None = None,
) -> None:
    """Make the draft `row_id` live (spec sec 5.5), retiring the previous live
    row, when the gate allows it; else `GateRefused`. `NotAdmin` when the
    user is not an admin, `LookupError` when no such row exists.

    Refused when the row is not a draft; a model config fails
    `validate_model_config` (review-only operations too); or the draft's
    operation has an eval (`EVAL_FOR`) and the draft's LATEST eval run is
    missing, still running, or did not pass, or its evidence is stale
    (`is_stale`, spec sec 5.4: live's prompt or model versions for the
    operation, or the draft's fingerprint, changed since the eval recorded
    them). A review-only operation approves without an eval.

    The draft row and the operation's live rows are locked (FOR UPDATE)
    while the evidence is checked, and live is read twice: a concurrent
    approval or rollback that moved live while this waited is refused by
    that double read ("live changed concurrently"), or seen as stale. The
    one-live index is the last line only when the name has no live row at
    all (nothing to lock) -- either way, never two live rows.

    Writes the `llm_registry.approved` Audit event and NOTIFYs the resolvers
    (delivered on commit). Flushes, never commits: the caller owns the
    transaction, so the new live row, its Audit event and the NOTIFY commit
    together. Refused in prod (`PROD_REFUSAL`, spec sec 5.8)."""
    await _require_admin(session, user_id, "approve")
    _refuse_in_prod(settings)
    row = await _locked_row(session, kind, row_id)
    if row is None:
        raise LookupError(f"no {kind} version {row_id}")
    if row.status != "draft":
        raise GateRefused(f"only a draft can be approved; this version is {row.status}")
    _check_model_config(kind, row)
    op = operation_for(kind, row)
    if op is None:
        raise GateRefused(f"{kind} {_name(kind, row)!r} serves no known operation")
    live_now = await _live_versions(session, op)
    eval_run_id: str | None = None
    if EVAL_FOR.get(op) is not None:
        gate = await _eval_gate(session, kind, row, op, live_now)
        if gate.problem is not None:
            raise GateRefused(gate.problem)
        eval_run_id = gate.eval_id
    name = _name(kind, row)
    previous = live_now.get(f"{kind}:{name}")
    repo = LlmRegistryRepository(session)
    await _swap(session, lambda: repo.make_live(
        kind, row.id, user_id=user_id, eval_run_id=eval_run_id))
    record_audit(
        session, action=APPROVED, path=AuditPath.REGISTRY, subject_type=_subject(kind),
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Approved {kind} {name} v{row.version}"
                + (f" (was v{previous})" if previous is not None else "")
                + (f" on eval {eval_run_id}" if eval_run_id else ", review only"),
        details={"kind": kind, "name": name, "operation": op.value,
                 "versions": {"approved": row.version, "previous_live": previous},
                 "eval_run_id": eval_run_id, "note": note},
    )
    await notify(session)


async def rollback(
    session: AsyncSession,
    *,
    kind: RegistryKind,
    name_or_op: str,
    version: int,
    user_id: str,
) -> None:
    """Make the RETIRED `version` of prompt `name_or_op` (kind "prompt") or of
    operation `name_or_op`'s model config (kind "model") live again, retiring
    the current live row. No eval (spec sec 5.5: it was live before); a model
    config is still checked by `validate_model_config` first. `GateRefused`
    when refused (not retired, a bad model config, a name no operation uses,
    a concurrent change), `NotAdmin` for a non-admin, `LookupError` when
    there is no such version.

    Writes `llm_registry.rolled_back` and NOTIFYs; flushes, never commits
    (the caller owns the transaction)."""
    await _require_admin(session, user_id, "roll back")
    if kind == "prompt":
        row: PromptVersionRow | ModelConfigRow | None = (await session.scalars(
            select(PromptVersionRow).where(PromptVersionRow.prompt_name == name_or_op,
                                           PromptVersionRow.version == version)
            .with_for_update().execution_options(populate_existing=True))).first()
    else:
        row = (await session.scalars(
            select(ModelConfigRow).where(ModelConfigRow.operation == name_or_op,
                                         ModelConfigRow.version == version)
            .with_for_update().execution_options(populate_existing=True))).first()
    if row is None:
        raise LookupError(f"no {kind} {name_or_op} v{version}")
    if row.status != "retired":
        raise GateRefused(
            f"only a retired version can be rolled back to; v{version} is {row.status}")
    _check_model_config(kind, row)
    op = operation_for(kind, row)
    if op is None:
        raise GateRefused(f"{kind} {name_or_op!r} serves no known operation")
    live_now = await _live_versions(session, op)
    previous = live_now.get(f"{kind}:{name_or_op}")
    repo = LlmRegistryRepository(session)
    target = row.id
    await _swap(session, lambda: repo.rollback(kind, target, user_id=user_id))
    record_audit(
        session, action=ROLLED_BACK, path=AuditPath.REGISTRY, subject_type=_subject(kind),
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Rolled {kind} {name_or_op} back to v{version}"
                + (f" (was v{previous})" if previous is not None else ""),
        details={"kind": kind, "name": name_or_op,
                 "versions": {"restored": version, "previous_live": previous}},
    )
    await notify(session)


async def discard(
    session: AsyncSession,
    *,
    kind: RegistryKind,
    row_id: str,
    user_id: str,
    settings: Settings | None = None,
) -> None:
    """Discard the draft `row_id` (kept as `discarded`, so its number is never
    reused). Keyed by row id, as `approve` is: a draft is one row. Refused
    (`GateRefused`) for a row that is not a draft, `NotAdmin` for a
    non-admin;
    `LookupError` when there is no such row. Writes `llm_registry.discarded`.
    No NOTIFY: a draft is never served, so live did not change. Flushes,
    never commits (the caller owns the transaction). Refused in prod
    (`PROD_REFUSAL`, spec sec 5.8)."""
    await _require_admin(session, user_id, "discard")
    _refuse_in_prod(settings)
    row = await _locked_row(session, kind, row_id)
    if row is None:
        raise LookupError(f"no {kind} version {row_id}")
    if row.status != "draft":
        raise GateRefused(f"only a draft can be discarded; this version is {row.status}")
    await LlmRegistryRepository(session).discard_draft(kind, row.id)
    name = _name(kind, row)
    record_audit(
        session, action=DISCARDED, path=AuditPath.REGISTRY, subject_type=_subject(kind),
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Discarded the {kind} {name} draft v{row.version}",
        details={"kind": kind, "name": name, "version": row.version, "origin": row.origin},
    )


def _subject(kind: RegistryKind) -> str:
    return PROMPT_SUBJECT if kind == "prompt" else MODEL_SUBJECT


def _name(kind: RegistryKind, row: Any) -> str:
    return str(row.prompt_name if kind == "prompt" else row.operation)


async def _require_admin(session: AsyncSession, user_id: str, what: str) -> None:
    if not await is_admin(session, user_id):
        raise NotAdmin(f"only an admin may {what} a registry version")


async def _locked_row(session: AsyncSession, kind: RegistryKind, row_id: str
                      ) -> PromptVersionRow | ModelConfigRow | None:
    """The row, locked FOR UPDATE and re-read (a concurrent change that
    committed while this waited is what is checked)."""
    if kind == "prompt":
        return (await session.scalars(
            select(PromptVersionRow).where(PromptVersionRow.id == row_id)
            .with_for_update().execution_options(populate_existing=True))).first()
    return (await session.scalars(
        select(ModelConfigRow).where(ModelConfigRow.id == row_id)
        .with_for_update().execution_options(populate_existing=True))).first()


def _check_model_config(kind: RegistryKind, row: Any) -> None:
    if kind == "model" and (problems := validate_model_config(row)):
        raise GateRefused("the model config cannot go live: " + "; ".join(problems))


@dataclass(frozen=True)
class GateStatus:
    """Where a draft stands at the gate, read without locks and without
    raising (R5's `GET /operations`, R6's screen). `approve` decides with the
    same logic (`_eval_gate`) under its locks.

    `eval_needed`: the operation is gated by an eval (`EVAL_FOR`); False for
    a review-only one. `latest_eval_*`: the draft's latest eval run, if any.
    `passed`: that run passed. `fresh`: its evidence still matches live and
    the draft (None when there is no finished run to judge). `problems`:
    why `approve` would refuse now -- empty when it would approve."""

    eval_needed: bool
    latest_eval_id: str | None
    latest_eval_status: str | None
    passed: bool
    fresh: bool | None
    problems: tuple[str, ...]

    @property
    def approvable(self) -> bool:
        return not self.problems


@dataclass(frozen=True)
class _EvalGate:
    eval_id: str | None
    status: str | None
    passed: bool
    fresh: bool | None
    problem: str | None


async def gate_status(session: AsyncSession, kind: RegistryKind, row: Any, *,
                      settings: Settings | None = None) -> GateStatus:
    """`approve`'s verdict on `row`, as data (see `GateStatus`). Reads only:
    no locks, no NOTIFY, never raises for a refusal. In prod `approve`
    refuses every draft (`PROD_REFUSAL`, spec sec 5.8), so the problems
    say so first -- the eval half is still reported, for the screen."""
    problems: list[str] = []
    if (settings or get_settings()).env == "prod":
        problems.append(PROD_REFUSAL)
    if row.status != "draft":
        problems.append(f"only a draft can be approved; this version is {row.status}")
    if kind == "model" and (config := validate_model_config(row)):
        problems.append("the model config cannot go live: " + "; ".join(config))
    op = operation_for(kind, row)
    if op is None:
        problems.append(f"{kind} {_name(kind, row)!r} serves no known operation")
        return GateStatus(False, None, None, False, None, tuple(problems))
    if EVAL_FOR.get(op) is None:
        return GateStatus(False, None, None, False, None, tuple(problems))
    gate = await _eval_gate(session, kind, row, op,
                            await _read_live_versions(session, op, lock=False))
    if gate.problem is not None:
        problems.append(gate.problem)
    return GateStatus(True, gate.eval_id, gate.status, gate.passed, gate.fresh,
                      tuple(problems))


async def _live_versions(session: AsyncSession, op: Operation) -> dict[str, int]:
    """Live's versions for `op` now, flat (`prompt:<name>`, `model:<op>`), as
    the eval job records them (`llm_eval_run.versions["live_versions"]`).
    The rows stay locked until the caller's transaction ends.

    Read twice: a lock wait on a row another transaction is moving off live
    returns without the row that took its place (it was not live in that
    statement's snapshot), so a second read, after the wait, sees what is
    live now. When the two differ, live moved under us: `GateRefused`."""
    first = await _read_live_versions(session, op)
    now = await _read_live_versions(session, op)
    if now != first:
        raise GateRefused(CONCURRENT)
    return now


async def _read_live_versions(session: AsyncSession, op: Operation, *,
                              lock: bool = True) -> dict[str, int]:
    pstmt = select(PromptVersionRow).where(
        PromptVersionRow.prompt_name.in_(prompts_of(op)), PromptVersionRow.status == "live"
    ).order_by(PromptVersionRow.prompt_name)
    prompts = await session.scalars(pstmt.with_for_update() if lock else pstmt)
    flat = {f"prompt:{r.prompt_name}": r.version for r in prompts}
    mstmt = select(ModelConfigRow).where(
        ModelConfigRow.operation == op.value, ModelConfigRow.status == "live")
    models = await session.scalars(mstmt.with_for_update() if lock else mstmt)
    flat |= {f"model:{r.operation}": r.version for r in models}
    return flat


async def _eval_gate(session: AsyncSession, kind: RegistryKind, row: Any, op: Operation,
                     live_now: Mapping[str, int]) -> _EvalGate:
    """The draft's latest eval run judged against `live_now`: `problem` is
    why it does not let the draft through (None when it passed on evidence
    that is still fresh). The one implementation of the eval half of the
    gate -- `approve` raises the problem, `gate_status` reports it.

    A run still queued or running past `EVAL_DEADLINE_SECONDS` is dead (its
    worker is gone; `start_eval` reaps it): it reads as failed with
    `ABANDONED`, never as still running."""
    found = (await session.execute(
        select(LlmEvalRun, eval_past_deadline().label("dead"))
        .where(LlmEvalRun.draft_row_id == row.id, LlmEvalRun.kind == kind)
        .order_by(LlmEvalRun.created_at.desc(), LlmEvalRun.id.desc()).limit(1))).first()
    if found is None:
        return _EvalGate(None, None, False, None,
                         f"no eval of this draft: {op.value} is gated by an eval; run one")
    latest, dead = found
    if latest.status in UNFINISHED:
        if not dead:
            return _EvalGate(latest.id, latest.status, False, None, "eval still running")
        return _EvalGate(latest.id, "failed", False, None,
                         f"the latest eval did not pass ({ABANDONED}); there is no override")
    verdict = latest.verdict or {}
    passed = latest.status == "passed" and verdict.get("passed") is True
    recorded = latest.versions or {}
    then = recorded.get("live_versions")
    fingerprint = recorded.get("draft_fingerprint")
    if not isinstance(then, Mapping) or not isinstance(fingerprint, str):
        fresh = False
        stale_why = ("the eval evidence is stale: the eval recorded no versions; "
                     "run a fresh eval")
    else:
        eval_versions = {str(k): v for k, v in then.items() if isinstance(v, int)}
        fresh = not is_stale(eval_versions, live_now, fingerprint, draft_fingerprint(kind, row))
        stale_why = ("the eval evidence is stale: live or the draft changed since "
                     "the eval; run a fresh eval")
    if not passed:
        drops = verdict.get("drops")
        why = latest.error or ("; ".join(str(d) for d in drops)
                               if isinstance(drops, list) and drops else "regressed")
        return _EvalGate(latest.id, latest.status, False, fresh,
                         f"the latest eval did not pass ({why}); there is no override")
    if not fresh:
        return _EvalGate(latest.id, latest.status, True, False, stale_why)
    return _EvalGate(latest.id, latest.status, True, True, None)


async def _swap(session: AsyncSession, change: Callable[[], Awaitable[None]]) -> None:
    """Run a repository change of live in a savepoint: a concurrent change
    that the one-live index catches becomes `GateRefused`, and the caller's
    transaction stays usable. Any other integrity error is re-raised."""
    try:
        async with session.begin_nested():
            await change()
    except IntegrityError as exc:
        if _constraint_name(exc) not in ONE_LIVE_INDEXES:
            raise
        log.warning("llm_registry.live_changed_concurrently", error=repr(exc.orig))
        raise GateRefused(CONCURRENT) from exc


def _constraint_name(exc: IntegrityError) -> str | None:
    """The violated constraint's name: on the driver error the DBAPI adapter
    wraps (asyncpg's `constraint_name`), or on the adapter itself."""
    for err in (exc.orig, getattr(exc.orig, "__cause__", None)):
        name = getattr(err, "constraint_name", None)
        if isinstance(name, str):
            return name
    return None
