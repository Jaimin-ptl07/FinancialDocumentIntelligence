"""The processing harness for failure scenarios: one fake Azure and one cluster,
shared by the scenarios of a file.

The harness is imported when a scenario first asks for it, so the other tests of
this directory do not load it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

import pytest_asyncio

if TYPE_CHECKING:
    from tests.harness.plugin import Scenario
    from tests.harness.processing.cluster import Cluster
    from tests.harness.processing.fake_azure import FakeAzure
    from tests.harness.processing.shared import SharedCluster


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def _shared() -> AsyncIterator[tuple[FakeAzure, SharedCluster]]:
    from tests.harness.processing.fake_azure import FakeAzure
    from tests.harness.processing.shared import SharedCluster

    async with FakeAzure() as fake:
        shared = SharedCluster(fake)
        try:
            yield fake, shared
        finally:
            await shared.close()


@pytest_asyncio.fixture
async def clusters(_shared: tuple[FakeAzure, SharedCluster],
                   scenario: Scenario) -> AsyncIterator[SharedCluster]:
    """For a scenario that needs a particular kind of cluster."""
    fake, shared = _shared
    yield shared
    if fake.checks.asked:
        scenario.measure(service_checks=len(fake.checks.asked))
    passed = scenario.outcome == "passed"
    try:
        # A failed scenario may have ended before its replies were taken.
        if passed:
            fake.check_script_used()
    finally:
        try:
            await shared.tidy(passed=passed)
        finally:
            fake.check_mistakes()


@pytest_asyncio.fixture
async def azure(_shared: tuple[FakeAzure, SharedCluster], clusters: SharedCluster) -> FakeAzure:
    return _shared[0]


@pytest_asyncio.fixture
async def c(clusters: SharedCluster) -> Cluster:
    """One worker, API and relay, with default settings but for the upload limit."""
    return await clusters.get()
