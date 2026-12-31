"""What `worker_app` puts in place of the embedding model and of Milvus."""

import hashlib
from collections.abc import Mapping

import httpx

from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable


class HashEmbedder:
    """384 values derived from the text: the BGE model's shape, without its weights."""

    def __init__(self, model: str) -> None:
        self.model = model

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[b / 255.0 for b in hashlib.shake_256(t.encode()).digest(384)] for t in texts]


class HttpVectorStore:
    """The vector store kept by `FakeAzure`. It fails as `MilvusVectorStore` does:
    one that does not answer is `VectorStoreUnreachable`. Processing a Report only
    writes vectors, so there is no search."""

    def __init__(self, url: str) -> None:
        self._url = url

    def _call(self, method: str, *, params: dict[str, str] | None = None,
              json: object = None) -> dict[str, int]:
        try:
            response = httpx.request(method, self._url, params=params, json=json, timeout=60)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise VectorStoreUnreachable("the vector store stopped answering") from exc
        answer: dict[str, int] = response.json()
        return answer

    def upsert(self, items: list[Mapping[str, object]]) -> dict[str, object]:
        return {"upserted": self._call("POST", json=[dict(i) for i in items])["upserted"]}

    def count(self) -> int:
        return self._call("GET")["count"]

    def delete_document(self, doc_id: str) -> None:
        self._call("DELETE", params={"doc_id": doc_id})
