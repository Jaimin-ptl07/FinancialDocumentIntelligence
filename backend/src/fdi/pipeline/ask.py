"""RT-8's agent loop: answer_question(question, ctx, agent_client,
max_rounds=5) -> {answer, citations, tool_trace}. Plans (agent_client.
complete), executes (execute_tool against ctx's real injected services),
feeds results back (each bounded -- tool_message_content; the trace keeps
the full result), repeats up to max_rounds, then either returns the
LLM's final content or a locally-built best-effort answer on exhaustion
(design spec decision 12 -- no extra "force a final answer" LLM call)."""

import json
import uuid
from collections.abc import Mapping

import structlog

from fdi.core.agent import dedup_citations, extract_citations, tool_message_content
from fdi.core.llm_call import ModelChoice, Operation, Prompt
from fdi.pipeline.agent import AgentClient
from fdi.pipeline.agent_tools import TOOL_SCHEMAS, AgentContext, execute_tool
from fdi.platform.db.repository import RegistryRepository
from fdi.platform.model_policy import ModelCallFailed

log = structlog.get_logger(__name__)

ASK_SYSTEM_PROMPT = (
    "You are a financial-document analyst. Answer the user's question using "
    "ONLY facts returned by your tools -- never rely on prior knowledge of a "
    "specific company or filing. Call tools as needed; when you have enough "
    "information, give a final answer that (1) directly answers the "
    "question, (2) cites the specific document/section/table/period each "
    "fact came from, and (3) says plainly if the tools could not find an "
    "answer rather than guessing."
)
# The /ask loop's identity in the usage ledger (unversioned until Phase 2).
ASK_PROMPT = Prompt("ask", 0, ASK_SYSTEM_PROMPT)


def exhausted_answer(max_rounds: int) -> str:
    """The answer when the rounds run out -- shared with the `ask` Agent run
    graph (fdi.pipeline.agent_graphs), which must answer exactly as this loop."""
    return f"Could not fully answer within {max_rounds} tool-call round(s)."


async def answer_question(
    *, question: str, ctx: AgentContext, agent_client: AgentClient, max_rounds: int = 5,
    prompt: Prompt = ASK_PROMPT, model: ModelChoice | None = None,
) -> dict[str, object]:
    """`prompt` and `model` are a caller's pinned `ask` versions (registry
    R2); the defaults are the in-code prompt and the client's own model."""
    messages: list[dict[str, object]] = [
        {"role": "system", "content": prompt.text},
        {"role": "user", "content": question},
    ]
    tool_trace: list[dict[str, object]] = []
    raw_citations: list[dict[str, object]] = []

    for round_num in range(max_rounds):
        meta = prompt.meta(Operation.ASK_TURN, step=round_num, model=model)
        try:
            resp = agent_client.complete(messages, TOOL_SCHEMAS, meta=meta)
        except ModelCallFailed as exc:
            # A `failed` ledger row, then the same failure as before.
            await RegistryRepository(ctx.session).record_llm_call(
                str(uuid.uuid4()), usage=exc.usage(), meta=meta, source="ask_agent",
                correlation_id=ctx.correlation_id, api_job_id=ctx.api_job_id,
                error_kind=exc.reason)
            raise
        if resp.usage is not None:
            await RegistryRepository(ctx.session).record_llm_call(
                str(uuid.uuid4()), usage=resp.usage, meta=meta, source="ask_agent",
                correlation_id=ctx.correlation_id, api_job_id=ctx.api_job_id)
        if resp.tool_calls is None:
            return {
                "answer": resp.content or "",
                "citations": dedup_citations(raw_citations),
                "tool_trace": tool_trace,
            }

        messages.append({
            "role": "assistant",
            "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)}}
                for tc in resp.tool_calls
            ],
        })
        for tc in resp.tool_calls:
            result = await execute_tool(tc.name, tc.arguments, ctx=ctx)
            error = result.get("error") if isinstance(result, Mapping) else None
            tool_trace.append({
                "round": round_num, "tool": tc.name, "arguments": tc.arguments,
                "result": result, "error": error,
            })
            raw_citations.extend(extract_citations(tc.name, tc.arguments, result))
            messages.append({
                "role": "tool", "tool_call_id": tc.id,
                "content": tool_message_content(result),
            })

    log.warning("ask.max_rounds_exhausted", max_rounds=max_rounds)
    return {
        "answer": exhausted_answer(max_rounds),
        "citations": dedup_citations(raw_citations),
        "tool_trace": tool_trace,
    }
