"""The registry admin API's request and response bodies (`fdi.modules.llmops.router`),
and `Kind`, the registry a route names (`prompt` or `model`)."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from fdi.modules.llmops.domain.gate import MAX_PROMPT_CHARS
from fdi.modules.llmops.domain.model_config import DEPLOYMENT_PATTERN

Kind = Literal["prompt", "model"]
MAX_NOTE_CHARS = 2_000
# llm_model_config's deployment and model are varchar(64); prices numeric(10, 4).
MAX_NAME_CHARS = 64
MAX_PRICE = 100_000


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
