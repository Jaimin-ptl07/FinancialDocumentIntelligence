"""The alerts on report processing: when each holds, what it says, and that the sink sends
it once. Their queries are in tests/unit/documents/test_processing_health.py and, on
Postgres, tests/integration/agents/runtime/test_processing_alerts.py."""

from datetime import UTC, datetime, timedelta

import pytest
import sentry_sdk

from fdi.core.config import Settings
from fdi.modules.agents.runtime import ops
from fdi.modules.agents.runtime.ops import (
    PROCESSING_BACKLOG,
    SERVICE_UNAVAILABLE,
    STOPPED_STEPS,
    STUCK_RUN,
    Alert,
    AlertSink,
    AlertThresholds,
)
from fdi.modules.documents import Lanes
from fdi.modules.documents.repositories.stopped import StoppedLately
from fdi.modules.documents.services.processing_health import AwayService, Backlog

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


class Processing:
    """What documents answers."""

    stopped: StoppedLately | None = None
    away: list[AwayService] = []
    backlog: Backlog | None = None


@pytest.fixture
def processing(monkeypatch: pytest.MonkeyPatch) -> Processing:
    now = Processing()

    async def stopped_lately(s: object, *, hours: float) -> StoppedLately | None:
        assert hours == 24
        return now.stopped

    async def services_away(s: object, rules: object, *, longer_than: float) -> list[AwayService]:
        assert longer_than == 300
        return now.away

    async def processing_backlog(s: object, rules: object, *, lanes: Lanes,
                                 longer_than: float) -> Backlog | None:
        assert (lanes, longer_than) == (Lanes(), 3600)
        return now.backlog

    for stand_in in (stopped_lately, services_away, processing_backlog):
        monkeypatch.setattr(ops, stand_in.__name__, stand_in)
    return now


async def alerts() -> dict[str, Alert]:
    found = await ops._processing_alerts(None, AlertThresholds())  # type: ignore[arg-type]
    return {a.kind: a for a in found}


async def test_each_fires_and_clears(processing: Processing) -> None:
    assert await alerts() == {}
    processing.stopped = StoppedLately(3, 2, {"refused": 1, "timed_out": 2}, NOW)
    processing.away = [AwayService("The search service", NOW, 4)]
    processing.backlog = Backlog(5, 4, 7200.0, {"cannot_start": 2, "worker_gone": 1})

    found = await alerts()

    assert list(found) == [STOPPED_STEPS, SERVICE_UNAVAILABLE, PROCESSING_BACKLOG]
    assert found[STOPPED_STEPS].message == (
        "3 processing step(s) of 2 Report(s) stopped in the last 24 h")
    assert found[STOPPED_STEPS].details == {"refused": 1, "timed_out": 2}
    assert found[SERVICE_UNAVAILABLE].message == (
        "The search service unavailable since 2027-01-01T12:00:00+00:00; 4 step(s) wait")
    assert found[PROCESSING_BACKLOG].message == (
        "5 processing step(s) of 4 Report(s) do not move, the oldest for 120 min: "
        "2 cannot be started, 1 lost their worker")
    assert found[PROCESSING_BACKLOG].causes == {"cannot_start", "worker_gone"}
    processing.stopped, processing.away, processing.backlog = None, [], None
    assert await alerts() == {}


def stopped(at: datetime) -> Alert:
    return Alert(STOPPED_STEPS, "x", 1, 0, newest=at)


def test_an_alert_is_sent_once_until_something_new_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(sentry_sdk, "capture_message", lambda msg, level: sent.append(msg))
    clock = [0.0]
    sink = AlertSink(cooldown_seconds=600, clock=lambda: clock[0])

    def after(seconds: float, *now: Alert) -> bool:
        clock[0] += seconds
        return bool(sink.emit(now))

    first, later = stopped(NOW), stopped(NOW + timedelta(minutes=1))
    assert after(0, first)
    assert not after(601, first), "the same one is known by now"
    assert after(0, later), "another step has stopped since"
    assert not after(601, first), "the later one was retried; this one is known"
    assert after(0, stopped(NOW + timedelta(minutes=2)))
    assert not after(60, stopped(NOW + timedelta(minutes=3))), "not one alert for each step"
    assert not after(60)  # it has cleared
    assert after(600, later), "and holds again"
    assert len(sent) == 4
    repeated = Alert(STUCK_RUN, "x", 1, 0)
    assert after(0, repeated) and after(601, repeated), "the other kinds are as they were"


def test_a_cause_that_is_added_while_an_alert_lasts_is_sent(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sentry_sdk, "capture_message", lambda msg, level: None)
    clock = [0.0]
    sink = AlertSink(cooldown_seconds=600, clock=lambda: clock[0])

    def after(seconds: float, *causes: str) -> bool:
        clock[0] += seconds
        return bool(sink.emit([Alert(
            PROCESSING_BACKLOG, "x", 1, 0, causes=frozenset(causes))]))

    assert after(0, "cannot_start")
    assert not after(601, "cannot_start")
    assert after(0, "cannot_start", "standing_still"), "now the workers have died too"
    assert not after(601, "cannot_start", "standing_still")
    assert not after(0, "cannot_start")
    assert after(0, "cannot_start", "standing_still"), "it did not hold before"
    assert not after(60, "cannot_start", "standing_still", "worker_gone")
    assert after(600, "cannot_start", "standing_still", "worker_gone"), "late, and not lost"


def test_the_thresholds_are_settings() -> None:
    values = {"alert_stopped_steps_hours": 6, "alert_service_unavailable_seconds": 60,
              "alert_processing_wait_seconds": 120, "circuit_breakers_enabled": False,
              "step_limit_total": 5}
    defaults = {n: f.default for n, f in Settings.model_fields.items()}
    settings = Settings.model_construct(**defaults | values)
    found = AlertThresholds.from_settings(settings)
    assert (found.stopped_steps_hours, found.service_unavailable_seconds,
            found.processing_wait_seconds) == (6, 60, 120)
    assert not found.breakers.enabled and found.lanes == Lanes(5)
