"""One cluster at a time, used by one scenario after another."""

import logging
import os
from collections.abc import Mapping

from tests.harness.processing.cluster import Cluster
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.outcomes import setting_up
from tests.harness.processing.waiting import ReplicaCrashed

# More than the 20 a day an Invitee has by default: many scenarios share a cluster.
_UPLOADS_PER_DAY = {"FDI_RATE_LIMIT_UPLOADS_PER_DAY": "1000"}

# Settings for every cluster of this run, "NAME=value NAME=value", to measure the same
# scenarios with something turned off.
_FOR_ALL = "HARNESS_SETTINGS"
# How many pipeline workers a cluster has whose scenario does not ask for a number.
_WORKERS = "HARNESS_WORKERS"

logger = logging.getLogger(__name__)


class SharedCluster:
    """Starting a cluster takes over a minute, so scenarios share one. It is replaced
    when a scenario asks for another kind, or has left it damaged."""

    def __init__(self, azure: FakeAzure) -> None:
        self._azure = azure
        self._cluster: Cluster | None = None
        self._kind: tuple[int, int, dict[str, str]] | None = None

    async def get(self, *, workers: int | None = None, pairs: int = 1,
                  env: Mapping[str, str] | None = None) -> Cluster:
        """One with this many workers, and `pairs` of API and relay."""
        for_all = dict(s.split("=", 1) for s in os.environ.get(_FOR_ALL, "").split())
        workers = workers or int(os.environ.get(_WORKERS) or 1)
        kind = (workers, pairs, {**for_all, **(env or {})})
        if self._cluster is None or self._kind != kind:
            await self.close()
            cluster = Cluster(self._azure, workers=workers, apis=pairs, relays=pairs,
                              env={**_UPLOADS_PER_DAY, **kind[2]})
            with setting_up():
                self._cluster = await cluster.__aenter__()
            self._kind = kind
        return self._cluster

    async def tidy(self, *, passed: bool) -> None:
        """After a scenario: undo what it did, or give the cluster up. Raises
        `ReplicaCrashed` if one that `passed` has left a crash nobody saw."""
        self._azure.reset()
        if self._cluster is None:
            return
        try:
            await self._cluster.tidy()
        except Exception as damage:
            logger.warning("the cluster is replaced: %.300s", damage)
            await self.close(damage)
            if passed and isinstance(damage, ReplicaCrashed):
                raise
        finally:
            # What the scenario had left to do was counted meanwhile.
            self._azure.reset()

    async def close(self, damage: Exception | None = None) -> None:
        """With `damage`, a crash the scenario has met already is not raised again."""
        cluster, self._cluster = self._cluster, None
        if cluster is not None:
            await cluster.__aexit__(type(damage) if damage else None, damage, None)
