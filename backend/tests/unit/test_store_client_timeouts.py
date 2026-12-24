"""The stores' clients give up on a server that accepts and never answers."""

import socket
import time
from collections.abc import Iterator

import pytest
import urllib3

from fdi.core.config import Settings
from fdi.infrastructure.storage import artifact_store
from fdi.workers.composition import make_minio
from tests.conftest import TEST_SIGNING_SECRET


@pytest.fixture
def silent_port() -> Iterator[int]:
    """Accepts connections (the kernel's backlog does) and never replies."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(8)
        yield s.getsockname()[1]


def _settings(port: int) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://u:p@h:5432/db",
        broker_url="amqp://guest:guest@h:5672/%2F", result_backend="redis://h:6379/0",
        s3_endpoint=f"127.0.0.1:{port}", s3_access_key="ak", s3_secret_key="sk",
        auth_secret=TEST_SIGNING_SECRET)


def test_minio_reads_give_up_after_one_retry(
    silent_port: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(artifact_store, "S3_READ_TIMEOUT_S", 0.2)
    client = make_minio(_settings(silent_port))
    started = time.monotonic()
    with pytest.raises(urllib3.exceptions.HTTPError):
        client.get_object("bucket", "k")
    assert time.monotonic() - started < 5
