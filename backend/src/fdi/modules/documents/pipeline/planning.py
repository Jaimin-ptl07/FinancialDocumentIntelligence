"""What a Processing run covers, and which of its steps may be queued now (E2 spec
§4.2). Pure: decided from recorded runs, like `DagResolver` itself."""

from collections.abc import Collection

from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory


def with_effects(resolver: DagResolver, plan: Collection[str]) -> frozenset[str]:
    """`plan` and the effects its results lead to. A plan stored before those were steps
    does not name them, and its Report must still be filed and projected."""
    followed = {effect for step in plan if not resolver.is_effect(step)
                for effect in resolver.successors(step) if resolver.is_effect(effect)}
    return frozenset(followed.union(plan))


def run_plan(resolver: DagResolver, history: RunHistory, from_stage: str) -> frozenset[str]:
    """The steps a request for `from_stage` covers: it and everything after it, and
    the same for each out-of-date step those need (`DagResolver.repairs`). An effect is
    left out when something it needs was never made and is not made now either."""
    starts = [from_stage, *resolver.repairs(history, from_stage)]
    plan = {step for start in starts for step in resolver.plan(start)}

    def possible(step: str) -> bool:
        return all(dep in plan or history.get(dep) for dep in resolver.dependencies(step)
                   if not resolver.is_effect(dep))

    return frozenset(step for step in plan
                     if step == from_stage or not resolver.is_effect(step) or possible(step))


def waits_for(resolver: DagResolver, stage: str, pending: Collection[str]) -> bool:
    """Whether one of the `pending` steps comes before `stage`. Its finish puts
    `stage` out of date, so running `stage` now would run it twice."""
    return any(stage != step and stage in resolver.plan(step) for step in pending)


def must_wait(resolver: DagResolver, stage: str, pending: Collection[str]) -> bool:
    """Whether a queued step stays queued for the `pending` ones. An effect does not: to
    run twice costs nothing, and a correction should count now."""
    return not resolver.is_effect(stage) and waits_for(resolver, stage, pending)


def ready_steps(
    resolver: DagResolver,
    history: RunHistory,
    *,
    plan: frozenset[str],
    open_steps: frozenset[str],
    stopped: frozenset[str],
) -> list[str]:
    """The steps of `plan` to queue now, in topological order: out of date, every
    input current and not about to be replaced, and neither open nor stopped. An effect
    takes an input that is out of date as it is, unless this run makes it again."""
    unsettled = resolver.unsettled(history)

    def inputs_ready(name: str) -> bool:
        if not resolver.is_effect(name):
            return unsettled.isdisjoint(resolver.dependencies(name))
        return (resolver.has_inputs(history, name)
                and (unsettled & plan).isdisjoint(resolver.dependencies(name)))

    return [
        name
        for name in resolver.topological_order()
        if name in plan & unsettled - open_steps - stopped
        and inputs_ready(name)
        and not waits_for(resolver, name, open_steps)
    ]
