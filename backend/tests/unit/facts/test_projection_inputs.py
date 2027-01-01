"""Which results of a Report its facts are projected from."""

from datetime import UTC, datetime, timedelta

from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.facts.domain.projection_inputs import projection_runs


def _run(name: str, at: int) -> CompletedRun:
    began = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=at)
    return CompletedRun(name, f"k/{name}", began, began + timedelta(seconds=30))


READ = {"ocr": [_run("o1", 0)], "fog_objects": [_run("b1", 1)],
        "fog_mapping": [_run("m1", 2)], "fog_reason": [_run("r1", 3)]}


def _used(history: dict[str, list[CompletedRun]]) -> dict[str, str | None]:
    return {stage: run and run.output_hash for stage, run in projection_runs(history).items()}


def test_a_report_read_once_uses_what_it_has() -> None:
    assert _used(READ) == {"ocr": "o1", "fog_objects": "b1", "fog_mapping": "m1",
                           "fog_reason": "r1"}


def test_a_report_being_read_again_is_projected_from_its_last_whole_reading() -> None:
    again = {**READ, "ocr": [*READ["ocr"], _run("o2", 10)],
             "fog_objects": [*READ["fog_objects"], _run("b2", 11)]}
    assert _used(again) == _used(READ)
    done = {**again, "fog_mapping": [*READ["fog_mapping"], _run("m2", 12)],
            "fog_reason": [*READ["fog_reason"], _run("r2", 13)]}
    assert _used(done) == {"ocr": "o2", "fog_objects": "b2", "fog_mapping": "m2",
                           "fog_reason": "r2"}


def test_what_was_never_made_is_missing() -> None:
    assert _used({"ocr": READ["ocr"]}) == {
        "ocr": "o1", "fog_objects": None, "fog_mapping": None, "fog_reason": None}
