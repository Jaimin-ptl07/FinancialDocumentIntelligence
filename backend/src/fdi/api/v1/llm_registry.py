"""`/api/v1/admin/llm-registry`: the prompt and model registry's admin API
(LLMOps Phase 2 R5, #121; spec
docs/superpowers/specs/2026-12-02-prompt-model-registry-design.md sec 5.5 to
5.8).

Admin only: every route takes `AdminUserDep` (403 unless `app_user.is_admin`).
The routes are thin: the gate (`fdi.pipeline.llm_registry`: approve, discard,
rollback, `gate_status`) and the eval (`fdi.pipeline.llm_eval.start_eval`)
decide; a route maps their refusals to HTTP -- `NotAdmin` 403, `LookupError`
404, `GateRefused` / `InvalidTransition` / `DraftConflict` / `EvalRejected`
409 with the reason as the detail -- and commits.

* A prompt draft's text must hold something other than whitespace and be at
  most `MAX_PROMPT_CHARS` characters (422, never stored).
* A model draft without prices takes `known_prices(model)` and says as of
  when (`prices_as_of`); an unknown model must be priced (422). Its fields
  must pass `validate_model_config` (422 with the problems).
* `FDI_ENV=prod` refuses drafting, evals, approval and discard (409,
  `PROD_REFUSAL`: "drafting is done on local; promote with
  registry-export/import", spec sec 5.8). Rollback stays allowed. Promotion
  is an operator step (`fdi-agent registry-export` / `registry-import`), not
  a route.

Every change writes one Audit event on the `registry` path.
"""

import asyncio
import difflib
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Annotated, Any, Literal

import openai
from fastapi import APIRouter, HTTPException, Path, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from fdi.api.audit import audited
from fdi.api.deps import AdminUserDep, AgentClientDep, JobDispatcherDep, SessionDep
from fdi.core.audit import ActorKind, AuditPath
from fdi.core.llm_call import CallMeta, ModelChoice, Operation
from fdi.core.llm_gate import EVAL_FOR, MAX_PROMPT_CHARS, PROMPT_OPERATION, prompts_of
from fdi.core.model_prices import KNOWN_PRICES, PRICES_AS_OF, known_prices
from fdi.core.pricing import LlmCallUsage
from fdi.pipeline.agent_runs import LLM_EVAL_JOB
from fdi.pipeline.llm_eval import (
    EVAL_STARTED,
    EvalRejected,
    operation_of,
    plan_and_estimate,
    remaining_cap_inr,
    start_eval,
)
from fdi.pipeline.llm_registry import (
    APPROVED,
    DEPLOYMENT_PATTERN,
    DISCARDED,
    MODEL_SUBJECT,
    PROD_REFUSAL,
    PROMPT_SUBJECT,
    ROLLED_BACK,
    GateRefused,
    GateStatus,
    NotAdmin,
    approve,
    discard,
    gate_status,
    rollback,
    validate_model_config,
)
from fdi.platform.config import Settings, get_settings
from fdi.platform.db.audit_repository import record_audit
from fdi.platform.db.llm_registry_repository import (
    DraftConflict,
    InvalidTransition,
    LlmRegistryRepository,
)
from fdi.platform.db.models import (
    ApiJob,
    AppUser,
    LlmEvalRun,
    ModelConfigRow,
    PromptVersionRow,
)
from fdi.platform.db.repository import RegistryRepository
from fdi.platform.model_policy import ModelCallFailed, error_kind

router = APIRouter(prefix="/admin/llm-registry", tags=["llm-registry"])

DRAFT_SAVED = "llm_registry.draft_saved"
TEST_CALLED = "llm_registry.test_call"
TEST_CALL_SOURCE = "registry_test"
TEST_PROMPT = "Reply with OK"
# One trivial tool, offered (not required) with the probe: a deployment that
# cannot do tool calls refuses the request, which the eval would hit later
# at a price (spec sec 5.6).
PROBE_TOOL: dict[str, object] = {
    "type": "function",
    "function": {"name": "noop", "description": "Does nothing. Do not call it.",
                 "parameters": {"type": "object", "properties": {}}},
}
MAX_NOTE_CHARS = 2_000
# llm_model_config's deployment and model are varchar(64); prices numeric(10, 4).
MAX_NAME_CHARS = 64
MAX_PRICE = 100_000
PRICE_PLACES = Decimal("0.0001")
UNKNOWN_MODEL = "prices are required for an unknown model"

Kind = Literal["prompt", "model"]
KindPath = Annotated[Kind, Path(description="`prompt` or `model`")]
_REVIEW_ONLY = frozenset(op.value for op, plan in EVAL_FOR.items() if plan is None)
_Refusal = (NotAdmin, LookupError, GateRefused, InvalidTransition, DraftConflict,
            EvalRejected)


# --------------------------------------------------------------------------
# Bodies
# --------------------------------------------------------------------------


class GateOut(BaseModel):
    """Where a draft stands at the gate now (`gate_status`): `approvable`
    when approve would let it through; `problems` say why not."""

    approvable: bool
    problems: list[str]
    eval_needed: bool
    latest_eval_id: str | None
    latest_eval_status: str | None
    passed: bool
    fresh: bool | None


class DraftSummaryOut(BaseModel):
    kind: Kind
    name: str
    version: int
    origin: str
    note: str | None
    code_revision: str | None
    created_by: str | None
    updated_at: datetime
    gate: GateOut


class LivePromptOut(BaseModel):
    name: str
    version: int
    hash: str


class LiveModelOut(BaseModel):
    deployment: str
    model: str
    version: int
    temperature: float
    input_usd_per_mtok: float | None
    output_usd_per_mtok: float | None


class OperationOut(BaseModel):
    """One Operation: its live prompt(s) and model config, its drafts, and
    whether an eval gates it (`review_only` False) or review alone does."""

    operation: str
    review_only: bool
    eval_kind: Literal["s1", "fog"] | None
    prompts: list[LivePromptOut]
    model: LiveModelOut | None
    drafts: list[DraftSummaryOut]


class PromptVersionOut(BaseModel):
    """A prompt version. `text` is given for the live version and the draft;
    history rows leave it out."""

    id: str
    prompt_name: str
    version: int
    hash: str
    status: str
    origin: str
    note: str | None
    code_revision: str | None
    created_by: str | None
    approved_by: str | None
    approved_at: datetime | None
    eval_run_id: str | None
    created_at: datetime
    updated_at: datetime
    created_by_email: str | None = None
    approved_by_email: str | None = None
    # A version imported from another environment: the approval evidence it
    # carried (spec sec 5.8); None for one approved here.
    promotion_evidence: dict[str, Any] | None = None
    text: str | None = None


class PromptDetailOut(BaseModel):
    """A prompt's live version, draft and history, and the draft's line
    diff against live (unified, None when there is no draft)."""

    name: str
    operation: str | None
    review_only: bool
    live: PromptVersionOut | None
    draft: PromptVersionOut | None
    diff: str | None
    gate: GateOut | None
    history: list[PromptVersionOut]


class ModelConfigOut(BaseModel):
    id: str
    operation: str
    version: int
    deployment: str
    model: str
    temperature: float
    input_usd_per_mtok: float | None
    output_usd_per_mtok: float | None
    status: str
    origin: str
    note: str | None
    created_by: str | None
    approved_by: str | None
    approved_at: datetime | None
    eval_run_id: str | None
    created_at: datetime
    updated_at: datetime
    created_by_email: str | None = None
    approved_by_email: str | None = None
    promotion_evidence: dict[str, Any] | None = None


class ModelDetailOut(BaseModel):
    operation: str
    review_only: bool
    live: ModelConfigOut | None
    draft: ModelConfigOut | None
    gate: GateOut | None
    history: list[ModelConfigOut]


class ModelDraftSavedOut(BaseModel):
    """The saved model draft; `prices_as_of` is the date of the known list
    prices it was given, None when the prices were the caller's."""

    draft: ModelConfigOut
    prices_as_of: str | None


class PromptDraftIn(BaseModel):
    text: str = Field(max_length=MAX_PROMPT_CHARS)
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("the prompt text must not be empty or only whitespace")
        return value


class ModelDraftIn(BaseModel):
    """Prices are USD per 1M tokens; omitted, the known list prices of
    `model` are used (an unknown model must be priced)."""

    deployment: str = Field(pattern=DEPLOYMENT_PATTERN)
    model: str = Field(max_length=MAX_NAME_CHARS)
    temperature: float
    # At most 4 decimal places (llm_model_config's numeric(10, 4)), so what is
    # stored is exactly what was entered.
    input_usd_per_mtok: Decimal | None = Field(default=None, le=MAX_PRICE, decimal_places=4)
    output_usd_per_mtok: Decimal | None = Field(default=None, le=MAX_PRICE, decimal_places=4)
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)


class EvalIn(BaseModel):
    include_judge: bool = False


class EvalAcceptedOut(BaseModel):
    eval_id: str
    estimate_inr: float


class EvalRunOut(BaseModel):
    """One eval run of a draft: what it ran, its outcome and its spend."""

    id: str
    kind: Kind
    draft_row_id: str
    operation: str
    status: str
    include_judge: bool
    plan: dict[str, Any]
    versions: dict[str, Any] | None
    verdict: dict[str, Any] | None
    scores: dict[str, Any] | None
    error: str | None
    estimate_inr: float | None
    cost_inr: float | None
    report_key: str | None
    created_by: str | None
    created_at: datetime
    finished_at: datetime | None
    # Progress: the plan's items, and how many have both sides finished (an
    # S1 eval's child runs; a FOG eval reports all or nothing).
    items_total: int
    items_done: int


class EvalEstimateOut(BaseModel):
    """What an eval of the draft would cost, before it is started:
    `estimate_inr` (0 with no recent history to average -- unknown, not
    free), what is left of the caller's daily spend cap (None: no cap), and
    the plan's item count. `eval_needed` False: a review-only operation."""

    estimate_inr: float
    remaining_cap_inr: float | None
    eval_needed: bool
    items: int


class ContextOut(BaseModel):
    """What the registry screen needs to know about this deployment. Only an
    admin gets it (others 403, which is how the screen knows to hide)."""

    env: Literal["local", "prod"]
    is_admin: bool
    prices_as_of: str
    known_prices: dict[str, list[float]]
    langfuse_url: str | None


class ApproveIn(BaseModel):
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)


class RollbackIn(BaseModel):
    # ge=0, not 1: seeding keeps the code's own numbering, and six prompts
    # (semantic_classify, fog_mapping, extract_field, extract_unit, ask,
    # eval_judge) are seeded at v0 -- a version that can be rolled back to.
    version: int = Field(ge=0)


class TestCallIn(BaseModel):
    __test__ = False  # not a pytest class

    deployment: str = Field(pattern=DEPLOYMENT_PATTERN)


class TestCallOut(BaseModel):
    """One tiny completion against the deployment: `ok`, the model build
    Azure served (`model_build`), or the model-call policy's `error_kind`
    (`http_404` for a deleted or renamed deployment, `bad_request`, ...)."""

    __test__ = False

    ok: bool
    model_build: str | None
    error_kind: str | None


class RegistryChangeOut(BaseModel):
    """The version that is live now."""

    kind: Kind
    name: str
    version: int
    status: str


# --------------------------------------------------------------------------
# Reads
# --------------------------------------------------------------------------


@router.get("/context", response_model=ContextOut)
async def get_context(user_id: AdminUserDep) -> ContextOut:
    """The environment, the known list prices (and as of when) and where
    Langfuse's UI is (None when tracing to Langfuse is off)."""
    settings = get_settings()
    return ContextOut(
        env=settings.env, is_admin=True, prices_as_of=PRICES_AS_OF,
        known_prices={m: [p[0], p[1]] for m, p in KNOWN_PRICES.items()},
        langfuse_url=settings.langfuse_ui_url if settings.langfuse_host else None)


@router.get("/operations", response_model=list[OperationOut])
async def list_operations(session: SessionDep, user_id: AdminUserDep) -> list[OperationOut]:
    """Every Operation: live prompt(s) and model config, each pending draft
    with where it stands at the gate (read without locks), and whether the
    operation is review-only."""
    settings = get_settings()
    repo = LlmRegistryRepository(session)
    live_prompts, live_models = await repo.live_prompts(), await repo.live_models()
    out: list[OperationOut] = []
    for op in Operation:
        names = prompts_of(op)
        drafts: list[DraftSummaryOut] = []
        for name in names:
            if (p := await repo.draft_prompt(name)) is not None:
                drafts.append(await _summary(session, "prompt", p, name, settings))
        if (m := await repo.draft_model(op.value)) is not None:
            drafts.append(await _summary(session, "model", m, op.value, settings))
        live_model = live_models.get(op.value)
        plan = EVAL_FOR.get(op)
        out.append(OperationOut(
            operation=op.value, review_only=plan is None,
            eval_kind=plan.kind if plan is not None else None,
            prompts=[LivePromptOut(name=n, version=live_prompts[n].version,
                                   hash=live_prompts[n].hash)
                     for n in names if n in live_prompts],
            model=None if live_model is None else LiveModelOut(
                deployment=live_model.deployment, model=live_model.model,
                version=live_model.version, temperature=live_model.temperature,
                input_usd_per_mtok=_float(live_model.input_usd_per_mtok),
                output_usd_per_mtok=_float(live_model.output_usd_per_mtok)),
            drafts=drafts,
        ))
    return out


@router.get("/prompts/{name}", response_model=PromptDetailOut)
async def get_prompt(name: str, session: SessionDep, user_id: AdminUserDep) -> PromptDetailOut:
    """A prompt's history, its live text and draft text, and the draft's
    unified line diff against live."""
    history = await LlmRegistryRepository(session).prompt_history(name)
    if not history:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no prompt named {name!r}")
    live = next((r for r in history if r.status == "live"), None)
    draft = next((r for r in history if r.status == "draft"), None)
    emails = await _emails(session, history)
    op = PROMPT_OPERATION.get(name)
    return PromptDetailOut(
        name=name, operation=op.value if op is not None else None,
        review_only=op is not None and EVAL_FOR.get(op) is None,
        live=_prompt_out(live, emails, text=True) if live is not None else None,
        draft=_prompt_out(draft, emails, text=True) if draft is not None else None,
        diff=_diff(live, draft) if draft is not None else None,
        gate=_gate_out(await gate_status(session, "prompt", draft, settings=get_settings()))
        if draft is not None else None,
        history=[_prompt_out(r, emails, text=False) for r in history],
    )


@router.get("/prompts/{name}/versions/{version}", response_model=PromptVersionOut)
async def get_prompt_version(name: str, version: int, session: SessionDep,
                             user_id: AdminUserDep) -> PromptVersionOut:
    """One version of a prompt, with its text, whatever its status (a
    retired or discarded version's text, to draft from, spec sec 5.5)."""
    row = await LlmRegistryRepository(session).prompt_version(name, version)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no prompt {name!r} v{version}")
    return _prompt_out(row, await _emails(session, [row]), text=True)


@router.get("/models/{op}", response_model=ModelDetailOut)
async def get_model(op: str, session: SessionDep, user_id: AdminUserDep) -> ModelDetailOut:
    """An operation's model config history, live config and draft."""
    history = await LlmRegistryRepository(session).model_history(op)
    if not history:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no model config for {op!r}")
    live = next((r for r in history if r.status == "live"), None)
    draft = next((r for r in history if r.status == "draft"), None)
    emails = await _emails(session, history)
    return ModelDetailOut(
        operation=op, review_only=op in _REVIEW_ONLY,
        live=_model_out(live, emails) if live is not None else None,
        draft=_model_out(draft, emails) if draft is not None else None,
        gate=_gate_out(await gate_status(session, "model", draft, settings=get_settings()))
        if draft is not None else None,
        history=[_model_out(r, emails) for r in history],
    )


@router.get("/evals/{eval_id}", response_model=EvalRunOut)
async def get_eval(eval_id: str, session: SessionDep, user_id: AdminUserDep) -> EvalRunOut:
    row = await session.get(LlmEvalRun, eval_id) if _is_uuid(eval_id) else None
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no eval run {eval_id}")
    return EvalRunOut(
        id=row.id, kind="prompt" if row.kind == "prompt" else "model",
        draft_row_id=row.draft_row_id, operation=row.operation, status=row.status,
        include_judge=row.include_judge, plan=row.plan, versions=row.versions,
        verdict=row.verdict, scores=row.scores, error=row.error,
        estimate_inr=_float(row.estimate_inr), cost_inr=_float(row.cost_inr),
        report_key=row.report_key, created_by=row.created_by, created_at=row.created_at,
        finished_at=row.finished_at, items_total=len(_plan_items(row.plan)),
        items_done=await _items_done(session, row))


# --------------------------------------------------------------------------
# Drafts
# --------------------------------------------------------------------------


@router.put("/prompts/{name}/draft", response_model=PromptVersionOut)
@audited(DRAFT_SAVED)
async def save_prompt_draft(name: str, body: PromptDraftIn, session: SessionDep,
                            user_id: AdminUserDep) -> PromptVersionOut:
    """Create the prompt's draft, or replace the text of the one the screen
    holds (409 when a draft from code holds the slot)."""
    _refuse_in_prod(get_settings())
    repo = LlmRegistryRepository(session)
    if not await repo.prompt_history(name):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no prompt named {name!r}")
    existed = await repo.draft_prompt(name) is not None
    try:
        row = await repo.create_prompt_draft(name, body.text, origin="screen",
                                             user_id=user_id, note=body.note)
    except _Refusal as exc:
        raise _refused(exc) from exc
    record_audit(
        session, action=DRAFT_SAVED, path=AuditPath.REGISTRY, subject_type=PROMPT_SUBJECT,
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"{'Edited' if existed else 'Created'} the prompt {name} draft v{row.version}",
        details={"kind": "prompt", "name": name, "version": row.version, "hash": row.hash,
                 "chars": len(row.text), "edited": existed, "note": body.note},
    )
    await session.commit()
    return _prompt_out(row, await _emails(session, [row]), text=True)


@router.put("/models/{op}/draft", response_model=ModelDraftSavedOut)
@audited(DRAFT_SAVED)
async def save_model_draft(op: str, body: ModelDraftIn, session: SessionDep,
                           user_id: AdminUserDep) -> ModelDraftSavedOut:
    """Create the operation's model draft, or replace the one the screen
    holds. Prices omitted are pre-filled from the known list prices."""
    _refuse_in_prod(get_settings())
    repo = LlmRegistryRepository(session)
    if not await repo.model_history(op):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no model config for {op!r}")
    given: list[Decimal | float | None] = [body.input_usd_per_mtok, body.output_usd_per_mtok]
    prices_as_of: str | None = None
    if None in given:
        known = known_prices(body.model)
        if known is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, UNKNOWN_MODEL)
        given = [known[i] if given[i] is None else given[i] for i in (0, 1)]
        prices_as_of = PRICES_AS_OF
    prices = (Decimal(str(given[0])).quantize(PRICE_PLACES),
              Decimal(str(given[1])).quantize(PRICE_PLACES))
    problems = validate_model_config(SimpleNamespace(
        deployment=body.deployment, model=body.model, temperature=body.temperature,
        input_usd_per_mtok=prices[0], output_usd_per_mtok=prices[1]))
    if problems:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            {"message": "; ".join(problems), "problems": problems})
    existed = await repo.draft_model(op) is not None
    try:
        row = await repo.create_model_draft(
            op, deployment=body.deployment.strip(), model=body.model.strip(),
            temperature=body.temperature, prices=prices, user_id=user_id, note=body.note)
    except _Refusal as exc:
        raise _refused(exc) from exc
    record_audit(
        session, action=DRAFT_SAVED, path=AuditPath.REGISTRY, subject_type=MODEL_SUBJECT,
        subject_id=row.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"{'Edited' if existed else 'Created'} the model config draft "
                f"v{row.version} of {op}: {row.model} ({row.deployment})",
        details={"kind": "model", "name": op, "version": row.version,
                 "deployment": row.deployment, "model": row.model,
                 "temperature": row.temperature,
                 "prices": [str(prices[0]), str(prices[1])], "prices_as_of": prices_as_of,
                 "edited": existed, "note": body.note},
    )
    await session.commit()
    return ModelDraftSavedOut(draft=_model_out(row, await _emails(session, [row])),
                              prices_as_of=prices_as_of)


@router.post("/models/{op}/test-call", response_model=TestCallOut)
@audited(TEST_CALLED)
async def test_call(op: str, body: TestCallIn, session: SessionDep, user_id: AdminUserDep,
                    agent: AgentClientDep) -> TestCallOut:
    """Send one tiny chat completion to `body.deployment`, on the operation's
    draft config (live when there is no draft), so a deleted or renamed
    deployment shows before approval. The call is a ledger row
    (`registry_test`, `failed` with the error kind when it fails) and an
    Audit event: it spends money. Allowed in prod: it changes nothing in the
    registry, and checking a deployment there is the point."""
    repo = LlmRegistryRepository(session)
    history = await repo.model_history(op)
    base = (next((r for r in history if r.status == "draft"), None)
            or next((r for r in history if r.status == "live"), None))
    if base is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no model config for {op!r}")
    if agent is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "no Azure OpenAI client is configured")
    deployment = body.deployment
    choice = ModelChoice(
        version=base.version, deployment=deployment, model=base.model,
        temperature=base.temperature,
        input_usd_per_mtok=float(base.input_usd_per_mtok or 0),
        output_usd_per_mtok=float(base.output_usd_per_mtok or 0))
    meta = CallMeta(operation=Operation(op), prompt_name=TEST_CALL_SOURCE, prompt_version=0,
                    prompt_hash="", model=choice)
    # The ledger row names the config version only when the call ran on the
    # config as stored; a body deployment overriding it is no version.
    as_stored = deployment == base.deployment
    out: TestCallOut
    start = time.perf_counter()

    def no_usage() -> LlmCallUsage:
        return LlmCallUsage(model=base.model, input_tokens=0, output_tokens=0,
                            duration_ms=int((time.perf_counter() - start) * 1000),
                            deployment=deployment)

    try:
        resp = await asyncio.to_thread(
            agent.complete, [{"role": "user", "content": TEST_PROMPT}], [PROBE_TOOL],
            meta=meta)
    except (ModelCallFailed, openai.APIError) as exc:
        # The policy gives up on transient errors as `ModelCallFailed`; a 4xx
        # (404 for a missing deployment, 400 for one that cannot do tool
        # calls) is not retried and propagates as the SDK's own error, which
        # `error_kind` names ("http_404").
        if isinstance(exc, ModelCallFailed):
            usage, kind = exc.usage(), exc.reason
        else:
            usage, kind = no_usage(), error_kind(exc)
        await _record_test_call(session, usage, meta, user_id, as_stored=as_stored,
                                error=kind)
        out = TestCallOut(ok=False, model_build=None, error_kind=kind)
    else:
        usage = resp.usage if resp.usage is not None else no_usage()
        await _record_test_call(session, usage, meta, user_id, as_stored=as_stored,
                                error=None)
        out = TestCallOut(ok=True, model_build=usage.model_version, error_kind=None)
    record_audit(
        session, action=TEST_CALLED, path=AuditPath.REGISTRY, subject_type=MODEL_SUBJECT,
        subject_id=base.id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=f"Test-called deployment {deployment} for the {op} model config: "
                f"{'ok' if out.ok else out.error_kind}",
        details={"name": op, "deployment": deployment, "ok": out.ok,
                 "model_build": out.model_build, "error_kind": out.error_kind},
    )
    await session.commit()
    return out


@router.post("/{kind}/{name}/draft/eval", response_model=EvalAcceptedOut,
             status_code=status.HTTP_202_ACCEPTED)
@audited(EVAL_STARTED)
async def start_draft_eval(kind: KindPath, name: str, body: EvalIn, session: SessionDep,
                           user_id: AdminUserDep,
                           dispatcher: JobDispatcherDep) -> EvalAcceptedOut:
    """Queue the eval of the draft (one at a time; 409 for a review-only
    operation, over the spend cap, or in prod). Follow it at
    `/evals/{eval_id}`."""
    settings = get_settings()
    _refuse_in_prod(settings)
    try:
        row = await _draft_of(session, kind, name)
        started = await start_eval(session, draft_row_id=row.id, kind=kind,
                                   include_judge=body.include_judge, user_id=user_id,
                                   settings=settings)
    except _Refusal as exc:
        raise _refused(exc) from exc
    accepted = EvalAcceptedOut(eval_id=started.run.id,
                               estimate_inr=float(started.run.estimate_inr or 0))
    await session.commit()
    await dispatcher.flush([started.outbox_id])
    return accepted


@router.get("/{kind}/{name}/draft/eval/estimate", response_model=EvalEstimateOut)
async def estimate_draft_eval(
    kind: KindPath, name: str, session: SessionDep, user_id: AdminUserDep,
    include_judge: Annotated[bool, Query()] = False,
) -> EvalEstimateOut:
    """The eval's cost estimate and the caller's remaining spend cap, as
    `start_eval` computes them (no eval is started)."""
    settings = get_settings()
    try:
        row = await _draft_of(session, kind, name)
        covering = EVAL_FOR.get(operation_of(kind, row))
        remaining = await remaining_cap_inr(session, user_id, settings)
        if covering is None:
            return EvalEstimateOut(estimate_inr=0.0, remaining_cap_inr=_round(remaining),
                                   eval_needed=False, items=0)
        plan, estimate = await plan_and_estimate(session, covering,
                                                 include_judge=include_judge,
                                                 settings=settings)
    except _Refusal as exc:
        raise _refused(exc) from exc
    items = plan.get("items")
    return EvalEstimateOut(estimate_inr=round(estimate, 2),
                           remaining_cap_inr=_round(remaining), eval_needed=True,
                           items=len(items) if isinstance(items, list) else 0)


@router.post("/{kind}/{name}/draft/approve", response_model=RegistryChangeOut)
@audited(APPROVED)
async def approve_draft(kind: KindPath, name: str, body: ApproveIn, session: SessionDep,
                        user_id: AdminUserDep) -> RegistryChangeOut:
    """Make the draft live: refused (409, with the reason) unless its latest
    eval passed on fresh evidence, or the operation is review-only."""
    settings = get_settings()
    _refuse_in_prod(settings)
    try:
        row = await _draft_of(session, kind, name)
        version = row.version
        await approve(session, kind=kind, row_id=row.id, user_id=user_id, note=body.note,
                      settings=settings)
    except _Refusal as exc:
        raise _refused(exc) from exc
    await session.commit()
    return RegistryChangeOut(kind=kind, name=name, version=version, status="live")


@router.delete("/{kind}/{name}/draft", status_code=status.HTTP_204_NO_CONTENT)
@audited(DISCARDED)
async def discard_draft(kind: KindPath, name: str, session: SessionDep,
                        user_id: AdminUserDep) -> Response:
    """Discard the draft (kept as `discarded`; its number is never reused)."""
    settings = get_settings()
    _refuse_in_prod(settings)
    try:
        row = await _draft_of(session, kind, name)
        await discard(session, kind=kind, row_id=row.id, user_id=user_id, settings=settings)
    except _Refusal as exc:
        raise _refused(exc) from exc
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{kind}/{name}/rollback", response_model=RegistryChangeOut)
@audited(ROLLED_BACK)
async def rollback_version(kind: KindPath, name: str, body: RollbackIn, session: SessionDep,
                           user_id: AdminUserDep) -> RegistryChangeOut:
    """Make a retired version live again, without an eval (it was live
    before). Allowed in prod."""
    try:
        await rollback(session, kind=kind, name_or_op=name, version=body.version,
                       user_id=user_id)
    except _Refusal as exc:
        raise _refused(exc) from exc
    await session.commit()
    return RegistryChangeOut(kind=kind, name=name, version=body.version, status="live")


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


async def _record_test_call(session: SessionDep, usage: LlmCallUsage, meta: CallMeta,
                            user_id: str, *, as_stored: bool, error: str | None) -> None:
    """The test call's ledger row, always (zero tokens when the reply had
    no usage). `as_stored` False: the deployment was the caller's, not the
    config's, so no `model_config_version` is stamped."""
    if not as_stored:
        usage = replace(usage, model_config_version=None)
    await RegistryRepository(session).record_llm_usage(
        str(uuid.uuid4()), doc_id=None, stage_run_id=None, source=TEST_CALL_SOURCE,
        correlation_id=None, model=usage.model,
        input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
        duration_ms=usage.duration_ms, user_id=user_id, attempts=usage.attempts, meta=meta,
        deployment=usage.deployment, model_version=usage.model_version,
        finish_reason=usage.finish_reason, tool_calls=usage.tool_calls,
        status="failed" if error else "ok", error_kind=error,
        trace_id=usage.trace_id, span_id=usage.span_id,
        model_config_version=(usage.model_config_version if usage.model_config_version
                              is not None else meta.model.version
                              if as_stored and meta.model else None),
        cost_usd=usage.cost_usd)


def _refuse_in_prod(settings: Settings) -> None:
    if settings.env == "prod":
        raise HTTPException(status.HTTP_409_CONFLICT, PROD_REFUSAL)


def _refused(exc: Exception) -> HTTPException:
    if isinstance(exc, NotAdmin):
        return HTTPException(status.HTTP_403_FORBIDDEN, str(exc))
    if isinstance(exc, GateRefused):
        return HTTPException(status.HTTP_409_CONFLICT, exc.reason)
    if isinstance(exc, (InvalidTransition, DraftConflict, EvalRejected)):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    return HTTPException(status.HTTP_404_NOT_FOUND, str(exc).strip("'\""))


async def _draft_of(session: SessionDep, kind: Kind,
                    name: str) -> PromptVersionRow | ModelConfigRow:
    """The draft of prompt `name` or of operation `name`'s model config;
    `LookupError` when there is none."""
    repo = LlmRegistryRepository(session)
    row: PromptVersionRow | ModelConfigRow | None = (
        await repo.draft_prompt(name) if kind == "prompt" else await repo.draft_model(name))
    if row is None:
        raise LookupError(f"no {kind} draft of {name!r}")
    return row


async def _summary(session: SessionDep, kind: Kind, row: PromptVersionRow | ModelConfigRow,
                   name: str, settings: Settings) -> DraftSummaryOut:
    return DraftSummaryOut(
        kind=kind, name=name, version=row.version, origin=row.origin, note=row.note,
        code_revision=row.code_revision, created_by=row.created_by,
        updated_at=row.updated_at,
        gate=_gate_out(await gate_status(session, kind, row, settings=settings)))


def _gate_out(gate: GateStatus) -> GateOut:
    return GateOut(approvable=gate.approvable, problems=list(gate.problems),
                   eval_needed=gate.eval_needed, latest_eval_id=gate.latest_eval_id,
                   latest_eval_status=gate.latest_eval_status, passed=gate.passed,
                   fresh=gate.fresh)


async def _emails(session: SessionDep,
                  rows: Sequence[PromptVersionRow | ModelConfigRow]) -> dict[str, str]:
    """{user id: email} of the rows' creators and approvers, in one query."""
    ids = {u for r in rows for u in (r.created_by, r.approved_by) if u is not None}
    if not ids:
        return {}
    found = await session.execute(select(AppUser.id, AppUser.email).where(AppUser.id.in_(ids)))
    return dict(found.tuples().all())


def _plan_items(plan: Mapping[str, object]) -> list[object]:
    items = plan.get("items")
    return items if isinstance(items, list) else []


async def _items_done(session: SessionDep, row: LlmEvalRun) -> int:
    """How many of the plan's items are done: all once the eval has a
    verdict; else, for an S1 eval still in flight, the items whose live AND
    draft child jobs have finished (one aggregate over the eval's child
    jobs). A FOG eval runs no child jobs: 0 until it has a verdict."""
    total = len(_plan_items(row.plan))
    if row.verdict is not None:
        return total
    if row.plan.get("kind") != "s1" or row.status not in ("queued", "running"):
        return 0
    item = ApiJob.params["item_id"].astext
    side = ApiJob.params["side"].astext
    finished = (
        select(item).where(
            ApiJob.kind == LLM_EVAL_JOB, ApiJob.params["eval_id"].astext == row.id,
            side.is_not(None), ApiJob.status.in_(("succeeded", "failed")))
        .group_by(item).having(func.count(func.distinct(side)) == 2)
        .subquery())
    done = await session.scalar(select(func.count()).select_from(finished))
    return min(int(done or 0), total)


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _prompt_out(row: PromptVersionRow, emails: Mapping[str, str], *,
                text: bool) -> PromptVersionOut:
    return PromptVersionOut(
        id=row.id, prompt_name=row.prompt_name, version=row.version, hash=row.hash,
        status=row.status, origin=row.origin, note=row.note, code_revision=row.code_revision,
        created_by=row.created_by, approved_by=row.approved_by, approved_at=row.approved_at,
        eval_run_id=row.eval_run_id, created_at=row.created_at, updated_at=row.updated_at,
        created_by_email=emails.get(row.created_by) if row.created_by else None,
        approved_by_email=emails.get(row.approved_by) if row.approved_by else None,
        promotion_evidence=row.promotion_evidence,
        text=row.text if text else None)


def _model_out(row: ModelConfigRow, emails: Mapping[str, str]) -> ModelConfigOut:
    return ModelConfigOut(
        id=row.id, operation=row.operation, version=row.version, deployment=row.deployment,
        model=row.model, temperature=row.temperature,
        input_usd_per_mtok=_float(row.input_usd_per_mtok),
        output_usd_per_mtok=_float(row.output_usd_per_mtok), status=row.status,
        origin=row.origin, note=row.note, created_by=row.created_by,
        approved_by=row.approved_by, approved_at=row.approved_at, eval_run_id=row.eval_run_id,
        created_at=row.created_at, updated_at=row.updated_at,
        created_by_email=emails.get(row.created_by) if row.created_by else None,
        approved_by_email=emails.get(row.approved_by) if row.approved_by else None,
        promotion_evidence=row.promotion_evidence)


def _diff(live: PromptVersionRow | None, draft: PromptVersionRow) -> str:
    """The draft against live, as a unified line diff (all of the draft
    added when there is no live version)."""
    before = live.text if live is not None else ""
    label = f"live v{live.version}" if live is not None else "live (none)"
    return "\n".join(difflib.unified_diff(
        before.splitlines(), draft.text.splitlines(),
        fromfile=label, tofile=f"draft v{draft.version}", lineterm=""))


def _float(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True
