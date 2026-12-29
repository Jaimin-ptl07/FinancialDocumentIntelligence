"""What the engine asks the model for in one group, and how often (#184)."""

import asyncio
import re
import time

import pytest

from fdi.infrastructure.llm.model_policy import ModelCallFailed
from fdi.modules.extraction.domain.batches import CallLimits
from fdi.modules.extraction.domain.extractor import (
    Candidate,
    ExtractResult,
    FieldSpec,
    UnitSpec,
)
from fdi.modules.extraction.services.extractor import batching, prompting
from fdi.modules.jobs import LeaseKeeper, LeaseLost
from fdi.shared.llm.pricing import LlmCallUsage


def _unit(n: int) -> UnitSpec:
    return UnitSpec("PL", "Profit and Loss", "q", (), tuple(
        FieldSpec(field_name=f"name {i}", data_type="decimal", retrieval_query="q", keywords=(),
                  extraction_prompt="p", enum_values=None, module_id=1, module_name="M",
                  unit_id="PL", field_path=f"F{i}") for i in range(n)))


class _Model:
    """Answers what `reply(call number, asked)` says; keeps what was asked."""

    def __init__(self, reply, *, cap: int = 110, rounds: int = 2) -> None:  # type: ignore[no-untyped-def]
        self.reply = reply
        self.call_limits = CallLimits(cap, rounds)
        self.asked: list[list[str]] = []
        self.contexts: list[str] = []

    def extract(self, *, system: str, user: str, meta: object = None) -> ExtractResult:
        asked = re.findall(r'field_path="([^"]+)"', user)
        self.asked.append(asked)
        self.contexts.append(user.split("Context:")[1])
        got = self.reply(len(self.asked), asked)
        return ExtractResult(
            data={p: {"value": 1.0, "confidence": 1.0} for p in got},
            usage=LlmCallUsage(model="m", input_tokens=1, output_tokens=1, duration_ms=1))


class _Ctx:
    doc_id = "d1"
    pinned = None

    def __init__(self) -> None:
        self.stop: Exception | None = None

    def still_ours(self) -> None:
        if self.stop is not None:
            raise self.stop


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    counts = {"searches": 0, "billed": 0}

    async def pool(**kw: object) -> tuple[list[Candidate], str | None]:
        counts["searches"] += 1
        return [Candidate("d1:s1", "Revenue 1,000", 1, 1.0, "hybrid")], None

    async def record(**kw: object) -> None:
        counts["billed"] += 1

    monkeypatch.setattr(batching, "_pool_checked", pool)
    monkeypatch.setattr(prompting, "_record_llm_usage", record)
    return counts


async def _read(unit: UnitSpec, model: _Model, ctx: _Ctx | None = None) -> list[batching.UnitRead]:
    return [r async for r in batching.read_unit(
        ctx=ctx or _Ctx(), unit=unit, client=model, basis_artifact=None,  # type: ignore[arg-type]
        structure=None, note_map=None, chunks=None, effective_basis="")]


def _paths(reads: list[batching.UnitRead], *, failed: bool) -> list[str]:
    return [f.field_path for r in reads if (r.error is not None) == failed for f in r.fields]


async def test_the_fields_a_reply_leaves_out_are_asked_for_again_over_the_same_context(seen):
    model = _Model(lambda n, asked: asked[:3] if n == 1 else asked)
    reads = await _read(_unit(8), model)
    assert model.asked == [[f"F{i}" for i in range(8)], [f"F{i}" for i in range(3, 8)]]
    assert len(set(model.contexts)) == 1
    assert seen == {"searches": 1, "billed": 2}
    assert [(r.call_round, len(r.fields)) for r in reads] == [(1, 3), (2, 5)]
    assert _paths(reads, failed=True) == []


async def test_a_cut_off_figure_is_put_back_in_every_round(seen):
    # ADR-0030: the first call and a follow-up share the way a reply is read.
    class CutsOff(_Model):
        def extract(self, *, system: str, user: str, meta: object = None) -> ExtractResult:
            got = super().extract(system=system, user=user, meta=meta)
            return ExtractResult(data={
                p: {"value": 99, "confidence": 1.0, "source": {"snippet": "| 99,883 | 88,777 |"}}
                for p in got.data}, usage=got.usage)

    reads = await _read(_unit(4), CutsOff(lambda n, asked: asked[:2]))
    assert [(r.call_round, len(r.records)) for r in reads] == [(1, 2), (2, 2)]
    assert [(r["value"], r["source"]["model_value"]) for u in reads for r in u.records] == [
        (99883, 99)] * 4


async def test_rounds_are_limited_and_what_is_left_is_an_error(seen):
    model = _Model(lambda n, asked: asked[:1])
    reads = await _read(_unit(8), model)
    assert [len(a) for a in model.asked] == [8, 7, 6]
    assert _paths(reads, failed=True) == ["F3", "F4", "F5", "F6", "F7"]
    assert reads[-1].error == f"{batching.NOT_ANSWERED} (asked 3 time(s))"
    assert reads[-1].asked and not any(r["answered"] for r in reads[-1].records)


async def test_a_follow_up_that_answers_nothing_is_the_last(seen):
    model = _Model(lambda n, asked: asked[:3] if n == 1 else [], rounds=5)
    reads = await _read(_unit(8), model)
    assert len(model.asked) == 2 == seen["billed"]
    assert len(_paths(reads, failed=True)) == 5


async def test_with_no_follow_up_rounds_one_call_is_made(seen):
    model = _Model(lambda n, asked: asked[:3], rounds=0)
    assert len(_paths(await _read(_unit(8), model), failed=True)) == 5
    assert len(model.asked) == 1


async def test_a_large_group_is_split_and_its_leftovers_share_a_call(seen):
    model = _Model(lambda n, asked: asked[:3] if n <= 2 else asked, cap=5)
    reads = await _read(_unit(8), model)
    assert model.asked == [["F0", "F1", "F2", "F3"], ["F4", "F5", "F6", "F7"], ["F3", "F7"]]
    assert seen == {"searches": 1, "billed": 3}
    assert sorted(_paths(reads, failed=False)) == [f"F{i}" for i in range(8)]


async def test_a_failed_call_is_not_repeated_and_loses_only_its_own_fields(seen):
    def reply(n: int, asked: list[str]) -> list[str]:
        if n == 1:
            raise ModelCallFailed("timeout", 4)
        return asked

    model = _Model(reply, cap=5)
    reads = await _read(_unit(8), model)
    assert len(model.asked) == 2 == seen["billed"]
    assert _paths(reads, failed=True) == ["F0", "F1", "F2", "F3"]
    assert "timeout" in str(reads[0].error)


async def test_records_keep_the_units_order(seen):
    model = _Model(lambda n, asked: asked[4:] if n == 1 else asked)
    records = await batching.extract_unit(
        ctx=_Ctx(), unit=_unit(8), client=model)  # type: ignore[arg-type]
    assert [r["field_name"] for r in records] == [f"name {i}" for i in range(8)]


async def test_no_call_is_made_once_the_lease_is_lost(seen):
    ctx = _Ctx()

    def reply(n: int, asked: list[str]) -> list[str]:
        ctx.stop = LeaseLost("j")
        return asked[:1]

    model = _Model(reply)
    with pytest.raises(LeaseLost):
        await _read(_unit(8), model, ctx)
    assert len(model.asked) == 1 == seen["billed"]


async def test_the_lease_is_renewed_while_a_call_runs(seen):
    """The client is synchronous. Called on the event loop it stopped the
    heartbeat for the whole call, so a slow one let the job run twice."""
    renewals: list[float] = []

    async def renew() -> None:
        renewals.append(time.perf_counter())

    window: list[float] = []

    def slow(n: int, asked: list[str]) -> list[str]:
        window.append(time.perf_counter())
        time.sleep(0.5)
        window.append(time.perf_counter())
        return asked

    async with LeaseKeeper(renew, interval=0.05):
        await asyncio.sleep(0)
        await _read(_unit(2), _Model(slow))
    assert sum(window[0] < t < window[1] for t in renewals) >= 2
