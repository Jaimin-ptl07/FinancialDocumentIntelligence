"""How an upload into a Batch is let in (`admit_batch_upload`)."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from fdi.modules.companies import dependencies
from fdi.modules.companies.dependencies import BATCH_UPLOADS_AT_ONCE, admit_batch_upload
from fdi.modules.documents import BatchRefused, NoSuchBatch


class Api:
    """One API process: its sessions, and its places for these uploads."""

    def __init__(self) -> None:
        self.sessions = self.most_sessions = self.uploading = self.most_uploading = 0
        self.go_on = asyncio.Event()
        self.request: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            batch_uploads=asyncio.Semaphore(BATCH_UPLOADS_AT_ONCE))))

    @asynccontextmanager
    async def session(self) -> Any:
        self.sessions += 1
        yield object()
        self.sessions -= 1

    def admit(self, batch_id: str | None = "batch") -> Any:
        return asynccontextmanager(admit_batch_upload)(
            self.request, self.session, "user", batch_id)  # type: ignore[arg-type]

    async def upload(self) -> None:
        async with self.admit():
            self.uploading += 1
            self.most_uploading = max(self.most_uploading, self.uploading)
            await self.go_on.wait()
            self.uploading -= 1


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Api:
    async def fine(*_: object) -> None: ...

    monkeypatch.setattr(dependencies, "require_admin", fine)
    monkeypatch.setattr(dependencies, "check_batch_open", fine)
    return Api()


async def test_few_are_stored_at_once_and_the_others_hold_no_connection(api: Api) -> None:
    uploads = [asyncio.create_task(api.upload()) for _ in range(3 * BATCH_UPLOADS_AT_ONCE)]
    for _ in range(20):
        await asyncio.sleep(0)
    assert api.uploading == BATCH_UPLOADS_AT_ONCE and api.sessions == 0
    async with api.admit(None) as batch_id:
        assert batch_id is None, "an everyday upload does not wait for them"
    api.go_on.set()
    await asyncio.gather(*uploads)
    assert api.most_uploading == BATCH_UPLOADS_AT_ONCE and api.uploading == 0


@pytest.mark.parametrize(("problem", "status"), [
    (NoSuchBatch("batch"), 404), (BatchRefused("The Batch has finished."), 409)])
async def test_an_upload_the_batch_cannot_take_is_refused_before_it_is_stored(
    api: Api, monkeypatch: pytest.MonkeyPatch, problem: Exception, status: int
) -> None:
    async def refuse(*_: object) -> None:
        raise problem

    monkeypatch.setattr(dependencies, "check_batch_open", refuse)
    with pytest.raises(HTTPException) as refused:
        await api.upload()
    assert refused.value.status_code == status and api.most_uploading == 0
