"""The circuit breakers on a real Postgres (E2 spec §5.3): the rows every worker shares, the
database's clock, and what the dispatcher, a claim and the relay make of them. The rules
themselves are also covered without a database, in tests/unit/documents/test_breakers.py,
test_run_step.py and test_dispatching.py."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
import urllib3.exceptions
from sqlalchemy import delete, func, select, update

from fdi.modules.documents import (
    BreakerRules,
    DagResolver,
    DispatchLimits,
    DocumentRepository,
    FailureKind,
    RetryRules,
    StepFailure,
    close_open_steps,
    dispatch_due,
    stop_waiting_steps,
    sweep_lost_steps,
)
from fdi.modules.documents.domain.lanes import Lanes
from fdi.modules.documents.models import ServiceHealth, StageRun
from fdi.modules.documents.pipeline.failures import Service
from fdi.modules.documents.pipeline.registry import StageRegistry
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.health import HealthRepository
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.dispatching import postpone_step
from tests.integration.documents.test_dispatching import Broker, ago
from tests.integration.documents.test_leased_steps import Report, Stage

pytestmark = pytest.mark.integration

LLM, STORE, VECTORS = Service.AZURE_OPENAI, Service.OBJECT_STORE, Service.VECTOR_STORE
RULES = BreakerRules()
OFF = BreakerRules(enabled=False)
HOUR = 3600


class Reading(Report):
    """A Report with steps that do not need each other. Each needs the object store, and
    `semantic` and `index` a service more."""

    def __init__(self, session_factory, store, database_url: str) -> None:
        super().__init__(session_factory, store, database_url)
        self.stages = {name: Stage(name) for name in ("semantic", "index", "chunks")}
        self.registry = StageRegistry()
        for stage in self.stages.values():
            self.registry.register(stage)
        self.resolver = DagResolver(self.registry.all())

    async def fails(self, stage: str, service: Service, *, retry_after: float | None = None
                    ) -> None:
        """Deliver the step while `service` is away."""
        self.stages[stage].asks = away(service, retry_after=retry_after)
        await self.retry_now(stage)
        await self.deliver(stage)

    async def succeeds(self, stage: str) -> None:
        async def work() -> None: ...

        self.stages[stage].asks = work
        await self.retry_now(stage)
        await self.deliver(stage)
        assert (await self.steps(stage))[-1].status == "done"

    async def attempts(self, stage: str) -> list[tuple[int, str]]:
        return [(s.attempt, s.status) for s in await self.steps(stage)]


def away(service: Service, *, retry_after: float | None = None
         ) -> Callable[[], Awaitable[None]]:
    async def fail() -> None:
        raise StepFailure(FailureKind.UNAVAILABLE, f"{service} is away", service=service,
                          retry_after=retry_after)
    return fail


@pytest.fixture(autouse=True)
async def _every_service_is_there(session_factory) -> AsyncIterator[None]:
    """Every test of the database shares these rows, and the limit of steps."""
    async def clean() -> None:
        async with session_factory() as s:
            await close_open_steps(s)
            await s.execute(delete(ServiceHealth))
            await s.commit()

    await clean()
    yield
    await clean()


@pytest.fixture
def broker() -> Broker:
    return Broker()


@pytest.fixture
def new_report(session_factory, store, postgres_url):
    async def create(stage: str) -> Reading:
        report = Reading(session_factory, store, postgres_url)
        await report.create()
        await report.request(stage)
        return report

    return create


@pytest.fixture
def health(session_factory):
    async def read(service: Service) -> ServiceHealth:
        async with session_factory() as s:
            return await s.get(ServiceHealth, service) or ServiceHealth(
                service=service, state="closed", failures=0)

    return read


@pytest.fixture
def opened(session_factory):
    """The service is away: for as long as `retry_at` says, and since `unavailable_since`."""
    async def change(service: Service, **values: object) -> None:
        async with session_factory() as s:
            await HealthRepository(s, RULES).failed(service, retry_after=HOUR, error="down")
            if values:
                await s.execute(update(ServiceHealth).where(ServiceHealth.service == service)
                                .values(**values))
            await s.commit()

    return change


async def send(report: Report, broker: Broker, *, total: int = 2,
               breakers: BreakerRules = RULES) -> int:
    return await dispatch_due(
        report.sf, broker, DispatchLimits(lanes=Lanes(total), breakers=breakers),
        resolver=report.resolver)


async def step_id(report: Report, stage: str) -> str:
    return (await report.steps(stage))[-1].id


# --- opening ------------------------------------------------------------------------


async def test_it_opens_at_the_third_failure_in_a_row_over_all_reports(
    new_report, health
) -> None:
    reports = [await new_report("semantic") for _ in range(3)]
    for failures, report in enumerate(reports, start=1):
        assert (await health(LLM)).state == "closed"
        await report.fails("semantic", LLM)
        assert (await health(LLM)).failures == failures
    row = await health(LLM)
    now = await reports[0].database_time()
    assert row.state == "open" and row.last_error == "azure_openai is away"
    assert 20 < (row.retry_at - now).total_seconds() <= 30
    assert 0 <= (now - row.unavailable_since).total_seconds() < 20
    assert await reports[0].attempts("semantic") == [(1, "failed"), (2, "queued")]
    assert await reports[2].attempts("semantic") == [(1, "failed"), (1, "queued")]
    first, second = await reports[2].steps("semantic")
    assert second.owed_since == first.available_at
    assert second.available_at <= now, "only the breaker holds it back"
    assert (await health(STORE)).state == "closed"


async def test_a_success_between_failures_keeps_it_closed(new_report, health) -> None:
    reports = [await new_report("semantic") for _ in range(5)]
    for n in (0, 1):
        await reports[n].fails("semantic", LLM)
    await reports[2].succeeds("semantic")
    assert (await health(LLM)).failures == 0
    for n in (3, 4):
        await reports[n].fails("semantic", LLM)
    row = await health(LLM)
    assert (row.state, row.failures) == ("closed", 2)


async def test_it_opens_at_once_when_asked_to_wait_for_over_a_minute(
    new_report, health
) -> None:
    report = await new_report("semantic")
    await report.fails("semantic", LLM, retry_after=60)
    assert (await health(LLM)).state == "closed"
    await report.fails("semantic", LLM, retry_after=200)
    row = await health(LLM)
    wait = (row.retry_at - await report.database_time()).total_seconds()
    assert row.state == "open" and 190 < wait <= 200
    assert await report.attempts("semantic") == [(1, "failed"), (2, "failed"), (2, "queued")]


async def test_one_report_alone_opens_it_before_its_attempts_run_out(
    new_report, health
) -> None:
    report = await new_report("index")
    for _ in range(3):
        await report.fails("index", VECTORS)
    assert (await health(VECTORS)).state == "open"
    assert await report.attempts("index") == [
        (1, "failed"), (2, "failed"), (3, "failed"), (3, "queued")]


async def test_failures_at_the_same_time_are_all_counted(new_report, health) -> None:
    """Each waits for the row, and finds what the one before it wrote."""
    reports = [await new_report("semantic") for _ in range(4)]
    await asyncio.gather(*(r.fails("semantic", LLM) for r in reports))
    row = await health(LLM)
    assert (row.state, row.failures) == ("open", 3), "the fourth found it open"
    last = [(await r.attempts("semantic"))[-1][0] for r in reports]
    assert sorted(last) == [1, 1, 2, 2]


async def test_steps_that_end_together_do_not_block_each_other(
    new_report, session_factory, health
) -> None:
    async with session_factory() as s:
        for service in (LLM, STORE, VECTORS):
            await HealthRepository(s, RULES).failed(service, retry_after=None, error="x")
        await s.commit()
    work = [(await new_report(stage), stage) for stage in ("semantic", "index", "chunks") * 2]
    await asyncio.gather(*(r.succeeds(stage) for r, stage in work))
    assert [(await health(s)).failures for s in (LLM, STORE, VECTORS)] == [0, 0, 0]


# --- while it is open -----------------------------------------------------------------


async def test_its_steps_wait_without_an_attempt_and_the_others_go(
    new_report, opened, broker: Broker
) -> None:
    waiting, other = await new_report("semantic"), await new_report("chunks")
    await opened(LLM)
    assert await send(waiting, broker) == 1
    assert broker.messages == [await step_id(other, "chunks")]

    assert await waiting.deliver("semantic") == (), "a message from before the outage"
    [step] = await waiting.steps("semantic")
    assert (step.status, step.attempt, step.dispatched_at) == ("queued", 1, None)
    assert waiting.stages["semantic"].calls == 0
    assert await waiting.outcome() is None


async def test_messages_from_before_the_outage_take_no_place(
    new_report, opened, broker: Broker
) -> None:
    sent = [await new_report("semantic") for _ in range(2)]
    assert await send(sent[0], broker) == 2
    await opened(LLM)
    other = await new_report("chunks")
    assert await send(other, broker) == 1
    assert broker.messages[-1] == await step_id(other, "chunks")


async def test_without_the_object_store_nothing_goes(
    new_report, opened, broker: Broker
) -> None:
    await opened(STORE)
    for stage in ("semantic", "index", "chunks"):
        report = await new_report(stage)
        assert await report.deliver(stage) == ()
        assert report.stages[stage].calls == 0
    assert await send(report, broker) == 0


async def test_a_step_at_work_when_it_opened_fails_without_an_attempt(
    new_report, opened, health
) -> None:
    report = await new_report("semantic")

    async def fail_during_the_outage() -> None:
        await opened(LLM)
        await away(LLM, retry_after=2 * HOUR)()

    report.stages["semantic"].asks = fail_during_the_outage
    await report.deliver("semantic")
    assert await report.attempts("semantic") == [(1, "failed"), (1, "queued")]
    row = await health(LLM)
    wait = (row.retry_at - await report.database_time()).total_seconds()
    assert wait > 1.9 * HOUR, "what the service asks for meanwhile is kept too"


async def test_a_success_of_a_step_from_before_the_outage_does_not_close_it(
    new_report, opened, health
) -> None:
    report = await new_report("semantic")
    report.stages["semantic"].during = lambda: opened(LLM)
    await report.deliver("semantic")
    assert (await health(LLM)).state == "open"


# --- testing ----------------------------------------------------------------------------


async def test_one_step_tries_it_and_lets_the_others_go(
    new_report, opened, health, broker: Broker
) -> None:
    first, second = await new_report("semantic"), await new_report("semantic")
    await opened(LLM)
    assert await send(first, broker) == 0
    await opened(LLM, retry_at=ago(0))
    assert await send(first, broker) == 1
    row = await health(LLM)
    assert (row.state, row.test_step_id) == ("testing", await step_id(first, "semantic"))
    assert await send(first, broker) == 0, "one at a time"
    assert await second.deliver("semantic") == ()

    await first.deliver("semantic")
    assert await first.attempts("semantic") == [(1, "done")]
    row = await health(LLM)
    assert (row.state, row.failures, row.unavailable_since, row.test_step_id) == (
        "closed", 0, None, None)
    assert await send(first, broker) == 1
    assert broker.messages[-1] == await step_id(second, "semantic")


async def test_a_failed_test_doubles_the_wait_and_uses_no_attempt(
    new_report, opened, health, broker: Broker
) -> None:
    report = await new_report("semantic")
    await opened(LLM)
    since = (await health(LLM)).unavailable_since
    report.stages["semantic"].asks = away(LLM)
    for cooldown in (60, 120, 240, 480, 600, 600):
        await opened(LLM, retry_at=ago(0))
        assert await send(report, broker) == 1
        await report.deliver("semantic")
        row = await health(LLM)
        wait = (row.retry_at - await report.database_time()).total_seconds()
        assert row.state == "open" and cooldown - 15 < wait <= cooldown
    assert {attempt for attempt, _ in await report.attempts("semantic")} == {1}
    assert row.unavailable_since == since
    steps = await report.steps("semantic")
    assert {s.owed_since for s in steps[1:]} == {steps[0].available_at}


async def test_the_next_test_is_another_reports(
    new_report, opened, health, broker: Broker
) -> None:
    """If the fault is one Report's own, that Report does not keep the service closed to
    the others."""
    bad, good = await new_report("semantic"), await new_report("semantic")
    bad.stages["semantic"].asks = away(LLM)
    await opened(LLM, retry_at=ago(0))
    assert await send(bad, broker) == 1
    await bad.deliver("semantic")
    await opened(LLM, retry_at=ago(0))
    assert await send(bad, broker) == 1
    assert broker.messages[-1] == await step_id(good, "semantic")
    await good.deliver("semantic")
    assert (await health(LLM)).state == "closed"


@pytest.mark.parametrize("end", ["worker lost", "message lost", "given back", "deleted"])
async def test_a_test_that_is_lost_makes_room_for_another(
    new_report, opened, health, broker: Broker, end: str
) -> None:
    lost, other = await new_report("semantic"), await new_report("semantic")
    await opened(LLM, retry_at=ago(0))
    assert await send(lost, broker) == 1
    test = await step_id(lost, "semantic")
    assert broker.messages == [test]
    async with lost.sf() as s:
        if end == "worker lost":
            assert await StepRepository(s).claim(test, str(uuid.uuid4())) is not None
            await s.execute(update(StageRun).where(StageRun.id == test)
                            .values(heartbeat_at=ago(121)))
            assert await sweep_lost_steps(s, 120, resolver=lost.resolver) == 1
        elif end == "message lost":
            await s.execute(update(StageRun).where(StageRun.id == test)
                            .values(dispatched_at=ago(301)))
        elif end == "given back":
            await StepRepository(s).unsend(test)
        else:
            await DocumentRepository(s).delete(lost.id)
        await s.commit()

    assert await send(other, broker) == 1
    row = await health(LLM)
    assert (row.state, row.test_step_id) == ("testing", broker.messages[-1])
    if end in ("worker lost", "deleted"):
        assert row.test_step_id == await step_id(other, "semantic")
    tester = other if row.test_step_id == await step_id(other, "semantic") else lost
    await tester.deliver("semantic")
    assert (await health(LLM)).state == "closed"


async def test_only_one_of_two_dispatchers_may_start_a_test(
    session_factory, opened, health
) -> None:
    await opened(LLM, retry_at=ago(0))
    first, second = session_factory(), session_factory()
    async with first, second:
        assert await HealthRepository(first, RULES).take_test(LLM, "one")
        waiting = asyncio.create_task(HealthRepository(second, RULES).take_test(LLM, "two"))
        await asyncio.sleep(0.5)
        assert not waiting.done(), "it waits for the row"
        await first.rollback()
        assert await waiting
        await second.commit()
    assert (await health(LLM)).test_step_id == "two"


async def test_a_long_test_closes_it_once_the_service_has_answered(
    new_report, opened, health, broker: Broker
) -> None:
    """`semantic` can take hours. Its lease is renewed after a quarter of these 30 s."""
    report = await new_report("semantic")
    await opened(LLM, retry_at=ago(0))
    assert await send(report, broker) == 1
    seen: list[str] = []

    async def at_work() -> None:
        for _ in range(50):
            seen.append((await health(LLM)).state)
            if seen[-1] == "closed":
                return
            await asyncio.sleep(0.5)

    report.stages["semantic"].during = at_work
    await report.deliver("semantic", lease_seconds=30)
    assert seen[0] == "testing" and seen[-1] == "closed"


async def test_answers_in_the_middle_of_failing_steps_open_it_and_use_attempts(
    new_report, opened, health, broker: Broker
) -> None:
    """Azure labels some sections, and then has enough. That is paid for each time."""
    report = await new_report("semantic")
    report.stages["semantic"].during = away(LLM, retry_after=90)
    for _ in range(5):
        if (await health(LLM)).state == "open":
            await opened(LLM, retry_at=ago(0))
            await report.retry_now("semantic")
            assert await send(report, broker) == 1
        await report.deliver("semantic")
        assert (await health(LLM)).state == "open"
    assert await report.attempts("semantic") == [(n, "failed") for n in range(1, 6)]


async def test_a_renewal_does_not_count_failures_from_zero(
    new_report, session_factory, health
) -> None:
    report = await new_report("semantic")
    await report.fails("semantic", LLM)
    async with session_factory() as s:
        await HealthRepository(s, RULES).passed(LLM, await step_id(report, "semantic"))
        await s.commit()
    assert (await health(LLM)).failures == 1


async def test_a_test_that_asked_nothing_is_repeated_after_the_same_wait(
    new_report, opened, health, broker: Broker
) -> None:
    report = await new_report("semantic")
    await report.deliver("semantic")
    await report.request("semantic")
    await opened(LLM, retry_at=ago(0))
    assert await send(report, broker) == 1
    await report.deliver("semantic")
    assert report.stages["semantic"].calls == 1, "its result was stored"
    row = await health(LLM)
    wait = (row.retry_at - await report.database_time()).total_seconds()
    assert (row.state, row.cooldown_seconds) == ("open", 30) and 15 < wait <= 30


# --- a step that cannot even start ---------------------------------------------------------


async def test_a_step_that_cannot_start_waits_for_the_store_and_not_for_a_time(
    new_report, health, broker: Broker
) -> None:
    down = urllib3.exceptions.MaxRetryError(None, "/", None)  # type: ignore[arg-type]
    report = await new_report("chunks")

    async def could_not_start() -> None:
        async with report.sf() as s:
            assert await postpone_step(
                s, await step_id(report, "chunks"), "no MinIO", cause=down)
            await s.commit()

    for _ in range(2):
        await could_not_start()
        [step] = await report.steps("chunks")
        assert step.available_at > await report.database_time()
        await report.retry_now("chunks")
    await could_not_start()
    assert (await health(STORE)).state == "open"
    [step] = await report.steps("chunks")
    assert (step.status, step.attempt, step.error, step.dispatched_at) == (
        "queued", 1, "no MinIO", None)
    assert step.available_at <= await report.database_time()

    assert await send(report, broker) == 0
    async with report.sf() as s:
        await s.execute(update(ServiceHealth).values(retry_at=ago(0)))
        await s.commit()
    assert await send(report, broker) == 1
    await could_not_start()  # as the test
    row = await health(STORE)
    assert (row.state, row.cooldown_seconds) == ("open", 60)


@pytest.mark.parametrize(("owed", "next_attempt"), [(23, 1), (25, 2)])
async def test_an_outage_others_end_again_and_again_uses_attempts_after_a_day(
    new_report, owed: float, next_attempt: int
) -> None:
    """The service asks this step for a long wait each time, and serves the others."""
    report = await new_report("semantic")
    since = ago(owed * HOUR)
    await report.set_step("semantic", owed_since=since)
    await report.fails("semantic", LLM, retry_after=90)
    assert await report.attempts("semantic") == [(1, "failed"), (next_attempt, "queued")]
    first, second = await report.steps("semantic")
    assert second.owed_since == first.owed_since


# --- too long ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("stage", "service", "queued", "owed", "since", "stops"), [
    ("semantic", LLM, 25, None, 24.1, True),
    ("semantic", LLM, 25, None, 23.9, False),  # it waited in the queue before that
    ("semantic", LLM, 1, None, 30, False),  # it came during the outage
    ("semantic", LLM, 1, 25, 24.1, True),  # through many tests
    ("chunks", STORE, 25, None, 24.1, True),
    ("chunks", LLM, 25, None, 24.1, False),  # which it does not need
])
async def test_a_step_stops_after_a_day_without_the_service(
    new_report, opened, stage: str, service: Service, queued: float, owed: float | None,
    since: float, stops: bool,
) -> None:
    report = await new_report(stage)
    await report.set_step(stage, created_at=ago(queued * HOUR), available_at=ago(queued * HOUR),
                          owed_since=None if owed is None else ago(owed * HOUR))
    await opened(service, unavailable_since=ago(since * HOUR))
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == stops
    [step] = await report.steps(stage)
    if stops:
        assert (step.status, step.error_kind, step.attempt) == ("failed", "unavailable", 1)
        assert step.error.startswith(f"{service} has been unavailable since 20")
        assert step.error.endswith("last error: down")
        assert await report.outcome() == "stopped"
        assert (await report.run()).gaps == {stage: {"stopped": "unavailable"}}
    else:
        assert step.status == "queued" and await report.outcome() is None


async def test_a_step_asked_for_after_a_day_of_outage_waits_a_day_of_its_own(
    new_report, opened
) -> None:
    report = await new_report("semantic")
    await report.set_step("semantic", created_at=ago(25 * HOUR), available_at=ago(25 * HOUR))
    await opened(LLM, unavailable_since=ago(25 * HOUR))
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == 1
    await report.request("semantic")
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == 0
    assert await report.attempts("semantic") == [(1, "failed"), (1, "queued")]


async def test_nothing_stops_before_somebody_has_tried_the_service_again(
    new_report, opened, broker: Broker
) -> None:
    """The relay was off over the weekend: the service may be back for long."""
    report = await new_report("semantic")
    await report.set_step(
        "semantic", created_at=ago(60 * HOUR), available_at=ago(60 * HOUR))
    await opened(LLM, unavailable_since=ago(60 * HOUR), retry_at=ago(59 * HOUR))
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == 0
    assert await send(report, broker) == 1
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == 0
    report.stages["semantic"].asks = away(LLM)
    await report.deliver("semantic")
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == 1


async def test_asking_for_a_step_again_during_the_outage_lets_it_wait_a_day_more(
    new_report, opened
) -> None:
    report = await new_report("semantic")
    await report.set_step(
        "semantic", created_at=ago(25 * HOUR), available_at=ago(25 * HOUR))
    await opened(LLM, unavailable_since=ago(25 * HOUR))
    await report.request("semantic")
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == 0
    assert await report.attempts("semantic") == [(1, "queued")]


async def test_nothing_stops_once_the_service_is_back(new_report, opened, session_factory
                                                      ) -> None:
    report = await new_report("semantic")
    await report.set_step("semantic", created_at=ago(25 * HOUR), available_at=ago(25 * HOUR))
    await opened(LLM, unavailable_since=ago(25 * HOUR), state="testing", test_step_id="t")
    async with session_factory() as s:
        await HealthRepository(s, RULES).succeeded(LLM, step_id="t")
        await s.commit()
    assert await stop_waiting_steps(report.sf, report.resolver, RULES) == 0


# --- turned off --------------------------------------------------------------------------------


async def test_with_the_breakers_off_nothing_is_held_back_or_counted(
    new_report, opened, health, broker: Broker
) -> None:
    report = await new_report("semantic")
    await report.set_step("semantic", created_at=ago(25 * HOUR), available_at=ago(25 * HOUR))
    await opened(LLM, unavailable_since=ago(25 * HOUR))
    before = await health(LLM)
    assert await stop_waiting_steps(report.sf, report.resolver, OFF) == 0
    assert await send(report, broker, breakers=OFF) == 1

    report.stages["semantic"].asks = away(LLM, retry_after=300)
    await run_step(
        await step_id(report, "semantic"), session_factory=report.sf, store=report.store,
        registry=report.registry, resolver=report.resolver, services={},
        database_url=report.database_url, lease_seconds=120, rules=RetryRules(breakers=OFF))
    assert await report.attempts("semantic") == [(1, "failed"), (2, "queued")]
    after = await health(LLM)
    assert (after.state, after.retry_at, after.last_error) == (
        before.state, before.retry_at, before.last_error)


async def test_the_clock_is_the_databases(session_factory, opened) -> None:
    await opened(LLM)
    async with session_factory() as s:
        ahead = await s.scalar(select(ServiceHealth.retry_at - func.clock_timestamp()))
    assert HOUR - 20 < ahead.total_seconds() <= HOUR
