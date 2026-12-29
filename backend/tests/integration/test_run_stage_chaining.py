"""The `fdi.run_stage` wrapper tells a delivery that follows from a finished
dependency from one that starts a chain (#175): only the latter may also
dispatch what its plan would otherwise wait for."""

import pytest


@pytest.fixture
def deliveries(stub_fdi_env: None, monkeypatch: pytest.MonkeyPatch):
    from fdi.workers import tasks

    seen: list[tuple[str, bool]] = []
    published: list[dict[str, object]] = []

    async def fake_run(doc_id, stage_name, run_id, correlation_id, *, requested):
        seen.append((stage_name, requested))
        return ["next"]

    monkeypatch.setattr(tasks, "_run_stage_async", fake_run)
    monkeypatch.setattr(tasks.run_stage_task, "apply_async",
                        lambda **options: published.append(options))
    return tasks.run_stage_task, seen, published


def test_a_message_from_a_dispatcher_starts_a_chain(deliveries) -> None:
    task, seen, _ = deliveries
    task.apply(args=["d", "fog_reason"], kwargs={"correlation_id": "c"}, throw=True)
    assert seen == [("fog_reason", True)]


def test_a_successor_is_published_as_part_of_the_chain(deliveries) -> None:
    task, seen, published = deliveries
    task.apply(args=["d", "fog_reason"], kwargs={"correlation_id": "c"}, throw=True)
    (options,) = published
    assert (options["args"], options["kwargs"]) == (["d", "next"], {"correlation_id": "c"})
    task.apply(**options, throw=True)
    assert seen[1] == ("next", False)
