"""An `/ask` result body as the S1 scorer's `EndpointAnswer` (registry R4).

The body is what an `ask` job -- or an `llm_eval` child job, which carries
the same body -- stores as its result: `answer`, `citations` (AskCitationView
entries) and `tool_trace` (AskToolTraceEntryView entries). Shared by the S1
harness (`scripts/eval_answers.py`) and the `llm_eval` job, so both score
exactly the same reading of an answer.

Pure (`domain` law): no I/O.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from fdi.modules.agents.domain.responses import extract_citations
from fdi.modules.evaluation.domain.answer_scoring import Citation, EndpointAnswer


def answer_from_ask_result(
    item_id: str, body: Mapping[str, object]
) -> tuple[EndpointAnswer | None, tuple[str, ...]]:
    """(the answer, the evidence it cited as JSON text) -- or (None, ()) when
    the body carries no answer text, which the caller turns into a failed
    item with its own reason."""
    answer = body.get("answer")
    if not isinstance(answer, str):
        return None, ()
    raw = body.get("citations")
    return EndpointAnswer(
        item_id=item_id, answer=answer,
        citations=tuple(ask_citation(c) for c in raw if isinstance(c, Mapping))
        if isinstance(raw, list) else (),
        tool_trace=tool_names(body.get("tool_trace")),
        texts_read=texts_read(body.get("tool_trace")),
    ), tool_results(body.get("tool_trace"))


def tool_names(raw: object) -> tuple[str, ...]:
    """The tools an `/ask` tool trace (AskToolTraceEntryView entries) called,
    in call order, repeats kept. An entry with no string `tool` is dropped."""
    if not isinstance(raw, list):
        return ()
    return tuple(
        e["tool"] for e in raw if isinstance(e, Mapping) and isinstance(e.get("tool"), str)
    )


def texts_read(raw: object) -> tuple[str, ...]:
    """Every text an `/ask` tool trace's results carry, cited or not: what the
    run READ. Whole strings, not JSON, so a line break inside one stays a
    break and never becomes a letter."""
    if not isinstance(raw, list):
        return ()
    out: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, str):
            out.append(node)
        elif isinstance(node, Mapping):
            for v in node.values():
                walk(v)
        elif isinstance(node, list | tuple):
            for v in node:
                walk(v)

    for entry in raw:
        if isinstance(entry, Mapping):
            walk(entry.get("result"))
    return tuple(out)


def tool_results(raw: object) -> tuple[str, ...]:
    """The CITED evidence of an `/ask` answer, as JSON text: each tool result
    in its trace that yields at least one citation, by the same
    `extract_citations` /ask builds its citations with. A result that cites
    nothing -- an empty search, a failed call -- was retrieved, not cited,
    and the judge must not credit a claim to it."""
    if not isinstance(raw, list):
        return ()
    return tuple(
        json.dumps(e["result"], ensure_ascii=False, default=str) for e in raw
        if isinstance(e, Mapping) and isinstance(e.get("tool"), str)
        and extract_citations(str(e["tool"]), _arguments(e), e.get("result"))
    )


def _arguments(entry: Mapping[str, object]) -> Mapping[str, object]:
    arguments = entry.get("arguments")
    return arguments if isinstance(arguments, Mapping) else {}


def ask_citation(raw: Mapping[str, object]) -> Citation:
    """One `/ask` citation (AskCitationView: every key present, most null)
    as a `Citation`. A value of the wrong type is dropped, never coerced: a
    citation with a garbled page must not become valid by accident."""

    def text(key: str) -> str | None:
        value = raw.get(key)
        return value if isinstance(value, str) else None

    def integer(key: str) -> int | None:
        value = raw.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    return Citation(
        doc_key=text("doc_key"), page=integer("page"), doc_id=text("doc_id"),
        table_index=integer("table_index"), row_label=text("row_label"),
    )
