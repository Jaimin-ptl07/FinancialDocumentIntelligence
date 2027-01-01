"""What `worker_app` and `api_app` put in place of the embedding model and of Milvus."""

import hashlib
import os
import signal
from collections.abc import Collection, Mapping

import httpx

from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable

# In an answer of the fake: the process that reads it dies at once, as one killed
# for its memory does.
KILL_CALLER_HEADER = "X-Harness-Kill-Caller"


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


class HashEmbedder:
    """384 values derived from the text: the BGE model's shape, without its weights."""

    def __init__(self, model: str) -> None:
        self.model = model

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[b / 255.0 for b in hashlib.shake_256(t.encode()).digest(384)] for t in texts]


class HttpVectorStore:
    """The vector store kept by `FakeAzure`. It fails as `MilvusVectorStore` does:
    one that does not answer, or answers that it cannot work, is
    `VectorStoreUnreachable`; one that refuses the request is an ordinary error.
    Processing a Report only writes vectors, so there is no search."""

    def __init__(self, url: str) -> None:
        self._url = url

    def _call(self, method: str, *, params: dict[str, str] | None = None,
              json: object = None) -> dict[str, int]:
        try:
            response = httpx.request(method, self._url, params=params, json=json, timeout=60)
        except httpx.TransportError as exc:
            raise VectorStoreUnreachable("the vector store stopped answering") from exc
        if response.is_server_error:
            raise VectorStoreUnreachable(f"the vector store answered {response.status_code}")
        response.raise_for_status()
        if KILL_CALLER_HEADER in response.headers:
            die()
        answer: dict[str, int] = response.json()
        return answer

    def upsert(self, items: list[Mapping[str, object]]) -> dict[str, object]:
        return {"upserted": self._call("POST", json=[dict(i) for i in items])["upserted"]}

    def count(self) -> int:
        return self._call("GET")["count"]

    def delete_document(self, doc_id: str) -> None:
        self._call("DELETE", params={"doc_id": doc_id})

    def delete_missing(self, doc_id: str, keep: Collection[str]) -> int:
        return self._call("DELETE", params={"doc_id": doc_id}, json=sorted(keep))["deleted"]
