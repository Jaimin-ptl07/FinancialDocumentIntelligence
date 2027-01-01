"""The clean-up between two scenarios that share a cluster."""

import pytest

from tests.harness.processing import shared
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.shared import SharedCluster
from tests.harness.processing.situations import fails_today, new_report
from tests.harness.processing.waiting import ReplicaCrashed


class _Cluster:
    damage: Exception | None = None
    removed = 0

    def __init__(self, azure: FakeAzure, **_: object) -> None:
        pass

    async def __aenter__(self) -> "_Cluster":
        return self

    async def __aexit__(self, *_: object) -> None:
        type(self).removed += 1

    async def tidy(self) -> None:
        if self.damage is not None:
            raise self.damage


@pytest.fixture
def clusters(monkeypatch: pytest.MonkeyPatch) -> SharedCluster:
    monkeypatch.setattr(shared, "Cluster", _Cluster)
    monkeypatch.setattr(_Cluster, "removed", 0)
    return SharedCluster(FakeAzure())


async def test_a_clean_cluster_is_used_again(clusters: SharedCluster) -> None:
    first = await clusters.get()
    await clusters.tidy(passed=True)
    assert await clusters.get() is first


@pytest.mark.parametrize("damage", [ReplicaCrashed("worker 0"), TimeoutError("not empty")])
async def test_a_damaged_cluster_is_replaced(
    clusters: SharedCluster, monkeypatch: pytest.MonkeyPatch, damage: Exception
) -> None:
    first = await clusters.get()
    monkeypatch.setattr(_Cluster, "damage", damage)
    await clusters.tidy(passed=False)
    assert _Cluster.removed == 1
    assert await clusters.get() is not first


async def test_a_crash_fails_a_scenario_that_had_passed(
    clusters: SharedCluster, monkeypatch: pytest.MonkeyPatch
) -> None:
    await clusters.get()
    monkeypatch.setattr(_Cluster, "damage", ReplicaCrashed("worker 0"))
    with pytest.raises(ReplicaCrashed):
        await clusters.tidy(passed=True)
    assert _Cluster.removed == 1


def test_no_two_reports_share_a_year_one_of_them_compares_with() -> None:
    first, second = (int(year[2:6]) for _, year in (new_report(), new_report()))
    assert second - first >= 2


def test_a_mark_names_every_task_it_waits_for() -> None:
    assert fails_today(5).kwargs["reason"] == "E2 Task 5"
    assert fails_today(8, 10).kwargs["reason"] == "E2 Tasks 8 and 10"
    assert fails_today(5).kwargs["raises"] == (AssertionError, TimeoutError)
