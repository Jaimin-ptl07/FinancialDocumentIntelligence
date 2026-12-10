"""Pinning both sides of an eval and recording the versions they run."""

from __future__ import annotations

from collections.abc import Mapping

from fdi.modules.evaluation.services.llm_eval.common import (
    EvalFailed,
    EvalKind,
    EvalServices,
    _Eval,
    log,
)
from fdi.modules.evaluation.services.llm_eval.start import _draft_row
from fdi.modules.llmops import (
    LlmEvalRunRepository,
    Overrides,
    PinnedVersions,
    draft_fingerprint,
)
from fdi.modules.llmops.domain.gate import prompts_of
from fdi.shared.llm.call import Operation


async def _prepare(services: EvalServices, eval_id: str, kind: EvalKind, draft_row_id: str,
                   op: Operation, plan: Mapping[str, object], include_judge: bool,
                   owner: str, api_job_id: str | None) -> _Eval:
    """Pin both sides and record the exact versions they will run."""
    async with services.session_factory() as s:
        draft = await _draft_row(s, kind, draft_row_id)
        if draft is not None:
            s.expunge(draft)  # a snapshot: the rollback below must not expire it
        await s.rollback()
    if draft is None or draft.status != "draft":
        raise EvalFailed(f"the {kind} draft {draft_row_id} is no longer a draft")
    # A fresh read, never the resolver's cache: an eval must not start on
    # versions live already left (R4 final review M3).
    services.registry.on_notify()
    live = await services.registry.pin()
    if live.source != "registry":
        log.warning("llm_eval.live_side_degraded", eval_id=eval_id, source=live.source)
        raise EvalFailed("live side degraded")
    overrides = (Overrides(prompt_ids={draft.prompt_name: draft.id}, model_ids={})
                 if kind == "prompt"
                 else Overrides(prompt_ids={}, model_ids={draft.operation: draft.id}))
    try:
        draft_pin = await services.registry.pin_with_overrides(overrides)
    except Exception as exc:  # noqa: BLE001 -- a bad or unreadable draft fails the eval
        raise EvalFailed(f"the draft could not be pinned: {type(exc).__name__}: {exc}") from exc
    ev = _Eval(id=eval_id, kind=kind, operation=op, plan=plan, include_judge=include_judge,
               owner=owner, api_job_id=api_job_id, draft=draft, live=live,
               draft_pin=draft_pin, overrides=overrides)
    async with services.session_factory() as s:
        repo = LlmEvalRunRepository(s)
        row = await repo.get(eval_id)
        assert row is not None
        repo.set_versions(row, _versions(ev, services.code_revision,
                                         draft_fingerprint(kind, draft)))
        await s.commit()
    return ev


def _side_versions(pin: PinnedVersions, op: Operation) -> dict[str, dict[str, int]]:
    model = pin.model(op)
    return {"prompts": {n: pin.prompts[n].version for n in prompts_of(op) if n in pin.prompts},
            "models": {op.value: model.version} if model is not None else {}}


def _versions(ev: _Eval, code_revision: str | None, fingerprint: str) -> dict[str, object]:
    """Both sides' prompt and model versions for the operation, the code
    revision and the draft's fingerprint. `live_versions` is live's, flat
    (`prompt:<name>`, `model:<operation>`): what Task 4.3's `is_stale`
    compares with live now."""
    live = _side_versions(ev.live, ev.operation)
    flat = {f"prompt:{n}": v for n, v in live["prompts"].items()}
    flat |= {f"model:{o}": v for o, v in live["models"].items()}
    return {"operation": ev.operation.value, "draft_kind": ev.kind,
            "draft_row_id": str(ev.draft.id), "draft_version": ev.draft.version,
            "live": live, "draft": _side_versions(ev.draft_pin, ev.operation),
            "live_versions": flat, "code_revision": code_revision,
            "draft_fingerprint": fingerprint}
