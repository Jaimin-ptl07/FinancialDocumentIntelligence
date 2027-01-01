"""What a Processing run covers, and which of its steps may be queued now (E2 spec
§4.2). Pure: decided from recorded runs, like `DagResolver` itself."""

from collections.abc import Collection

from fdi.modules.documents.pipeline.resolver import DagResolver, RunHistory


def run_plan(resolver: DagResolver, history: RunHistory, from_stage: str) -> frozenset[str]:
    """The steps a request for `from_stage` covers: it and everything after it, and
    the same for each out-of-date step those need (`DagResolver.repairs`)."""
    starts = [from_stage, *resolver.repairs(history, from_stage)]
    return frozenset(step for start in starts for step in resolver.plan(start))


def waits_for(resolver: DagResolver, stage: str, pending: Collection[str]) -> bool:
    """Whether one of the `pending` steps comes before `stage`. Its finish puts
    `stage` out of date, so running `stage` now would run it twice."""
    return any(stage != step and stage in resolver.plan(step) for step in pending)


def ready_steps(
    resolver: DagResolver,
    history: RunHistory,
    *,
    plan: frozenset[str],
    open_steps: frozenset[str],
    stopped: frozenset[str],
) -> list[str]:
    """The steps of `plan` to queue now, in topological order: out of date, every
    input current and not about to be replaced, and neither open nor stopped."""
    unsettled = resolver.unsettled(history)
    return [
        name
        for name in resolver.topological_order()
        if name in plan & unsettled - open_steps - stopped
        and unsettled.isdisjoint(resolver.dependencies(name))
        and not waits_for(resolver, name, open_steps)
    ]
