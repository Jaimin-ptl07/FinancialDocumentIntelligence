"""The transactional outbox and the stale-lease sweep (S6, ADR-0010).

No request is stranded between commit and publish: a run or job committed
but never published (the API died, the broker was down) is published by the
relay; a double publish executes once; a run or job whose worker died is
re-owed by the sweep and finishes.
"""

import uuid

import pytest
from sqlalchemy import text

from fdi.modules.agents.domain.responses import AgentResponse
from fdi.modules.documents import close_open_steps
from fdi.modules.jobs import (
    JobRepository,
    OutboxDispatcher,
    OutboxPublisher,
    OutboxRepository,
    execute_job,
    publish_pending,
    sweep_stale,
)
from tests.integration.agents.runtime.conftest import (
    RecordingAgent,
    make_stale,
    run_row,
    submit_run,
)
from tests.integration.conftest import job_services

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _boot_registries(stub_fdi_env: None) -> None:
    """The worker's composition root registers the outbox's stale sweepers
    and the job handlers at import (R3.2), as the relay and worker do. The
    sweeper of Reports' steps reads its lease from Settings."""
    import fdi.workers.composition  # noqa: F401


class Recorder:
    def __init__(self, fail: int = 0) -> None:
        self.sent: list[tuple[list[object], dict[str, object]]] = []
        self.fail = fail

    def apply_async(self, args: list[object], kwargs: dict[str, object]) -> object:
        if self.fail:
            self.fail -= 1
            raise ConnectionError("broker down")
        self.sent.append((args, kwargs))
        return None


async def _drain(session_factory) -> None:
    """Earlier tests share this database: publish their leftovers to nowhere, and
    leave the sweep no lost step of theirs to count."""
    async with session_factory() as s:
        await close_open_steps(s)
        await s.commit()
    sink = Recorder()
    while await publish_pending(session_factory, OutboxPublisher(agent_run=sink, api_job=sink),
                                limit=500):
        pass


async def test_a_run_committed_but_never_published_is_published_by_the_relay(
    session_factory, make_runtime, user_id
) -> None:
    await _drain(session_factory)
    run_id = await submit_run(session_factory, user_id, "q")  # ...and the API died here
    runs, jobs = Recorder(), Recorder()
    publisher = OutboxPublisher(agent_run=runs, api_job=jobs)

    assert await publish_pending(session_factory, publisher) == 1
    assert runs.sent == [([run_id, 1], {"correlation_id": runs.sent[0][1]["correlation_id"]})]
    assert await publish_pending(session_factory, publisher) == 0  # sent once

    # Published twice anyway (the at-least-once window): it still runs once.
    agent = RecordingAgent([AgentResponse(content="ok")])
    service = make_runtime(agent)
    assert await service.execute(run_id, 1) == "completed"
    assert await service.execute(run_id, 1) == "finished"
    assert len(agent.calls) == 1


async def test_a_failed_publish_is_backed_off_and_retried(session_factory, user_id) -> None:
    await _drain(session_factory)
    await submit_run(session_factory, user_id, "q")
    runs = Recorder(fail=1)
    publisher = OutboxPublisher(agent_run=runs, api_job=Recorder())
    assert await publish_pending(session_factory, publisher) == 0
    async with session_factory() as s:
        (row,) = (await s.execute(text(
            "SELECT attempts, last_error, available_at > now() AS later FROM outbox_event "
            "WHERE published_at IS NULL"))).all()
    assert row.attempts == 1 and "broker down" in row.last_error and row.later
    # Not due yet: the relay leaves it.
    assert await publish_pending(session_factory, publisher) == 0
    async with session_factory() as s:
        await s.execute(text("UPDATE outbox_event SET available_at = now() "
                             "WHERE published_at IS NULL"))
        await s.commit()
    assert await publish_pending(session_factory, publisher) == 1


async def test_the_fast_path_publishes_and_never_raises(session_factory, user_id) -> None:
    await _drain(session_factory)
    jobs = Recorder()
    dispatcher = OutboxDispatcher(session_factory, OutboxPublisher(agent_run=Recorder(),
                                                                   api_job=jobs))
    async with session_factory() as s:
        job = await JobRepository(s).create(job_id=str(uuid.uuid4()), user_id=user_id,
                                            kind="eval", params={}, correlation_id="c")
        outbox_id = await dispatcher.enqueue_job(s, job.id, "c")
        await s.commit()
    await dispatcher.flush([outbox_id])
    assert jobs.sent == [([job.id], {"correlation_id": "c"})]

    broken = OutboxDispatcher(session_factory, OutboxPublisher(agent_run=Recorder(),
                                                               api_job=Recorder(fail=5)))
    async with session_factory() as s:
        outbox_id = await broken.enqueue_job(s, job.id, "c")
        await s.commit()
    await broken.flush([outbox_id])  # logged, backed off, left for the relay
    async with session_factory() as s:
        assert await OutboxRepository(s).backlog() >= 1


async def test_the_sweep_reowes_a_run_whose_worker_died_exactly_once(
    session_factory, make_runtime, user_id
) -> None:
    await _drain(session_factory)
    run_id = await submit_run(session_factory, user_id, "q")
    await publish_pending(session_factory, OutboxPublisher(agent_run=Recorder(),
                                                           api_job=Recorder()))
    async with session_factory() as s:  # claimed by a worker that then died
        await s.execute(text("UPDATE agent_run SET status='running', lease_token='dead', "
                             "heartbeat_at = now() WHERE id = :id"), {"id": run_id})
        await s.commit()
    assert await sweep_stale(session_factory, lease_seconds=120) == 0  # still fresh
    await make_stale(session_factory, run_id)
    assert await sweep_stale(session_factory, lease_seconds=120) == 1
    assert await sweep_stale(session_factory, lease_seconds=120) == 0  # already owed

    runs = Recorder()
    await publish_pending(session_factory, OutboxPublisher(agent_run=runs, api_job=Recorder()))
    assert [a for a, _ in runs.sent] == [[run_id, 1]]
    service = make_runtime(RecordingAgent([AgentResponse(content="ok")]))
    assert await service.execute(run_id, 1) == "completed"


async def test_the_sweep_cancels_a_dead_run_whose_cancel_was_requested(
    session_factory, user_id
) -> None:
    run_id = await submit_run(session_factory, user_id, "q")
    async with session_factory() as s:
        await s.execute(text("UPDATE agent_run SET status='running', lease_token='dead', "
                             "cancel_requested_at = now(), "
                             "heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
                        {"id": run_id})
        await s.commit()
    await sweep_stale(session_factory, lease_seconds=120)
    assert (await run_row(session_factory, run_id)).status == "cancelled"


# --- API jobs under a lease --------------------------------------------------


async def test_a_job_held_by_a_live_worker_is_not_run_twice(
    session_factory, store, user_id
) -> None:
    from fdi.modules.jobs import JobHandlerRegistry

    ran: list[str] = []

    async def handler(params, services, ref):  # type: ignore[no-untyped-def]
        ran.append(ref.job_id)
        return {"ok": True}

    handlers = JobHandlerRegistry()
    handlers.register("factsheet", handler)
    job_id = str(uuid.uuid4())
    async with session_factory() as s:
        await JobRepository(s).create(job_id=job_id, user_id=user_id, kind="factsheet",
                                      params={}, correlation_id="c")
        await s.execute(text("UPDATE api_job SET status='running', lease_token='live', "
                             "heartbeat_at = now() WHERE id = :id"), {"id": job_id})
        await s.commit()
    services = job_services(session_factory, store)
    await execute_job(job_id, services, handlers=handlers)
    assert ran == []  # a duplicate delivery: left to its holder

    async with session_factory() as s:
        await s.execute(text("UPDATE api_job SET heartbeat_at = now() - interval '1 hour' "
                             "WHERE id = :id"), {"id": job_id})
        await s.commit()
    await execute_job(job_id, services, handlers=handlers)  # its worker died: run again
    assert ran == [job_id]
    async with session_factory() as s:
        assert (await JobRepository(s).get(job_id)).status == "succeeded"
