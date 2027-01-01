"""`LeaseThread`: a lease renewed while the work blocks its own event loop.

The renewals here never touch their session, and a session connects only when it is
used, so no database is needed. The same lease against Postgres is in
tests/integration/documents/test_leased_steps.py."""

import asyncio
import threading
import time
from collections.abc import Callable

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from fdi.modules.jobs import LeaseLost, LeaseThread
from tests.unit.jobs.fake_asyncpg import SilentServer

NO_DATABASE = "postgresql+asyncpg://u:p@127.0.0.1:1/none"


class Renewals:
    """What each renewal does, by its number; the last one repeats."""

    def __init__(self, *steps: float | Exception) -> None:
        self.steps = steps or (0.0,)
        self.sent: list[float] = []
        self.threads: set[int] = set()

    async def __call__(self, s: AsyncSession) -> None:
        step = self.steps[min(len(self.sent), len(self.steps) - 1)]
        self.sent.append(time.monotonic())
        self.threads.add(threading.get_ident())
        if isinstance(step, Exception):
            raise step
        await asyncio.sleep(step)


def leased(renew: Callable, seconds: int = 1) -> LeaseThread:
    return LeaseThread(renew, database_url=NO_DATABASE, lease_seconds=seconds)


def wait_until(condition: Callable[[], bool], timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def lease_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "lease"]


@pytest.fixture(autouse=True)
def _no_thread_left_behind():
    yield
    assert lease_threads() == []


def test_it_renews_while_the_caller_blocks() -> None:
    renew = Renewals()
    with leased(renew) as lease:
        time.sleep(2)
        assert lease.safe()
        lease.check()
    assert len(renew.sent) >= 5
    assert threading.get_ident() not in renew.threads


async def test_it_renews_while_a_stage_blocks_its_event_loop() -> None:
    with leased(Renewals()) as lease:
        time.sleep(1.5)  # noqa: ASYNC251 -- what `semantic` does to its loop
        assert lease.safe()


def test_a_lost_lease_is_never_safe_again_and_stops_renewing() -> None:
    renew = Renewals(LeaseLost("taken"))
    with leased(renew) as lease:
        wait_until(lambda: lease.lost)
        assert not lease.safe()
        with pytest.raises(LeaseLost):
            lease.check()
        time.sleep(0.6)
    assert len(renew.sent) == 1


def test_failed_renewals_make_it_unsafe_but_not_lost_and_it_recovers() -> None:
    renew = Renewals(ConnectionRefusedError("down"))
    with leased(renew) as lease:
        wait_until(lambda: not lease.safe())
        assert not lease.lost
        with pytest.raises(LeaseLost):
            lease.check()
        renew.steps = (0.0,)
        wait_until(lease.safe)


def test_waiting_ends_when_a_renewal_succeeds() -> None:
    renew = Renewals(ConnectionRefusedError("down"))
    with leased(renew, seconds=2) as lease:
        lease.wait_until_safe()  # it still is
        wait_until(lambda: not lease.safe())
        renew.steps = (0.0,)
        lease.wait_until_safe()
        assert lease.safe()


def test_waiting_ends_when_the_row_was_taken() -> None:
    renew = Renewals(ConnectionRefusedError("down"))
    with leased(renew, seconds=8) as lease:
        wait_until(lambda: not lease.safe(), timeout=7)
        renew.steps = (LeaseLost("taken"),)
        began = time.monotonic()
        with pytest.raises(LeaseLost):
            lease.wait_until_safe()
        assert lease.lost and time.monotonic() - began < 1.5


def test_waiting_ends_when_the_lease_has_run_out() -> None:
    lease = leased(Renewals(ConnectionRefusedError("down")), seconds=2)
    built = time.monotonic()
    with lease:
        wait_until(lambda: not lease.safe())
        with pytest.raises(LeaseLost):
            lease.wait_until_safe()
    assert time.monotonic() - built == pytest.approx(2, abs=0.3)


def test_leaving_ends_a_wait() -> None:
    lease = leased(Renewals(ConnectionRefusedError("down")), seconds=40)
    lease._renewed_at -= 30  # unsafe, with 10 s left
    ended = []

    def wait() -> None:
        try:
            lease.wait_until_safe()
        except LeaseLost as exc:
            ended.append(exc)

    with lease:
        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.2)
        assert ended == []
    waiter.join(timeout=2)
    assert len(ended) == 1


def test_the_lease_counts_from_before_it_was_entered() -> None:
    """It is built before the claim is sent, so a slow claim does not extend it."""
    lease = leased(Renewals(ConnectionRefusedError("down")))
    time.sleep(0.8)
    with lease:
        assert not lease.safe()


def test_a_renewal_counts_from_when_it_was_sent_not_answered() -> None:
    """Sent at 0.5 s and answered at 0.9 s, the lease is safe until 0.5 s + 4/3 s."""
    renew = Renewals(0.4, ConnectionRefusedError("down"))
    with leased(renew, seconds=2) as lease:
        wait_until(lambda: len(renew.sent) >= 2)  # the slow one was answered
        wait_until(lambda: not lease.safe())
        unsafe_after = time.monotonic() - renew.sent[0]
    assert unsafe_after == pytest.approx(4 / 3, abs=0.15)


def test_a_renewal_that_hangs_is_given_up_and_sent_again() -> None:
    renew = Renewals(60, 0.0)
    with leased(renew) as lease:
        wait_until(lambda: len(renew.sent) >= 3)
        assert lease.safe()


def test_run_returns_what_the_work_returns_on_the_lease_thread() -> None:
    async def work(s: AsyncSession) -> tuple[bool, int]:
        return isinstance(s, AsyncSession), threading.get_ident()

    renew = Renewals()
    with leased(renew) as lease:
        wait_until(lambda: bool(renew.sent))
        is_session, thread = lease.run(work)
    assert is_session and {thread} == renew.threads


def test_run_raises_what_the_work_raises() -> None:
    async def work(s: AsyncSession) -> None:
        raise KeyError("boom")

    with leased(Renewals()) as lease, pytest.raises(KeyError, match="boom"):
        lease.run(work)


def test_run_works_during_a_renewal_and_after_the_lease_is_lost() -> None:
    async def work(s: AsyncSession) -> str:
        return "ran"

    renew = Renewals(0.2, LeaseLost("taken"))
    with leased(renew, seconds=2) as lease:
        wait_until(lambda: len(renew.sent) == 1)
        assert lease.run(work) == "ran"
        wait_until(lambda: lease.lost)
        assert lease.run(work) == "ran", "the row decides, not the lease's clock"


def test_work_that_hangs_is_given_up() -> None:
    async def work(s: AsyncSession) -> None:
        await asyncio.sleep(60)

    with leased(Renewals()) as lease, pytest.raises(TimeoutError):
        lease.run(work)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> SilentServer:
    server = SilentServer()
    monkeypatch.setattr(asyncpg, "connect", server.connect)
    return server


async def query(s: AsyncSession) -> None:
    await s.execute(text("SELECT 1"))


async def fail() -> None:
    raise KeyError("boom")


async def hang() -> None:
    await asyncio.sleep(60)


async def nothing() -> None: ...


@pytest.mark.parametrize(("silent_on", "then"), [
    ("commit", nothing),
    ("rollback", fail),
    ("rollback", hang),  # the time is already up when it is undone
])
def test_a_connection_that_goes_silent_is_replaced(
    server: SilentServer, silent_on: str, then: Callable
) -> None:
    """Kept, it would be the only one, and every later renewal would wait for it."""
    async def work(s: AsyncSession) -> None:
        await query(s)
        server.silence(silent_on)
        await then()

    renew = Renewals()
    with leased(renew, seconds=4) as lease:
        began = time.monotonic()
        with pytest.raises((TimeoutError, KeyError)):
            lease.run(work)
        [silent] = server.connections
        assert silent_on in silent.calls or then is hang
        assert time.monotonic() - began < 1 + 2.5, "a quarter of the lease, and the goodbye"
        lease.run(query)
        assert silent.closed and len(server.connections) == 2
        wait_until(lambda: lease.safe() and renew.sent[-1] > began)
        assert not lease.lost


def test_a_renewal_whose_commit_goes_silent_is_sent_again(server: SilentServer) -> None:
    with leased(query, seconds=8) as lease:
        lease.run(query)
        server.silence("commit")
        wait_until(lambda: len(server.connections) == 2, timeout=10)
        wait_until(lambda: "commit" in server.connections[1].calls)
        assert server.connections[0].closed
        assert lease.safe()


def test_a_connection_is_kept_between_transactions(server: SilentServer) -> None:
    with leased(query) as lease:
        for _ in range(3):
            lease.run(query)
        time.sleep(0.6)
    [connection] = server.connections
    assert connection.calls.count("commit") >= 5 and connection.closed


def test_leaving_does_not_wait_for_a_silent_connection(server: SilentServer) -> None:
    with leased(query, seconds=4) as lease:
        lease.run(query)
        server.silence("ping", "query", "commit", "rollback")
        time.sleep(1.2)  # a renewal is waiting on it
        began = time.monotonic()
    assert time.monotonic() - began < 6


def test_leaving_ends_work_still_running_in_another_thread() -> None:
    started, ended = threading.Event(), []

    async def work(s: AsyncSession) -> None:
        started.set()
        await asyncio.sleep(60)

    def call() -> None:
        try:
            lease.run(work)
        except BaseException as exc:  # noqa: BLE001
            ended.append(exc)

    with leased(Renewals(), seconds=40) as lease:
        caller = threading.Thread(target=call)
        caller.start()
        assert started.wait(5)
    caller.join(timeout=5)
    assert not caller.is_alive() and len(ended) == 1
    with pytest.raises(RuntimeError, match="not running"):
        lease.run(work)


@pytest.mark.parametrize("error", [ValueError, KeyboardInterrupt])
def test_the_thread_ends_when_the_work_raises(error: type[BaseException]) -> None:
    with pytest.raises(error), leased(Renewals(60), seconds=1):
        time.sleep(0.4)  # leave during a renewal
        raise error
    assert lease_threads() == []


async def test_the_thread_ends_when_the_work_is_cancelled() -> None:
    async def work() -> None:
        with leased(Renewals()):
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert lease_threads() == []


def test_the_engine_is_disposed_on_the_loop_that_made_it(monkeypatch) -> None:
    disposed: list[int] = []
    dispose = AsyncEngine.dispose

    async def watched(self: AsyncEngine, close: bool = True) -> None:
        disposed.append(threading.get_ident())
        await dispose(self, close)

    monkeypatch.setattr(AsyncEngine, "dispose", watched)
    renew = Renewals()
    with leased(renew):
        wait_until(lambda: bool(renew.sent))
    assert set(disposed) == renew.threads and len(disposed) == 1


def test_a_bad_database_url_is_raised_on_entering() -> None:
    lease = LeaseThread(Renewals(), database_url="nonsense", lease_seconds=1)
    with pytest.raises(Exception, match="nonsense|URL"):
        lease.__enter__()
