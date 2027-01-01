"""Pure DAG topology + staleness. No I/O: staleness is decided from recorded facts,
not by reading artifact blobs."""

from collections.abc import Mapping, Sequence
from graphlib import CycleError as _GraphlibCycleError
from graphlib import TopologicalSorter

from fdi.modules.documents.domain.keys import derived_input_hash
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.domain.run_facts import RunFacts as RunFacts
from fdi.modules.documents.pipeline.stage import Stage

# Every completed run of a document, by stage, oldest first.
RunHistory = Mapping[str, Sequence[CompletedRun]]


class CycleError(ValueError):
    """The registered stages form a dependency cycle."""


class DagResolver:
    def __init__(self, stages: dict[str, Stage]) -> None:
        for name, stage in stages.items():
            for dep in stage.deps:
                if dep not in stages:
                    raise ValueError(f"stage {name!r} has unknown dep {dep!r}")
        self._stages = stages
        # graphlib wants {node: predecessors}; deps ARE predecessors.
        sorter_graph: dict[str, set[str]] = {n: set(s.deps) for n, s in stages.items()}
        try:
            self._order: list[str] = list(TopologicalSorter(sorter_graph).static_order())
        except _GraphlibCycleError as exc:
            raise CycleError("stage dependency cycle") from exc

    def topological_order(self) -> list[str]:
        # static_order already respects deps; make ties deterministic by name within levels
        return sorted(self._order, key=lambda n: (self._depth(n), n))

    def _depth(self, name: str) -> int:
        deps = self._stages[name].deps
        return 0 if not deps else 1 + max(self._depth(d) for d in deps)

    def dependencies(self, name: str) -> tuple[str, ...]:
        return self._stages[name].deps

    def successors(self, name: str) -> list[str]:
        return sorted(n for n, s in self._stages.items() if name in s.deps)

    def plan(self, from_stage: str) -> list[str]:
        keep: set[str] = set()
        frontier = [from_stage]
        while frontier:
            cur = frontier.pop()
            if cur in keep:
                continue
            keep.add(cur)
            frontier.extend(self.successors(cur))
        return [n for n in self.topological_order() if n in keep]

    def unsettled(self, history: RunHistory) -> set[str]:
        """The stages with no output that is current: none at all, or one that
        a run of something upstream has overtaken (#175).

        A stage is settled when its latest run read the outputs its
        dependencies hold now and finished after they did, and they are settled
        too. "Finished after" is what waits for a rebuild whose inputs did not
        change (a version bump, a new prompt pin): a finishing dependency always
        dispatches the stage, so a run that is not newer has a redelivery coming.

        Versions are deliberately not compared: a bump nobody reprocessed has no
        redelivery coming, and waiting for it would stall the document. For the
        same reason a dependency that never ran (declared after this run) does
        not unsettle the stage."""
        out: set[str] = set()
        for name in self._order:
            runs = history.get(name)
            if not runs:
                out.add(name)
                continue
            for dep in self._stages[name].deps:
                upstream = history.get(dep)
                if not upstream:
                    continue
                read = [r for r in upstream if r.finished_at <= runs[-1].began_at]
                if (dep in out or not read
                        or read[-1].output_hash != upstream[-1].output_hash
                        or upstream[-1].finished_at > runs[-1].finished_at):
                    out.add(name)
                    break
        return out

    def repairs(self, history: RunHistory, from_stage: str) -> list[str]:
        """What to dispatch along with an explicit request for `from_stage`: the
        topmost unsettled stages its plan depends on but does not run. Their
        redelivery may have failed or been lost long ago, and the plan would
        wait for them forever. A stage without dependencies is never among them:
        a document with no OCR is not (paid to be) read by a side request."""
        unsettled = self.unsettled(history)
        plan = set(self.plan(from_stage))
        frontier = {d for n in plan for d in self._stages[n].deps} - plan
        seen: set[str] = set()
        roots: set[str] = set()
        while frontier:
            name = frontier.pop()
            if name in seen or name not in unsettled:
                continue
            seen.add(name)
            waiting = unsettled.intersection(self._stages[name].deps)
            if waiting:
                frontier |= waiting
            elif self._stages[name].deps:
                roots.add(name)
        return [n for n in self.topological_order() if n in roots]

    def stale(self, recorded: dict[str, RunFacts]) -> list[str]:
        out: list[str] = []
        for name in self.topological_order():
            stage = self._stages[name]
            rec = recorded.get(name)
            if rec is None or rec.version != stage.version:
                out.append(name)
                continue
            if stage.deps:
                expected = derived_input_hash(
                    [recorded[d].output_hash for d in stage.deps]
                    if all(d in recorded for d in stage.deps)
                    else ["<missing>"]
                )
                if rec.input_hash != expected:
                    out.append(name)
        return out
