"""What a Processing run covers and which of its steps may be queued now
(E2 spec §4.2), from recorded runs alone. Pure."""

from datetime import UTC, datetime, timedelta

from fdi.modules.documents import DagResolver, StageContext
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.pipeline.planning import ready_steps, run_plan, waits_for

T0 = datetime(2026, 1, 1, tzinfo=UTC)
NONE: frozenset[str] = frozenset()


class _S:
    version = 1

    def __init__(self, name: str, *deps: str) -> None:
        self.name, self.deps = name, deps

    async def run(self, ctx: StageContext) -> object:
        return {}


def _dag(*extra: _S) -> DagResolver:
    """a -> b, c -> d(b, c)"""
    stages = (_S("a"), _S("b", "a"), _S("c", "a"), _S("d", "b", "c"), *extra)
    return DagResolver({s.name: s for s in stages})


def _run(out: str, began: int, finished: int) -> CompletedRun:
    return CompletedRun(output_hash=out, artifact_key=f"k/{out}",
                        began_at=T0 + timedelta(seconds=began),
                        finished_at=T0 + timedelta(seconds=finished))


ALL = frozenset("abcd")
A, B, C, D = [_run("a1", 0, 1)], [_run("b1", 2, 3)], [_run("c1", 2, 4)], [_run("d1", 5, 6)]
FINISHED = {"a": A, "b": B, "c": C, "d": D}


def test_a_new_report_starts_with_its_first_step() -> None:
    assert ready_steps(_dag(), {}, plan=ALL, open_steps=NONE, stopped=NONE) == ["a"]


def test_steps_that_became_ready_together_come_in_topological_order() -> None:
    assert ready_steps(_dag(), {"a": A}, plan=ALL, open_steps=NONE, stopped=NONE) == ["b", "c"]


def test_a_fan_in_is_ready_once_after_its_last_input() -> None:
    resolver = _dag()
    assert ready_steps(resolver, {"a": A, "b": B}, plan=ALL,
                       open_steps=frozenset("c"), stopped=NONE) == []
    assert ready_steps(resolver, {"a": A, "b": B, "c": C}, plan=ALL,
                       open_steps=NONE, stopped=NONE) == ["d"]


def test_a_fan_in_waits_for_an_input_that_is_running_again() -> None:
    """Both inputs hold a current result, but `c` (or `a` above it) is about to
    replace it: queueing `d` now would run it twice."""
    history = {**FINISHED, "b": [*B, _run("b2", 10, 11)]}
    for upstream in "ac":
        assert ready_steps(_dag(), history, plan=ALL,
                           open_steps=frozenset(upstream), stopped=NONE) == []


def test_an_open_or_stopped_step_is_not_ready() -> None:
    history = {"a": A}
    assert ready_steps(_dag(), history, plan=ALL,
                       open_steps=frozenset("b"), stopped=frozenset("c")) == []


def test_what_needs_a_stopped_step_waits_and_the_rest_continues() -> None:
    history = {"a": A, "b": B}
    resolver = _dag(_S("e", "b"))
    assert ready_steps(resolver, history, plan=ALL | {"e"},
                       open_steps=NONE, stopped=frozenset("c")) == ["e"]


def test_steps_outside_the_plan_are_never_ready() -> None:
    """A step added after an old Report was processed has never run for it."""
    resolver = _dag(_S("new", "a"))
    assert ready_steps(resolver, FINISHED, plan=run_plan(resolver, FINISHED, "d"),
                       open_steps=NONE, stopped=NONE) == []


def test_a_step_whose_input_changed_while_it_ran_is_ready_again() -> None:
    history = {**FINISHED, "b": [*B, _run("b2", 8, 12)], "d": [*D, _run("d2", 10, 14)]}
    assert ready_steps(_dag(), history, plan=ALL, open_steps=NONE, stopped=NONE) == ["d"]


def test_the_plan_covers_repairs_and_what_follows_them() -> None:
    """`b` was overtaken by `a` and never ran again. A request for `d` must
    rebuild it, and with it `side`, which also reads `b`."""
    resolver = _dag(_S("side", "b"))
    history = {"a": [*A, _run("a2", 10, 11)], "b": B, "c": [*C, _run("c2", 12, 13)], "d": D,
               "side": [_run("s1", 5, 6)]}
    assert resolver.repairs(history, "d") == ["b"]
    assert run_plan(resolver, history, "d") == {"b", "side", "d"}


def test_the_plan_of_a_settled_report_is_the_step_and_what_follows() -> None:
    assert run_plan(_dag(), FINISHED, "b") == {"b", "d"}


def test_a_step_waits_for_pending_steps_above_it_only() -> None:
    resolver = _dag()
    assert waits_for(resolver, "d", {"a"})
    assert not waits_for(resolver, "b", {"b", "c", "d"})
