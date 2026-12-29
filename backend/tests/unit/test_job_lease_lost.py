"""A delivery that lost its job to another worker records nothing (#184)."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from fdi.modules.jobs import JobHandlerRegistry, JobRef, LeaseLost, execute_job, service


async def test_a_handler_that_stops_on_a_lost_lease_leaves_the_job_alone(monkeypatch):
    written: list[str] = []

    class _Jobs:
        def __init__(self, _s: object) -> None: ...

        async def get(self, _id: str) -> object:
            return SimpleNamespace(status="queued", kind="extraction", params={},
                                   correlation_id="c")

        async def mark_failed(self, _id: str, error: str) -> None:
            written.append(error)

        async def mark_succeeded(self, _id: str, _result: object) -> None:
            written.append("succeeded")

    class _Leases:
        def __init__(self, _s: object) -> None: ...

        async def claim(self, *_a: object, **_kw: object) -> bool:
            return True

    @asynccontextmanager
    async def session():  # type: ignore[no-untyped-def]
        async def nothing() -> None: ...
        yield SimpleNamespace(commit=nothing, rollback=nothing)

    async def handler(_params: object, _services: object, ref: JobRef) -> object:
        assert ref.lease is not None
        ref.check_lease()
        ref.lease.lost = True
        ref.check_lease()
        raise AssertionError("not reached")

    monkeypatch.setattr(service, "JobRepository", _Jobs)
    monkeypatch.setattr(service, "JobLeaseRepository", _Leases)
    registry = JobHandlerRegistry()
    registry.register("extraction", handler)
    await execute_job("j", SimpleNamespace(session_factory=session, lease_seconds=120),
                      handlers=registry)
    assert written == []


def test_a_job_run_without_a_keeper_is_always_ours():
    JobRef("j", "c").check_lease()
    keeper = SimpleNamespace(check=lambda: (_ for _ in ()).throw(LeaseLost("j")))
    with pytest.raises(LeaseLost):
        JobRef("j", "c", lease=keeper).check_lease()  # type: ignore[arg-type]
