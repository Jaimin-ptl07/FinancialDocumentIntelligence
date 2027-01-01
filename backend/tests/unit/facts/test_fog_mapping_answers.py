"""The real `fog_mapping` step over saved answers: what is tried again, what becomes a gap
and what a Retry asks. Over the in-memory worker of documents/test_run_step.py."""

import re
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from fdi.modules.documents import DagResolver
from fdi.modules.documents.domain.keys import output_hash
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.services.processing import ReportBusy
from fdi.modules.extraction.domain.extractor import ExtractResult
from fdi.modules.extraction.services.extractor.prompting import FakeExtractorClient
from fdi.modules.facts.domain.fog.mapping import CHECK_QUESTION
from fdi.modules.facts.stages.fog_mapping import FogMappingStage, build_mapping
from fdi.modules.facts.stages.fog_reason import FogReasonStage
from fdi.shared.llm.paid import CallsFailed
from fdi.shared.llm.pricing import LlmCallUsage
from tests.unit.documents.conftest import Health, health  # noqa: F401
from tests.unit.documents.test_failures import from_openai, given_up
from tests.unit.documents.test_run_step import Stage, Worker, worker  # noqa: F401
from tests.unit.documents.test_semantic_answers import LLM, NO_BREAKERS, attempts, try_on
from tests.unit.facts import test_fog_mapping_stage as bodies

GROUPS = range(1, 5)
CHECK = 0  # in `Model.asked`: the question whether Azure is there
SCHEMA = {"modules": [{
    "module_id": "profit_and_loss", "statement": "profit_and_loss",
    "retrieval_units": [{"unit_id": "RU", "fields": [
        {"tag": "TCEXP", "field_name": "Travel and conveyance", "origin": "extracted",
         "note_aliases": ["travel expenses"]},
        *({"tag": f"C{n}", "field_name": f"Concept number {n}", "origin": "extracted"}
          for n in GROUPS)]}]}]}


def note(n: int, *labels: str) -> tuple[dict[str, object], list[dict[str, object]]]:
    parent = f"nt:consolidated:{n}"
    return ({"id": parent, "ref": str(n), "title": f"Group {n}"},
            [{"id": f"li:{n}:{i}", "parent": parent, "origin": "note", "label": label,
              "current": 100.0 * n + i} for i, label in enumerate(labels)])


def fog() -> dict[str, object]:
    """Four groups, each with one line that only the model can map, and a fifth without."""
    notes = [*(note(n, f"Mystery {'x' * n}") for n in GROUPS), note(5, "Travel expenses")]
    return {"doc_id": "doc", "bases": {"consolidated": {
        "statements": [], "notes": [head for head, _ in notes],
        "line_items": [line for _, lines in notes for line in lines], "edges": []}}}


class Killed(BaseException):
    """The worker is gone: no handler runs."""


class Model:
    """An `ExtractorClient`. `reply` gives its answer about a group, or raises."""

    def __init__(self) -> None:
        self.asked: list[int] = []
        self.reply: Callable[[int], Mapping[str, object]] = lambda n: {"1": f"C{n}"}

    def extract(self, *, system: str, user: str, meta: object) -> ExtractResult:
        title = re.search(r"TITLE: Group (\d)", user)
        assert title is not None or user == CHECK_QUESTION
        self.asked.append(n := int(title[1]) if title else CHECK)
        return ExtractResult(self.reply(n), LlmCallUsage("m", 1, 1, 1))

    def fails(self, *groups: int, error: Exception) -> None:
        def reply(n: int) -> Mapping[str, object]:
            if n in groups:
                raise error
            return {"1": f"C{n}"}
        self.reply = reply

    def recovers(self) -> None:
        self.reply = lambda n: {"1": f"C{n}"}


class Mapped(Worker):
    """fog_objects -> fog_mapping -> fog_reason, where the last two are the real ones."""

    def __init__(self) -> None:
        super().__init__()
        self.objects = Stage("fog_objects")
        self.objects.output = fog()
        self.registry = StageRegistry()
        for stage in (self.objects, FogMappingStage(), FogReasonStage()):
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())
        self.model = Model()
        self.services = {"schema": SCHEMA, "extractor": self.model}

    def of(self, stage: str) -> list[Any]:
        return [s for s in self.steps if s.stage_name == stage]

    def ends(self, stage: str = "fog_mapping") -> list[str]:
        return [s.error_kind or s.status for s in self.of(stage)]

    def result(self) -> Any:
        return self.store.objects[self.of("fog_mapping")[-1].artifact_key]

    def tags(self) -> dict[str, str]:
        return {p["line_item"]: p["tag"] for p in self.result()["bases"]["consolidated"]["proof"]}

    def figures(self) -> dict[str, float]:
        """As `fog_reason` last gave them."""
        body: Any = self.store.objects[self.of("fog_reason")[-1].artifact_key]
        return dict(body["bases"]["consolidated"]["facts"])


@pytest.fixture
async def report(worker: Worker) -> Mapped:  # noqa: F811  -- for its patches
    report = Mapped()
    worker.lease.worker = report
    report.lease = worker.lease
    await report.request("fog_objects")
    await report.deliver("fog_objects")
    return report


def gap(*groups: int) -> dict[str, object]:
    return {"line_groups": [{"basis": "consolidated", "title": f"Group {n}"} for n in groups]}


WHOLE = {"li:1:0": "C1", "li:2:0": "C2", "li:3:0": "C3", "li:4:0": "C4", "li:5:0": "TCEXP"}


# --- without failures nothing changes --------------------------------------------------------


@pytest.mark.parametrize(("fog_body", "schema", "reply", "expected"), [
    (bodies._FOG, bodies._SCHEMA, {"1": "FACEXP"},
     "7926ca7c12a98abc9869731a04237bbab7ad87af16d9a9936842fea278e09a7d"),
    (bodies._FOG, bodies._SCHEMA, {"1": "unmapped"},
     "0388d07683ced24c94c2f2eddb172733c611eb461118e6c582f924a27b19448a"),
    (bodies._FOG, bodies._SCHEMA, {},
     "0388d07683ced24c94c2f2eddb172733c611eb461118e6c582f924a27b19448a"),
    (bodies._FOG_DUP, bodies._SCHEMA_DUP, {"1": "SEGA", "2": "SEGB"},
     "b8d69b87bb5e11b8ed73e9a7d21f9dc7d3a8676d97dfde5927af516a569ca23d"),
    (bodies._FOG_EPS, bodies._SCHEMA_EPS, {"1": "EPSB"},
     "4ee2ea94ccc514324a6f13d887bc1f6b4d40f2e610a1a6effce285ab5476dd1f"),
])
def test_the_result_is_the_one_of_the_release_before(
    fog_body: Any, schema: Any, reply: Mapping[str, object], expected: str
) -> None:
    """The hashes were taken from that release. Another one would make old Reports' later
    steps run again."""
    body = build_mapping(fog_body, schema, client=FakeExtractorClient([reply]), store=None)
    assert output_hash(body) == expected


def test_so_is_one_that_was_billed() -> None:
    class Client:
        def extract(self, **_: object) -> ExtractResult:
            return ExtractResult({"1": "FACEXP"}, LlmCallUsage("m", 1, 1, 1))

    body = build_mapping(bodies._FOG, bodies._SCHEMA, client=Client(), store=None)
    assert output_hash(body) == (
        "3b329ce8dee8d901340d71057b66d933f93a0b6f66c0cdc59a860b04cf08a48f")


async def test_a_result_from_saved_answers_is_the_same(report: Mapped) -> None:
    await report.drain()
    first = report.of("fog_mapping")[-1]
    report.store.objects.pop(first.artifact_key)
    await report.request("fog_mapping")
    await report.drain()
    again = report.of("fog_mapping")[-1]
    assert (again.output_hash, again.artifact_key) == (first.output_hash, first.artifact_key)
    assert report.model.asked == [1, 2, 3, 4]


# --- what fails -----------------------------------------------------------------------------------


async def test_a_temporary_failure_is_tried_again_and_only_what_failed(report: Mapped) -> None:
    report.model.fails(2, error=given_up("timeout"))
    await report.deliver("fog_mapping")
    assert report.ends() == ["unavailable", "queued"], "its kind is known to the retries"
    assert not any("/fog_mapping/" in key for key in report.store.objects)
    report.model.recovers()
    await report.drain()
    assert report.ends() == ["unavailable", "done"]
    assert report.model.asked == [1, 2, 3, 4, 2]
    assert report.of("fog_mapping")[-1].gaps is None and report.tags() == WHOLE
    assert report.runs[-1].outcome != "with_gaps"


async def test_a_refused_group_is_a_gap_and_the_others_keep_their_mapping(
    report: Mapped,
) -> None:
    report.model.fails(2, error=from_openai(400))
    await report.drain()
    assert report.ends() == ["done"] and report.of("fog_mapping")[0].gaps == gap(2)
    assert report.tags() == {k: v for k, v in WHOLE.items() if k != "li:2:0"}
    [line] = report.result()["bases"]["consolidated"]["unmapped"]
    assert line == {"label": "Mystery xx", "reason": "model_call_failed", "line_item": "li:2:0"}
    assert report.runs[-1].gaps["fog_mapping"] == gap(2)  # type: ignore[index]


async def test_a_refused_key_makes_every_group_a_gap(report: Mapped) -> None:
    """Lines that need no model keep their Concept."""
    report.model.fails(*GROUPS, error=from_openai(401))
    await report.drain()
    assert report.ends() == ["done"] and report.of("fog_mapping")[0].gaps == gap(*GROUPS)
    assert report.model.asked == [1, 2, 3, 4] and report.tags() == {"li:5:0": "TCEXP"}


async def test_an_outage_never_becomes_a_gap(report: Mapped) -> None:
    report.model.fails(*GROUPS, error=given_up("timeout"))
    await report.drain(rules=NO_BREAKERS)
    assert report.ends() == ["unavailable"] * 5
    assert report.model.asked == [1, 2, 3] * 5, "three in a row are enough"


async def test_a_group_that_still_fails_at_the_end_is_a_gap(report: Mapped) -> None:
    report.model.fails(2, error=given_up("rate_limited"))
    await report.drain(rules=NO_BREAKERS)
    assert report.ends() == ["rate_limited"] * 4 + ["done"]
    assert report.of("fog_mapping")[-1].gaps == gap(2)
    assert report.model.asked == [1, 2, 3, 4, 2, 2, 2, 2]


# --- an outage never becomes a gap, as in test_semantic_answers.py ---------------------------


async def test_one_stubborn_group_becomes_a_gap(report: Mapped, health: Health) -> None:  # noqa: F811
    report.model.fails(2, error=given_up("timeout"))
    await try_on(report, health, "fog_mapping")
    assert attempts(report, "fog_mapping") == [1, 2, 3, 4, 5]
    assert report.ends()[-1] == "done" and report.of("fog_mapping")[-1].gaps == gap(2)
    assert report.model.asked == [1, 2, 3, 4] + [2, CHECK] * 4
    assert len(report.answers) == 3, "the sign is no answer of the Report"
    assert health.state(LLM) == "closed"


@pytest.mark.parametrize("away_from", [1, 2, 5])
async def test_an_outage_is_waited_out_whatever_is_left_to_ask(
    report: Mapped, health: Health, away_from: int  # noqa: F811
) -> None:
    def reply(n: int) -> Mapping[str, object]:
        if n == 2 or attempts(report, "fog_mapping")[-1] >= away_from:
            raise given_up("timeout")
        return {"1": f"C{n}"}

    report.model.reply = reply
    await try_on(report, health, "fog_mapping")
    assert report.queued() == ["fog_mapping"] and health.state(LLM) == "open"
    assert attempts(report, "fog_mapping")[-1] <= max(3, away_from)
    report.model.recovers()
    await try_on(report, health, "fog_mapping")
    assert report.ends()[-1] == "done" and report.of("fog_mapping")[-1].gaps is None
    assert report.tags() == WHOLE


async def test_three_stubborn_groups_apart_become_gaps(
    report: Mapped, health: Health  # noqa: F811
) -> None:
    """From the second attempt on only a saved answer lies between them. Azure answers the
    check, so the others keep their figures."""
    report.model.fails(1, 2, 4, error=given_up("timeout"))
    await try_on(report, health, "fog_mapping")
    assert attempts(report, "fog_mapping") == [1, 2, 3, 4, 5]
    assert report.ends()[-1] == "done" and report.of("fog_mapping")[-1].gaps == gap(1, 2, 4)
    assert report.tags() == {"li:3:0": "C3", "li:5:0": "TCEXP"}
    assert report.queued() == ["fog_reason"]
    assert report.model.asked == [1, 2, 3, 4, CHECK] + [1, 2, 4, CHECK] * 4


async def test_the_count_starts_anew_after_an_answered_check(
    report: Mapped, health: Health  # noqa: F811
) -> None:
    report.model.fails(*GROUPS, error=given_up("timeout"))
    await report.deliver("fog_mapping", rules=NO_BREAKERS)
    assert report.model.asked == [1, 2, 3], "without breakers nothing tells it from an outage"
    report.model.asked.clear()

    def only_the_check(n: int) -> Mapping[str, object]:
        if n != CHECK:
            raise given_up("timeout")
        return {}

    report.model.reply = only_the_check
    await report.deliver("fog_mapping")
    assert report.model.asked == [1, 2, 3, CHECK, 4, CHECK]


async def test_a_refusal_is_a_sign_too(report: Mapped, health: Health) -> None:  # noqa: F811
    def reply(n: int) -> Mapping[str, object]:
        if n in (1, 2):
            raise given_up("timeout") if n == 1 else from_openai(400)
        return {"1": f"C{n}"}

    report.model.reply = reply
    await try_on(report, health, "fog_mapping")
    assert report.of("fog_mapping")[-1].gaps == gap(1, 2)
    assert CHECK not in report.model.asked


async def test_a_check_is_on_record_whether_it_is_answered_or_not(report: Mapped) -> None:
    report.model.fails(4, error=given_up("timeout"))
    before = len(report.charges)
    await report.deliver("fog_mapping")
    assert report.model.asked == [1, 2, 3, 4, CHECK]
    assert len(report.charges) - before == 5
    report.model.fails(4, CHECK, error=given_up("timeout"))
    await report.deliver("fog_mapping")
    assert report.model.asked[5:] == [4, CHECK] and len(report.charges) - before == 7


# --- a fault of our own -----------------------------------------------------------------------


@pytest.mark.parametrize(("error", "kind"), [
    (KeyError("a bug"), "code_error"), (MemoryError(), "resource")])
async def test_a_step_whose_every_call_failed_by_our_own_fault_fails(
    report: Mapped, error: Exception, kind: str
) -> None:
    """Its gaps would look like something Azure had refused, and nobody would look."""
    report.model.fails(*GROUPS, error=error)
    await report.drain()
    assert set(report.ends()) == {kind} and CHECK not in report.model.asked
    assert not any("/fog_mapping/" in key for key in report.store.objects)


@pytest.mark.parametrize("others", ["answered", "refused"])
async def test_one_such_call_among_others_is_a_gap(report: Mapped, others: str) -> None:
    def reply(n: int) -> Mapping[str, object]:
        if n == 2:
            raise KeyError("a bug")
        if others == "refused":
            raise from_openai(400)
        return {"1": f"C{n}"}

    report.model.reply = reply
    await report.drain()
    assert report.ends() == ["done"] and "li:5:0" in report.tags()
    assert report.of("fog_mapping")[-1].gaps == (gap(2) if others == "answered" else gap(*GROUPS))


@pytest.mark.parametrize("reply", [{}, {"1": "NO_SUCH_CONCEPT"}, {"1": 7}, {"other": "C1"}])
async def test_a_reply_that_is_no_use_is_not_paid_for_again(
    report: Mapped, reply: Mapping[str, object]
) -> None:
    def answer(n: int) -> Mapping[str, object]:
        if n == 3 and report.model.asked.count(3) == 1:
            raise Killed
        return reply if n == 1 else {"1": f"C{n}"}

    report.model.reply = answer
    with pytest.raises(Killed):
        await report.deliver("fog_mapping")
    report.of("fog_mapping")[-1].status = "queued"  # as after the sweep
    await report.drain()
    assert report.model.asked == [1, 2, 3, 3, 4]
    assert report.of("fog_mapping")[-1].gaps is None
    [line] = report.result()["bases"]["consolidated"]["unmapped"]
    assert line["reason"] == "model_said_unmapped", "as it always was"


async def test_a_lost_lease_is_no_gap(report: Mapped) -> None:
    def lose(n: int) -> Mapping[str, object]:
        report.lease.lost = n == 2
        return {"1": f"C{n}"}

    report.model.reply = lose
    assert await report.deliver("fog_mapping") == ()
    assert report.ends() == ["running"] and report.model.asked == [1, 2]


def test_without_saved_answers_an_outage_is_raised_too() -> None:
    """As in an evaluation, which would otherwise score a mapping that was not made."""
    model = Model()
    model.fails(*GROUPS, error=given_up("timeout"))
    with pytest.raises(CallsFailed):
        build_mapping(fog(), SCHEMA, client=model, store=None)


# --- a Retry fills the gaps --------------------------------------------------------------------


@pytest.fixture
async def with_gap(report: Mapped) -> Mapped:
    report.model.fails(2, error=from_openai(400))
    await report.drain()
    report.model.recovers()
    report.model.asked.clear()
    return report


async def test_a_retry_asks_only_what_is_missing_and_updates_the_figures(
    with_gap: Mapped,
) -> None:
    first = with_gap.of("fog_mapping")[-1]
    before = dict(with_gap.store.objects)
    assert "C2" not in with_gap.figures()
    await with_gap.request("fog_mapping", retry=True)
    await with_gap.drain()
    filled = with_gap.of("fog_mapping")[-1]
    assert with_gap.model.asked == [2]
    assert filled.gaps is None and with_gap.tags() == WHOLE
    assert filled.artifact_key != first.artifact_key
    assert filled.input_hash == first.input_hash, "made from the same inputs"
    assert before.items() <= with_gap.store.objects.items(), "the earlier one is as it was"
    assert with_gap.ends("fog_reason") == ["done", "done"] and with_gap.figures()["C2"] == 200.0
    assert with_gap.runs[-1].gaps is None or "fog_mapping" not in with_gap.runs[-1].gaps


async def test_reprocessing_fills_nothing_and_keeps_what_was_filled(with_gap: Mapped) -> None:
    await with_gap.request("fog_mapping")
    await with_gap.drain()
    assert with_gap.model.asked == [] and with_gap.of("fog_mapping")[-1].gaps == gap(2)
    await with_gap.request("fog_mapping", retry=True)
    await with_gap.drain()
    for stage in ("fog_mapping", "fog_objects"):
        await with_gap.request(stage)
        await with_gap.drain()
        assert with_gap.of("fog_mapping")[-1].gaps is None and with_gap.tags() == WHOLE
    assert with_gap.model.asked == [2]


async def test_a_retry_asks_a_refused_group_once(with_gap: Mapped) -> None:
    with_gap.model.fails(2, error=from_openai(400))
    await with_gap.request("fog_mapping", retry=True)
    await with_gap.deliver("fog_mapping")
    await with_gap.request("fog_mapping", retry=True)  # pressed again, in the same run
    await with_gap.drain()
    assert with_gap.model.asked == [2]
    assert [s.gaps for s in with_gap.of("fog_mapping")] == [gap(2)] * 3
    await with_gap.request("fog_mapping", retry=True)
    await with_gap.drain()
    assert with_gap.model.asked == [2, 2], "the next Retry asks once more"


async def test_an_outage_during_a_retry_keeps_the_earlier_result(with_gap: Mapped) -> None:
    with_gap.model.fails(2, error=given_up("timeout"))
    await with_gap.request("fog_mapping", retry=True)
    await with_gap.deliver("fog_mapping")
    with_gap.model.recovers()
    await with_gap.drain()
    assert with_gap.ends()[1:] == ["unavailable", "done"]
    assert with_gap.model.asked == [2, CHECK, 2] and with_gap.tags() == WHOLE


async def test_a_retry_does_not_join_a_run_that_is_none(with_gap: Mapped) -> None:
    """That one would leave the gaps, and the person would not be told."""
    await with_gap.request("fog_reason")
    with pytest.raises(ReportBusy):
        await with_gap.request("fog_mapping", retry=True)


async def test_a_lost_result_is_made_again_from_the_answers(report: Mapped) -> None:
    await report.drain()
    for stage in ("fog_mapping", "fog_reason"):
        report.store.objects.pop(report.of(stage)[-1].artifact_key)
    original = report.store.get_json

    async def get_json(key: str) -> object:
        if key not in report.store.objects:
            from tests.unit.documents.test_lost_results import no_such_key
            raise no_such_key(key)
        return await original(key)

    report.store.get_json = get_json  # type: ignore[method-assign]
    await report.request("fog_reason")
    await report.drain()
    assert report.ends() == ["done", "done"]
    assert report.ends("fog_reason") == ["done", "missing_input", "done"]
    assert (report.runs[-1].outcome, report.runs[-1].gaps) == ("complete", None)
    assert report.model.asked == [1, 2, 3, 4]


# --- results of the release before --------------------------------------------------------------


async def test_an_old_result_says_that_it_has_gaps_and_is_not_paid_for_again(
    with_gap: Mapped,
) -> None:
    """Its answers were not saved, so filling it would cost as much as all of it."""
    step = with_gap.of("fog_mapping")[-1]
    body = with_gap.store.objects[step.artifact_key]
    assert isinstance(body, dict)
    del body["gaps"]
    step.gaps = None
    with_gap.answers.clear()
    for _ in range(2):
        await with_gap.request("fog_mapping", retry=True)
        await with_gap.drain()
        assert with_gap.of("fog_mapping")[-1].gaps == {"line_groups": [], "unnamed": 1}
    assert with_gap.model.asked == []
