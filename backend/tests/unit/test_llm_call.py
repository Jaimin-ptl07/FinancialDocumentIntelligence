"""What a model call IS (LLM observability O1, #102): prompt identity, the
CallMeta every call states, and the `failed` ledger rows for calls the
model-call policy gave up on -- in the pipeline recorders, without a database."""

import asyncio
from collections.abc import Mapping

import pytest

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.agents import prompts as agent_prompts
from fdi.modules.agents.runtime.ask import ASK_PROMPT
from fdi.modules.documents import StageContext
from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT, ClassifyResult
from fdi.modules.documents.ports.semantic import FakeSemanticClient
from fdi.modules.documents.stages.semantic import SemanticStage
from fdi.modules.evaluation.domain.judge import JUDGE_PROMPT
from fdi.modules.extraction.domain.extractor import (
    EXTRACT_FIELD_PROMPT,
    EXTRACT_UNIT_PROMPT,
    ExtractResult,
)
from fdi.modules.extraction.services.extractor import batching as ex
from fdi.modules.extraction.services.extractor import prompting
from fdi.modules.facts.domain.fog.mapping import MAP_PROMPT
from fdi.modules.usage import UsageRepository
from fdi.shared.llm.call import CallMeta, ModelChoice, Operation, Prompt, prompt_hash
from fdi.shared.llm.usage import UsageAccumulator


def test_prompt_hash_stable() -> None:
    """The hash changes exactly when the template's text changes -- not with
    its name or version, and not between two calls on the same text."""
    p = Prompt("plan", 2, "You plan {max_tasks} tasks.")
    assert p.hash == prompt_hash("You plan {max_tasks} tasks.") == p.hash
    assert len(p.hash) == 12 and int(p.hash, 16) >= 0
    assert Prompt("other", 9, p.text).hash == p.hash
    assert Prompt("plan", 2, p.text + " ").hash != p.hash
    assert Prompt("plan", 2, p.text.replace("plan", "Plan")).hash != p.hash


def test_a_prompts_meta_names_the_prompt_and_the_call() -> None:
    meta = agent_prompts.RESEARCH.meta(Operation.RESEARCH_TURN, agent="research",
                                       task_id="t-1", step=3)
    assert meta == CallMeta(Operation.RESEARCH_TURN, "research", agent_prompts.RESEARCH.version,
                            agent_prompts.RESEARCH.hash, agent="research", task_id="t-1",
                            step=3)
    assert agent_prompts.PLAN.meta(Operation.PLAN, attempt_of="repair").attempt_of == "repair"


def test_every_prompt_has_a_distinct_identity() -> None:
    """Every agent prompt is versioned; the unversioned ones (semantic,
    extraction, FOG mapping, /ask, the eval judge) are version 0 and still
    hashed. No two share a name or a text."""
    unversioned = [CLASSIFY_PROMPT, EXTRACT_FIELD_PROMPT, EXTRACT_UNIT_PROMPT, MAP_PROMPT,
                   ASK_PROMPT, JUDGE_PROMPT]
    assert all(p.version == 0 for p in unversioned)
    assert all(p.version >= 1 for p in agent_prompts.ALL)
    every = [*agent_prompts.ALL, *unversioned]
    assert len({p.name for p in every}) == len(every)
    assert len({p.hash for p in every}) == len(every)


def test_an_agent_row_without_its_call_meta_is_refused() -> None:
    """The ledger refuses an Agent run's row that does not say what the call
    was -- the per-operation views could not place it."""

    class _NoSession:
        def add(self, _row: object) -> None:  # pragma: no cover - never reached
            raise AssertionError("a refused row must not be added")

    repo = UsageRepository(_NoSession())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="CallMeta"):
        asyncio.run(repo.record_llm_usage(
            "id", doc_id=None, stage_run_id=None, source="agent_research",
            correlation_id=None, model="m", input_tokens=1, output_tokens=1, duration_ms=1))


def _failed() -> ModelCallFailed:
    return ModelCallFailed("timeout", 3, "APITimeoutError", model="gpt-4.1",
                           deployment="gpt41", duration_ms=1_234, trace_id="a" * 32,
                           span_id="b" * 16)


def test_a_failed_call_is_a_zero_token_usage() -> None:
    usage = _failed().usage()
    assert (usage.input_tokens, usage.output_tokens, usage.attempts) == (0, 0, 3)
    assert (usage.model, usage.deployment, usage.duration_ms) == ("gpt-4.1", "gpt41", 1_234)
    assert (usage.trace_id, usage.span_id) == ("a" * 32, "b" * 16)


class _GivesUpOn:
    """Semantic client: the policy gives up on `failing` headings."""

    def __init__(self, failing: set[str]) -> None:
        self._failing = failing
        self.metas: list[object] = []

    def classify(self, heading: str, text: str, *, meta: CallMeta,
                 system: str = "") -> ClassifyResult:
        self.metas.append(meta)
        if heading in self._failing:
            raise _failed()
        return ClassifyResult(label="NOTES")


def _semantic(client: object, n: int) -> tuple[Mapping[str, object], UsageAccumulator]:
    ast = {"sections": [{"heading": f"S{i}", "paragraphs": ["x"]} for i in range(n)]}

    async def read_artifact(doc_id: str, stage: str) -> object:
        return ast

    usage = UsageAccumulator()
    ctx = StageContext(doc_id="d", read_artifact=read_artifact,
                       services={"semantic": client, "usage": usage})
    body = asyncio.run(SemanticStage().run(ctx))
    assert isinstance(body, Mapping)
    return body, usage


def test_the_semantic_stage_records_a_failed_call_and_degrades_as_before() -> None:
    client = _GivesUpOn({"S0"})
    body, usage = _semantic(client, 40)
    assert body["failed_sections"] == 1  # unchanged: the section degrades to OTHER
    (failed,) = usage.llm_calls
    assert failed.error_kind == "timeout" and failed.usage.attempts == 3
    assert failed.meta == CLASSIFY_PROMPT.meta(Operation.SEMANTIC_CLASSIFY)
    assert all(m == failed.meta for m in client.metas)


def test_the_semantic_fake_requires_meta() -> None:
    fake = FakeSemanticClient({})
    with pytest.raises(AssertionError, match="CallMeta"):
        fake.classify("h", "t", system="s")


def test_the_extractor_bills_a_failed_call_as_a_failed_row(monkeypatch) -> None:
    seen: list[dict[str, object]] = []

    async def record(**kwargs: object) -> None:
        seen.append(kwargs)

    async def pool(**kwargs: object) -> tuple[list[ex.Candidate], str | None]:
        return [ex.Candidate(evidence_id="d:1", text="Cash | 1,833", page=252,
                             score=1.0, source_tool="hybrid")], None

    class _Down:
        def extract(self, *, system: str, user: str, meta: CallMeta) -> ExtractResult:
            raise _failed()

    field = ex.FieldSpec(
        field_name="Cash balance", data_type="decimal", retrieval_query="cash",
        keywords=(), extraction_prompt="extract cash", enum_values=None,
        module_id=1, module_name="Assets", unit_id="U1", field_path="assets.CB")
    unit = ex.UnitSpec(unit_id="U1", unit_title="Assets", retrieval_query="cash",
                       locator_keywords=(), fields=(field,))
    monkeypatch.setattr(prompting, "_record_llm_usage", record)
    monkeypatch.setattr(ex, "_pool_checked", pool)
    class _Ctx:
        doc_id = "d1"
        pinned = None  # no registry: the in-code prompt, the client's model
        still_ours = staticmethod(lambda: None)

    records = asyncio.run(ex.extract_unit(ctx=_Ctx(), unit=unit,  # type: ignore[arg-type]
                                          client=_Down()))
    assert records[0]["value"] is None  # the unit degrades exactly as before
    (row,) = seen
    assert row["error_kind"] == "timeout" and row["source"] == "extract_document"
    assert row["meta"] == EXTRACT_UNIT_PROMPT.meta(Operation.EXTRACT_FIELD)
    assert row["usage"].input_tokens == 0  # type: ignore[attr-defined]


def test_call_meta_carries_model_choice() -> None:
    choice = ModelChoice(2, "dep", "gpt-4.1", 0.0, 2.0, 8.0)
    meta = Prompt("p", 1, "t").meta(Operation.PLAN, model=choice)
    assert meta.model is not None
    assert meta.model.deployment == "dep"
    assert Prompt("p", 1, "t").meta(Operation.PLAN).model is None
