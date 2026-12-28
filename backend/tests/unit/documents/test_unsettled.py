"""Which stages are not current, from recorded runs alone (#175). Pure."""

from datetime import UTC, datetime, timedelta

from fdi.modules.documents import DagResolver, StageContext
from fdi.modules.documents.domain.run_facts import CompletedRun

T0 = datetime(2026, 1, 1, tzinfo=UTC)


class _S:
    def __init__(self, name: str, deps: tuple[str, ...] = (), version: int = 1) -> None:
        self.name, self.deps, self.version = name, deps, version

    async def run(self, ctx: StageContext) -> object:
        return {}


def _run(out: str, began: int, finished: int) -> CompletedRun:
    return CompletedRun(output_hash=out, artifact_key=f"k/{out}",
                        began_at=T0 + timedelta(seconds=began),
                        finished_at=T0 + timedelta(seconds=finished))


def _fog() -> DagResolver:
    return DagResolver({s.name: s for s in (
        _S("ocr"), _S("objects", ("ocr",)), _S("mapping", ("objects",)),
        _S("reason", ("mapping", "objects")),
    )})


FRESH = {
    "ocr": [_run("o1", 0, 1)], "objects": [_run("b1", 2, 3)],
    "mapping": [_run("m1", 4, 5)], "reason": [_run("r1", 6, 7)],
}


def test_a_document_processed_in_order_is_settled() -> None:
    assert _fog().unsettled(FRESH) == set()


def test_a_stage_without_a_completed_run_is_unsettled() -> None:
    assert "reason" in _fog().unsettled({**FRESH, "reason": []})


def test_a_rerun_dependency_unsettles_everything_below_it() -> None:
    """Transitive: `mapping` is unsettled by `ocr` although `objects`, its only
    direct dependency, has not run again yet."""
    history = {**FRESH, "ocr": [*FRESH["ocr"], _run("o2", 10, 11)]}
    assert _fog().unsettled(history) == {"objects", "mapping", "reason"}


def test_a_rerun_with_the_same_output_still_waits_for_the_redelivery() -> None:
    """The live case: `objects` was a cache hit, but it dispatched `mapping`,
    which a version bump or a new prompt makes a rebuild."""
    history = {**FRESH, "objects": [*FRESH["objects"], _run("b1", 10, 11)]}
    assert _fog().unsettled(history) == {"mapping", "reason"}


def test_a_run_that_outlived_a_change_of_its_input_is_unsettled() -> None:
    """`mapping` finished after the new `objects`, but began before it."""
    history = {**FRESH, "objects": [*FRESH["objects"], _run("b2", 8, 12)],
               "mapping": [*FRESH["mapping"], _run("m2", 10, 14)]}
    assert "mapping" in _fog().unsettled(history)


def test_a_newer_version_alone_unsettles_nothing() -> None:
    """Nothing will rebuild it unless something dispatches it, so waiting
    for it would stall a partial reprocess forever."""
    resolver = DagResolver({s.name: s for s in (
        _S("ocr"), _S("objects", ("ocr",), version=9), _S("mapping", ("objects",)),
        _S("reason", ("mapping", "objects")))})
    assert resolver.unsettled(FRESH) == set()


def test_a_dependency_declared_after_the_run_does_not_unsettle_it() -> None:
    history = {k: v for k, v in FRESH.items() if k != "ocr"}
    assert _fog().unsettled(history) == {"ocr"}


def test_repairs_name_the_topmost_unsettled_stage_outside_the_plan() -> None:
    history = {**FRESH, "ocr": [*FRESH["ocr"], _run("o2", 10, 11)]}
    assert _fog().repairs(history, "reason") == ["objects"]


def test_nothing_is_repaired_that_the_plan_itself_will_run() -> None:
    history = {**FRESH, "ocr": [*FRESH["ocr"], _run("o2", 10, 11)]}
    assert _fog().repairs(history, "objects") == []
    assert _fog().repairs(FRESH, "reason") == []


def test_a_missing_dependency_is_repaired_but_a_missing_root_never_is() -> None:
    """A stage new to the DAG is built; the document's (billed) OCR is not
    started by a request to reprocess something else."""
    assert _fog().repairs({**FRESH, "mapping": []}, "reason") == ["mapping"]
    assert _fog().repairs({}, "reason") == []
