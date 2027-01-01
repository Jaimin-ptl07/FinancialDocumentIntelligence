"""`run_step` on an effect step, over the in-memory worker of test_run_step.py."""

from collections.abc import Mapping

import pytest

from fdi.modules.documents import DagResolver, StageContext
from fdi.modules.documents.pipeline.effects import effect_access
from fdi.modules.documents.pipeline.registry import StageRegistry
from tests.unit.documents.test_run_step import Stage, Worker, worker  # noqa: F401


class Filing:
    """An effect after `b`, which adds to `written` what it read there."""

    name, version, deps, effect = "filing", 1, ("b",), True

    def __init__(self) -> None:
        self.written: list[object] = []
        self.missing: dict[str, object] | None = None
        self.lose_lease = False

    async def run(self, ctx: StageContext) -> object:
        access = effect_access(ctx)
        read = await ctx.read("b")
        async with access.session_factory() as s:
            if self.lose_lease:
                s.steps[-1].lease_token = "the next attempt's"  # type: ignore[attr-defined]
            await access.check_lease(s)
            self.written.append(read)
        return {"filed": True}

    def gaps(self, body: object) -> Mapping[str, object] | None:
        assert body == {"filed": True}
        return self.missing

    def key_material(self, services: Mapping[str, object]) -> str:
        return ""


@pytest.fixture
async def filed(worker: Worker) -> tuple[Worker, Filing]:  # noqa: F811
    filing = Filing()
    worker.stages = {"a": Stage("a"), "b": Stage("b", "a")}
    worker.registry = StageRegistry()
    for stage in (*worker.stages.values(), filing):
        worker.registry.register(stage)
    worker.resolver = DagResolver(worker.registry.all())
    await worker.request("a")
    await worker.drain()
    return worker, filing


async def test_an_effect_follows_its_input_and_ends_the_run(filed: tuple[Worker, Filing]) -> None:
    worker, filing = filed  # noqa: F811
    assert filing.written == [{"made": "b"}]
    assert worker.runs[-1].outcome == "complete"


async def test_an_effect_runs_again_on_the_same_input(filed: tuple[Worker, Filing]) -> None:
    worker, filing = filed  # noqa: F811
    await worker.request("filing")
    await worker.drain()
    assert len(filing.written) == 2
    receipts = [s.artifact_key for s in worker.steps if s.stage_name == "filing"]
    assert len(set(receipts)) == 2
    assert worker.stages["b"].calls == 1


async def test_an_effect_uses_an_input_that_is_out_of_date(filed: tuple[Worker, Filing]) -> None:
    """`a` was made again and `b` was not."""
    worker, filing = filed  # noqa: F811
    await worker.request("a")
    worker.stages["a"].output = {"made": "a again"}
    worker.store.objects = {k: v for k, v in worker.store.objects.items() if "/a/" not in k}
    await worker.deliver("a")
    worker.steps = [s for s in worker.steps if s.status == "done"]
    worker.runs[-1].finished_at = worker.now()
    assert "b" in worker.resolver.unsettled(await worker.completed_history("doc"))

    await worker.request("filing")
    await worker.drain()
    assert (len(filing.written), worker.stages["b"].calls) == (2, 1)
    assert worker.runs[-1].outcome == "complete"


async def test_an_effect_without_its_input_says_so(filed: tuple[Worker, Filing]) -> None:
    worker, _ = filed  # noqa: F811
    worker.steps = []
    await worker.request("filing")
    await worker.drain()
    assert worker.steps[-1].error == "filing needs b, which has no completed run"
    assert worker.runs[-1].outcome == "stopped"


async def test_a_worker_that_lost_the_step_writes_nothing(filed: tuple[Worker, Filing]) -> None:
    worker, filing = filed  # noqa: F811
    await worker.request("filing")
    filing.lose_lease = True
    assert await worker.deliver("filing") == ()
    assert len(filing.written) == 1
    assert worker.steps[-1].status == "running", "left to whoever has it now"


async def test_what_a_step_says_is_missing_is_kept_with_it(filed: tuple[Worker, Filing]) -> None:
    worker, filing = filed  # noqa: F811
    await worker.request("filing")
    filing.missing = {"awaiting_confirmation": True}
    await worker.drain()
    assert worker.steps[-1].gaps == {"awaiting_confirmation": True}
    assert worker.runs[-1].outcome == "with_gaps"


def test_no_other_stage_may_depend_on_an_effect() -> None:
    with pytest.raises(ValueError, match="effect"):
        DagResolver({"a": Stage("a"), "b": Stage("b", "a"), "filing": Filing(),
                     "after": Stage("after", "filing")})
