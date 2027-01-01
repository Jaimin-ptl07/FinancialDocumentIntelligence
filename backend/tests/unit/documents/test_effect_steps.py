"""Steps that write to Postgres instead of only making an artifact (`effect`; E2 spec
§4.2): when one is owed, what it waits for, and that it never brings a paid step with it.

The DAG is the real one in small: issuer -> link, and (reason, link) -> facts."""

from datetime import UTC, datetime, timedelta

import pytest

from fdi.modules.documents import DagResolver, StageContext
from fdi.modules.documents.domain.keys import derived_input_hash
from fdi.modules.documents.domain.run_facts import CompletedRun, RunFacts
from fdi.modules.documents.pipeline.planning import (
    must_wait,
    ready_steps,
    run_plan,
    with_effects,
)
from fdi.modules.documents.services import processing
from tests.unit.documents.test_processing_service import Report

T0 = datetime(2026, 1, 1, tzinfo=UTC)
NONE: frozenset[str] = frozenset()


class _S:
    version = 1

    def __init__(self, name: str, *deps: str, effect: bool = False) -> None:
        self.name, self.deps, self.effect = name, deps, effect

    async def run(self, ctx: StageContext) -> object:
        return {}


RESOLVER = DagResolver({s.name: s for s in (
    _S("ocr"), _S("issuer", "ocr"), _S("mapping", "ocr"), _S("reason", "mapping"),
    _S("link", "issuer", effect=True), _S("facts", "reason", "link", effect=True))})
ALL = frozenset(RESOLVER.topological_order())


def _run(out: str, began: int, finished: int) -> CompletedRun:
    return CompletedRun(output_hash=out, artifact_key=f"k/{out}",
                        began_at=T0 + timedelta(seconds=began),
                        finished_at=T0 + timedelta(seconds=finished))


# Processed before `link` and `facts` were steps.
OLD = {"ocr": [_run("o", 0, 1)], "issuer": [_run("i", 2, 3)],
       "mapping": [_run("m", 2, 4)], "reason": [_run("r", 5, 6)]}
NEW = {**OLD, "link": [_run("l", 7, 8)], "facts": [_run("f", 9, 10)]}


# -- what is owed -------------------------------------------------------------------


def test_an_effect_is_owed_again_when_an_input_finishes_after_it_began() -> None:
    assert RESOLVER.unsettled(NEW) == set()
    filed_again = {**NEW, "link": [*NEW["link"], _run("l", 9, 11)]}
    assert RESOLVER.unsettled(filed_again) == {"facts"}, "the same result, but a new filing"


def test_an_effect_is_not_owed_because_its_input_is_itself_out_of_date() -> None:
    """Nobody is making `reason` again, so `facts` would be owed for ever."""
    history = {**NEW, "mapping": [*NEW["mapping"], _run("m2", 11, 12)]}
    assert RESOLVER.unsettled(history) == {"reason"}


def test_an_old_report_is_not_out_of_date_for_want_of_the_effects() -> None:
    facts = {name: RunFacts(version=1, output_hash=runs[-1].output_hash, input_hash=(
        derived_input_hash([OLD[d][-1].output_hash for d in RESOLVER.dependencies(name)])))
        for name, runs in OLD.items()}
    assert "link" not in RESOLVER.stale(facts) and "facts" not in RESOLVER.stale(facts)
    filed = {**facts, "facts": RunFacts(1, derived_input_hash(["r"]), "f")}
    assert "facts" not in RESOLVER.stale(filed), "its other input never ran"
    assert "facts" in RESOLVER.stale(
        {**filed, "reason": RunFacts(1, facts["reason"].input_hash, "r2")})


# -- what a request covers ------------------------------------------------------------


@pytest.mark.parametrize(("stage", "plan"), [
    ("facts", {"facts"}), ("link", {"link", "facts"}), ("issuer", {"issuer", "link", "facts"})])
def test_filing_and_facts_never_bring_back_what_the_reasoning_needs(
    stage: str, plan: set[str]
) -> None:
    """`reason` was overtaken long ago. Making it again is paid for, and was not asked."""
    history = {**OLD, "mapping": [*OLD["mapping"], _run("m2", 11, 12)]}
    assert RESOLVER.repairs(history, stage) == []
    assert run_plan(RESOLVER, history, stage) == plan


def test_a_plan_leaves_out_an_effect_that_cannot_be_made() -> None:
    """A Report read before there was a `reason`. Filing it again is all there is to do."""
    never_reasoned = {k: v for k, v in OLD.items() if k in ("ocr", "issuer")}
    assert run_plan(RESOLVER, never_reasoned, "issuer") == {"issuer", "link"}
    assert run_plan(RESOLVER, never_reasoned, "facts") == {"facts"}, "asked for by name"
    assert run_plan(RESOLVER, {}, "ocr") == ALL


def test_a_plan_from_before_the_effects_gets_the_ones_it_leads_to() -> None:
    assert with_effects(RESOLVER, {"ocr", "issuer", "mapping", "reason"}) == ALL
    assert with_effects(RESOLVER, {"issuer"}) == {"issuer", "link"}
    assert with_effects(RESOLVER, {"mapping"}) == {"mapping"}


# -- when it may start ------------------------------------------------------------------


def _ready(history: dict[str, list[CompletedRun]], plan: frozenset[str],
           open_steps: frozenset[str] = NONE) -> list[str]:
    return ready_steps(RESOLVER, history, plan=plan, open_steps=open_steps, stopped=NONE)


def test_an_effect_waits_for_the_inputs_this_run_makes() -> None:
    assert _ready(OLD, ALL) == ["link"]
    assert _ready({**OLD, "link": NEW["link"]}, ALL) == ["facts"]
    assert _ready({**OLD, "link": NEW["link"]}, ALL, frozenset({"mapping"})) == []


def test_an_effect_takes_an_input_nobody_makes_as_it_is() -> None:
    assert _ready(OLD, frozenset({"facts"})) == ["facts"], "this Report was filed before"
    outdated = {**OLD, "mapping": [*OLD["mapping"], _run("m2", 11, 12)]}
    assert _ready(outdated, frozenset({"facts"})) == ["facts"]
    assert _ready({"issuer": OLD["issuer"]}, frozenset({"facts"})) == [], "no reasoning"


def test_a_queued_effect_waits_for_nothing() -> None:
    assert not must_wait(RESOLVER, "facts", {"mapping", "facts"})
    assert must_wait(RESOLVER, "reason", {"mapping", "reason"})


# -- requests ------------------------------------------------------------------------------


class Processed(Report):
    resolver = RESOLVER

    async def run_all(self, *stages: str) -> None:
        for stage in stages:
            self.start(stage)
            await self.end(stage)


@pytest.fixture
async def report(monkeypatch: pytest.MonkeyPatch) -> Processed:
    monkeypatch.setattr(processing, "RegistryRepository", lambda s: s)
    monkeypatch.setattr(processing, "StepRepository", lambda s: s)
    report = Processed()
    await report.request("ocr")
    await report.run_all("ocr", "issuer", "link", "mapping", "reason", "facts")
    assert report.runs[-1].outcome == "complete"
    return report


async def test_facts_asked_for_start_at_once_and_follow_the_reasoning(report: Processed) -> None:
    """A correction while the Report is being reasoned over again: it counts now, on the
    figures there are, and again when the new ones are made."""
    await report.request("mapping")
    report.start("mapping")
    await report.request("facts")
    assert report.queued() == ["facts"]
    await report.run_all("facts")
    await report.end("mapping")
    await report.run_all("reason", "facts")
    assert report.queued() == []
    assert report.runs[-1].outcome == "complete"


async def test_a_correction_while_the_facts_are_stored_stores_them_again(
    report: Processed,
) -> None:
    await report.request("facts")
    report.start("facts")
    assert (await report.request("facts")).step_ids == ()
    await report.end("facts")
    await report.run_all("facts")
    assert report.queued() == []
    assert report.runs[-1].outcome == "complete"


async def test_facts_asked_for_before_there_is_any_reasoning_wait_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(processing, "RegistryRepository", lambda s: s)
    monkeypatch.setattr(processing, "StepRepository", lambda s: s)
    report = Processed()
    await report.request("ocr")
    await report.request("facts")
    assert report.queued() == ["ocr"]
    await report.run_all("ocr", "issuer", "link", "mapping", "reason", "facts")
    assert report.queued() == [], "once, not twice"
    assert report.runs[-1].outcome == "complete"


async def test_a_run_open_across_the_deploy_is_filed_and_projected(report: Processed) -> None:
    """Its plan was stored by the release before, which did both outside the steps."""
    await report.request("ocr")
    run = report.runs[-1]
    run.plan = ["ocr", "issuer", "mapping", "reason"]
    report.steps = [s for s in report.steps if s.stage_name not in ("link", "facts")]
    await report.run_all("ocr", "issuer", "link", "mapping", "reason", "facts")
    assert report.queued() == []
    assert (run.plan, run.outcome) == (RESOLVER.topological_order(), "complete")


async def test_a_backfill_stored_by_the_release_before_files_its_report(
    report: Processed,
) -> None:
    await report.request("issuer", only={"issuer"})
    await report.run_all("issuer", "link")
    assert report.queued() == []
    assert (report.runs[-1].plan, report.runs[-1].outcome) == (["issuer", "link"], "complete")
