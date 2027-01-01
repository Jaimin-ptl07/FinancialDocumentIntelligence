"""The task wrappers around a step: what a worker does with one `fdi.run_step` message,
and with an `fdi.run_stage` one from before steps were kept in Postgres (#216)."""

import pytest


@pytest.fixture
def worker(stub_fdi_env: None, monkeypatch: pytest.MonkeyPatch):
    """The tasks module, and what its task bodies did."""
    from fdi.workers import tasks

    done: list[tuple[str, ...]] = []

    async def deliver(step_id, rt, resolver):
        done.append(("deliver", step_id))
        if step_id == "broken":
            raise OSError("cannot claim it")

    async def request(self, *, doc_id, from_stage, correlation_id):
        done.append(("request", doc_id, from_stage, correlation_id))
        if doc_id == "deleted":
            raise ValueError("no document deleted")

    async def flush(self):
        done.append(("flush",))

    async def no_bucket(self):
        return None

    monkeypatch.setattr(tasks, "_deliver_step", deliver)
    monkeypatch.setattr(tasks.StepDispatcher, "request", request)
    monkeypatch.setattr(tasks.StepDispatcher, "flush", flush)
    monkeypatch.setattr("fdi.workers.composition.ArtifactStore.ensure_bucket", no_bucket)
    return tasks, done


def test_a_worker_sends_what_is_due_after_every_step(worker) -> None:
    """A place is free, whether the step was done, failed or could not be claimed."""
    tasks, done = worker
    tasks.run_step_task.apply(args=["s1"], kwargs={"correlation_id": "c"}, throw=True)
    assert done == [("deliver", "s1"), ("flush",)]
    with pytest.raises(OSError, match="cannot claim it"):
        tasks.run_step_task.apply(args=["broken"], throw=True)
    assert done[2:] == [("deliver", "broken"), ("flush",)]


def test_a_message_from_an_older_release_is_only_a_request(worker) -> None:
    tasks, done = worker
    tasks.run_stage_task.apply(args=["d", "fog_reason"], kwargs={"correlation_id": "c"},
                               headers={"fdi_chained": True}, throw=True)
    assert done == [("request", "d", "fog_reason", "c"), ("flush",)]


def test_a_message_for_a_report_that_is_gone_is_dropped(worker) -> None:
    tasks, done = worker
    tasks.run_stage_task.apply(args=["deleted", "ocr"], throw=True)
    assert [d[0] for d in done] == ["request"]
