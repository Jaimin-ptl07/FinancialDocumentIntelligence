"""Agents' HTTP views: the /ask request and the body an `ask` job serves (RT-8; the
supervisor's answer since S7), re-validated by `GET /jobs/{job_id}/result`. Cut out of
`fdi.api.schemas`."""

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4_000)
    # Model steps before a best-effort answer (default 5). Bounded: it is
    # the run's step budget, and configuration's cap still applies.
    max_rounds: int | None = Field(default=None, ge=1, le=50)


class AskCitationView(BaseModel):
    doc_id: str | None = None
    doc_key: str | None = None
    version: int | None = None
    heading: str | None = None
    page: int | None = None
    chunk_id: str | None = None
    table_index: int | None = None
    row_label: str | None = None
    column_header: str | None = None
    node_id: str | None = None


class AskToolTraceEntryView(BaseModel):
    round: int
    tool: str
    arguments: dict[str, object]
    result: object
    error: str | None


class AskResponse(BaseModel):
    answer: str
    citations: list[AskCitationView]
    tool_trace: list[AskToolTraceEntryView]
    # S7, additive: what the answer is (an answer, a clarifying question, a
    # refusal), the scope it used, every Claim with its verification, and the
    # Claims FDI could not verify -- listed apart from the answer text.
    kind: str = "answer"
    scope: dict[str, object] = Field(default_factory=dict)
    claims: list[dict[str, object]] = Field(default_factory=list)
    not_verified: list[dict[str, object]] = Field(default_factory=list)
