"""What a Report's status and cost depend on that is not in its database rows."""

from collections.abc import Awaitable, Callable, Mapping
from typing import Final

import structlog

from fdi.infrastructure.storage.artifact_store import ArtifactStore
from fdi.modules.documents.services.report_facts import StepFacts

log = structlog.get_logger(__name__)

# The prompts, models and taxonomy a model step would use now: what `key_material` reads.
StepKeys = Callable[[], Awaitable[Mapping[str, object]]]

# Without `StepKeys` a worker's own settings are all there is.
_NO_KEYS: Final[Mapping[str, object]] = {}


class Outside:
    """Reads each thing once, when it is first asked for. After `close` it reads nothing
    more, so it can be used under a Report's lock; `missed` then says that something a cost
    depends on was asked for that had not been read."""

    def __init__(self, store: ArtifactStore, step_keys: StepKeys | None) -> None:
        self._store, self._step_keys = store, step_keys
        self._counts: dict[tuple[str, str | None], int | None] = {}
        self._keys: Mapping[str, object] | None = None
        self._keys_read = self._closed = self.missed = False

    def close(self) -> None:
        self._closed = True

    def reopen(self) -> None:
        """For the next Report of the same request. What is read already is kept, and what
        could not be read is tried again."""
        self._closed = self.missed = False
        self._keys_read = self._keys is not None
        self._counts = {result: n for result, n in self._counts.items() if n is not None}

    async def count(
        self, source: StepFacts | None, key: str, *, for_cost: bool = True
    ) -> int | None:
        """How many items the result of `source` has under `key`. Without `for_cost` it is
        only to be shown, and can be left out."""
        if source is None or source.done is None or source.done.artifact_key is None:
            return None
        result = (source.done.artifact_key, source.done.output_hash)
        if result not in self._counts:
            if self._closed:
                self.missed = self.missed or for_cost
                return None
            self._counts[result] = await self._read_count(source.name, *result, key)
        return self._counts[result]

    async def _read_count(
        self, stage: str, artifact_key: str, output_hash: str | None, key: str
    ) -> int | None:
        try:
            body = await self._store.get_artifact(artifact_key, output_hash)
        except Exception as exc:  # noqa: BLE001 -- the status is shown without it
            log.warning("status.no_count", stage=stage, error=repr(exc))
            return None
        items = body.get(key) if isinstance(body, Mapping) else None
        return len(items) if isinstance(items, list) and items else None

    async def keys(self) -> Mapping[str, object] | None:
        """None if they could not be read."""
        if self._step_keys is None:
            return _NO_KEYS
        if not self._keys_read:
            if self._closed:
                self.missed = True
                return None
            try:
                self._keys = await self._step_keys()
            except Exception as exc:  # noqa: BLE001 -- then the cost is not known
                log.warning("status.no_step_keys", error=repr(exc))
            self._keys_read = True
        return self._keys
