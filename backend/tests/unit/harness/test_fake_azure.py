"""The fake Azure behaves as the real SDKs expect, and fails as it is told to.

Driven with the product's own clients. Most tests are synchronous, so the event
loop that started the fake is stopped while they run: the fake must still answer.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from azure.core.exceptions import HttpResponseError

from fdi.infrastructure.llm.model_policy import ModelCallFailed, ModelCallPolicy
from fdi.infrastructure.ocr.azure import AzureOcrClient
from fdi.infrastructure.ocr.errors import OcrResultLost
from fdi.modules.documents.domain.ocr_schema import normalize_ocr
from fdi.modules.documents.domain.semantic import CHECK_HEADING, CLASSIFY_PROMPT, SectionType
from fdi.modules.documents.infrastructure.azure_semantic import AzureOpenAIClient
from fdi.modules.extraction.infrastructure.azure_extractor import AzureOpenAIExtractorClient
from fdi.modules.facts.domain.fog.mapping import CHECK_QUESTION, MAP_PROMPT
from fdi.modules.retrieval.ports.vector import VectorStoreUnreachable
from fdi.shared.llm.call import Operation
from tests.harness.processing import stand_ins
from tests.harness.processing.fake_azure import (
    FakeAzure,
    Reply,
    UnusedReplies,
    asks_for_a_label,
)
from tests.harness.processing.report import REPORT_PDF
from tests.harness.processing.stand_ins import HashEmbedder, HttpVectorStore

CLASSIFY = CLASSIFY_PROMPT.meta(Operation.SEMANTIC_CLASSIFY)


@pytest.fixture
async def azure() -> AsyncIterator[FakeAzure]:
    async with FakeAzure() as fake:
        yield fake


def _local(azure: FakeAzure) -> str:
    return f"http://127.0.0.1:{azure.port}"


def _ocr(azure: FakeAzure) -> AzureOcrClient:
    return AzureOcrClient(endpoint=_local(azure), key="k", model="prebuilt-layout",
                          api_version="2024-11-30", polling_timeout_s=30)


def _openai(azure: FakeAzure) -> dict[str, object]:
    waits: list[float] = []
    policy = ModelCallPolicy(max_attempts=2, timeout_seconds=5, sleep=waits.append,
                             rand=lambda: 0.0)
    return {"endpoint": _local(azure), "key": "k", "deployment": "gpt", "model": "gpt",
            "api_version": "2024-10-21", "policy": policy}


def _classify(azure: FakeAzure, text: str = "text") -> str:
    client = AzureOpenAIClient(**_openai(azure))  # type: ignore[arg-type]
    return client.classify("Notes", text, meta=CLASSIFY, system=CLASSIFY_PROMPT.text).label


def _item(chunk: str, doc: str = "d1") -> dict[str, object]:
    return {"id": f"{doc}:{chunk}", "vector": [0.0], "metadata": {"doc_id": doc}}


# --- the services ------------------------------------------------------------


def test_ocr_returns_the_made_up_report(azure: FakeAzure) -> None:
    result = normalize_ocr(_ocr(azure).analyze(REPORT_PDF))

    assert len(result["pages"]) == 6  # type: ignore[arg-type]
    assert result["tables"]
    assert (azure.ocr_submits, azure.ocr_collects) == (1, 1)


def test_chat_answers_by_what_the_prompt_asks_for(azure: FakeAzure) -> None:
    assert _classify(azure) in set(SectionType)

    extractor = AzureOpenAIExtractorClient(**_openai(azure))  # type: ignore[arg-type]
    mapped = extractor.extract(system=MAP_PROMPT.text, user="ROWS",
                               meta=MAP_PROMPT.meta(Operation.FOG_MAPPING))
    assert mapped.data == {}
    assert mapped.usage is not None


def test_the_same_question_has_the_same_hash(azure: FakeAzure) -> None:
    for text in ("one", "two", "one"):
        _classify(azure, text)

    first, second, third = azure.chat_calls
    assert first == third != second


def test_vectors_are_stored_counted_and_deleted_by_report(azure: FakeAzure) -> None:
    store = HttpVectorStore(f"{_local(azure)}/vectors")

    assert store.upsert([_item("s0"), _item("s1"), _item("s0", "d2")]) == {"upserted": 3}
    assert store.upsert([_item("s0")]) == {"upserted": 1}
    assert store.count() == 3
    assert store.delete_missing("d1", ["d1:s1"]) == 1
    assert set(azure.vectors) == {"d1:s1", "d2:s0"}
    store.delete_document("d1")
    assert set(azure.vectors) == {"d2:s0"}


def test_the_embedder_is_deterministic_and_384_wide() -> None:
    first, second, again = HashEmbedder("m").embed(["a", "b", "a"])
    assert len(first) == 384
    assert first == again != second


# --- the faults --------------------------------------------------------------


def test_replies_are_used_once_in_order_and_failures_are_not_work(
    azure: FakeAzure,
) -> None:
    azure.script("chat", Reply(status=429), Reply(status=503), Reply())

    with pytest.raises(ModelCallFailed, match="server_error"):  # both attempts spent
        _classify(azure)
    assert azure.chat_calls == []
    _classify(azure)
    _classify(azure)
    assert len(azure.chat_calls) == 2


def test_a_scripted_reply_affects_only_its_service(azure: FakeAzure) -> None:
    azure.script("vectors", Reply(status=503))

    _classify(azure)
    with pytest.raises(VectorStoreUnreachable):
        HttpVectorStore(f"{_local(azure)}/vectors").count()


def test_retry_after_reaches_the_client(azure: FakeAzure) -> None:
    azure.script("chat", Reply(status=429, retry_after="7"))
    options = _openai(azure)
    waits: list[float] = []
    options["policy"] = ModelCallPolicy(max_attempts=2, sleep=waits.append, rand=lambda: 0.0)
    client = AzureOpenAIClient(**options)  # type: ignore[arg-type]

    client.classify("h", "t", meta=CLASSIFY, system=CLASSIFY_PROMPT.text)

    assert waits == [7.0]


def test_a_refused_ocr_submit_is_not_counted(azure: FakeAzure) -> None:
    azure.script("ocr", Reply(status=400))

    with pytest.raises(HttpResponseError) as refused:
        _ocr(azure).analyze(REPORT_PDF)
    assert refused.value.status_code == 400
    assert azure.ocr_submits == 0


def test_an_ocr_result_can_fail_after_its_submit_succeeded(azure: FakeAzure) -> None:
    azure.script("ocr", Reply(), Reply(status=404))

    with pytest.raises(OcrResultLost):
        _ocr(azure).analyze(REPORT_PDF)
    assert (azure.ocr_submits, azure.ocr_collects) == (1, 0)


@pytest.mark.parametrize(("drop", "counted"), [("before", 0), ("after", 1)])
def test_a_dropped_call_is_work_only_when_dropped_after(
    azure: FakeAzure, drop: str, counted: int
) -> None:
    azure.script("chat", Reply(drop=drop))  # type: ignore[arg-type]
    azure.script("vectors", Reply(drop=drop))  # type: ignore[arg-type]
    azure.script("ocr", Reply(drop=drop))  # type: ignore[arg-type]

    with pytest.raises(httpx.TransportError):
        httpx.post(f"{_local(azure)}/openai/deployments/gpt/chat/completions", json={})
    with pytest.raises(VectorStoreUnreachable):
        HttpVectorStore(f"{_local(azure)}/vectors").upsert([_item("s0")])
    with pytest.raises(httpx.TransportError):
        httpx.post(f"{_local(azure)}/documentintelligence/documentModels/m:analyze",
                   content=REPORT_PDF)

    assert len(azure.chat_calls) == len(azure.vectors) == azure.ocr_submits == counted


def test_a_delayed_call_is_counted_when_it_arrives(azure: FakeAzure) -> None:
    azure.delay("chat", 1.0)
    url = f"{_local(azure)}/openai/deployments/gpt/chat/completions"

    with pytest.raises(httpx.ReadTimeout):
        httpx.post(url, json={}, timeout=0.2)
    assert len(azure.chat_calls) == 1  # Azure worked, and bills, though the caller left

    started = time.perf_counter()
    httpx.post(url, json={"n": 2}, timeout=5).raise_for_status()
    assert time.perf_counter() - started >= 1.0


def test_a_delayed_ocr_is_submitted_at_once_and_not_ready(azure: FakeAzure) -> None:
    azure.delay("ocr", 60)  # far longer than a busy machine takes to ask
    submitted = httpx.post(
        f"{_local(azure)}/documentintelligence/documentModels/m:analyze",
        content=REPORT_PDF, timeout=30)

    assert azure.ocr_submits == 1
    result = httpx.get(submitted.headers["operation-location"], timeout=30)
    assert result.json()["status"] == "running"
    assert azure.ocr_collects == 0


def test_a_delayed_ocr_is_ready_after_its_delay(azure: FakeAzure) -> None:
    azure.delay("ocr", 0.5)
    started = time.monotonic()
    submitted = httpx.post(
        f"{_local(azure)}/documentintelligence/documentModels/m:analyze", content=REPORT_PDF)
    result = submitted.headers["operation-location"]

    while httpx.get(result).json()["status"] == "running":
        assert time.monotonic() - started < 30
        time.sleep(0.05)
    assert time.monotonic() - started >= 0.5
    assert azure.ocr_collects == 1


def test_containers_get_an_address_that_leads_to_the_host(azure: FakeAzure) -> None:
    assert azure.url == f"http://host.docker.internal:{azure.port}"


def test_a_scripted_retry_after_replaces_the_usual_one(azure: FakeAzure) -> None:
    azure.script("ocr", Reply(retry_after="7"))

    submitted = httpx.post(
        f"{_local(azure)}/documentintelligence/documentModels/m:analyze", content=REPORT_PDF)

    assert submitted.status_code == 202
    assert submitted.headers.get_list("retry-after") == ["7"]


# --- mistakes in the harness are not faults -----------------------------------


@pytest.mark.parametrize(("method", "path", "body", "error"), [
    ("POST", "/vectors", b"not json", ValueError),
    ("DELETE", "/vectors", b"", KeyError),
])
async def test_a_bug_in_the_fake_fails_the_scenario(
    method: str, path: str, body: bytes, error: type[Exception]
) -> None:
    with pytest.raises(ExceptionGroup) as failed:
        async with FakeAzure() as fake:
            async with httpx.AsyncClient() as client:
                with pytest.raises(httpx.TransportError):
                    await client.request(method, f"{_local(fake)}{path}", content=body)
    assert failed.group_contains(error)


async def test_a_request_the_fake_does_not_know_fails_the_scenario() -> None:
    with pytest.raises(ExceptionGroup) as failed:
        async with FakeAzure() as fake, httpx.AsyncClient() as client:
            assert (await client.get(f"{_local(fake)}/openai/models")).status_code == 404
    assert failed.group_contains(LookupError, match="GET /openai/models")


async def test_a_bug_in_the_fake_does_not_replace_the_error_of_the_test() -> None:
    with pytest.raises(AssertionError, match="the test's own") as failed:
        async with FakeAzure() as fake, httpx.AsyncClient() as client:
            await client.get(f"{_local(fake)}/openai/models")
            raise AssertionError("the test's own")
    assert "GET /openai/models" in "".join(failed.value.__notes__)


async def test_a_caller_that_dies_mid_call_is_not_a_bug_in_the_fake() -> None:
    head = b"POST /vectors HTTP/1.1\r\nHost: x\r\nContent-Length: 100\r\n\r\n"
    async with FakeAzure() as fake:
        # Leaves with its request half sent, then with its answer unread.
        fake.delay("chat", 0.2)
        chat = (b"POST /openai/deployments/gpt/chat/completions HTTP/1.1\r\nHost: x\r\n"
                b"Content-Length: 2\r\n\r\n{}")
        for request in (head + b'[{"id"', chat):
            _, writer = await asyncio.open_connection("127.0.0.1", fake.port)
            writer.write(request)
            await writer.drain()
            writer.transport.abort()
        await asyncio.sleep(0.5)
        assert fake.vectors == {}


# --- faults that last, and replies nobody took --------------------------------


def _ask(azure: FakeAzure, content: bytes = b"{}", timeout: float = 10) -> httpx.Response:
    return httpx.post(f"{_local(azure)}/openai/deployments/gpt/chat/completions",
                      content=content, timeout=timeout)


def test_a_service_stays_down_until_it_is_put_up_again(azure: FakeAzure) -> None:
    azure.down("vectors")
    store = HttpVectorStore(f"{_local(azure)}/vectors")

    for _ in range(3):
        with pytest.raises(VectorStoreUnreachable):
            store.upsert([_item("s0")])
    assert azure.vectors == {}
    assert azure.faulted["vectors"] == 3
    assert _ask(azure).status_code == 200  # the others work

    azure.up("vectors")
    assert store.upsert([_item("s0")]) == {"upserted": 1}


def test_a_service_can_be_down_in_a_given_way(azure: FakeAzure) -> None:
    azure.down("chat", Reply(status=429, retry_after="90"))

    for _ in range(2):
        refused = _ask(azure)
        assert (refused.status_code, refused.headers["retry-after"]) == (429, "90")
    assert azure.chat_calls == []


def test_ocr_that_is_down_also_refuses_to_report_progress(azure: FakeAzure) -> None:
    azure.delay("ocr", 60)
    submitted = httpx.post(
        f"{_local(azure)}/documentintelligence/documentModels/m:analyze", content=REPORT_PDF)
    azure.down("ocr")

    assert httpx.get(submitted.headers["operation-location"]).status_code == 503


def test_a_caller_asking_for_an_unfinished_ocr_is_counted(azure: FakeAzure) -> None:
    azure.delay("ocr", 60)
    submitted = httpx.post(
        f"{_local(azure)}/documentintelligence/documentModels/m:analyze", content=REPORT_PDF)
    assert azure.ocr_polls == 0

    httpx.get(submitted.headers["operation-location"])
    assert azure.ocr_polls == 1


def test_a_held_call_is_counted_and_answered_when_released(azure: FakeAzure) -> None:
    azure.hold("chat")
    with ThreadPoolExecutor() as pool:
        held = pool.submit(_ask, azure)
        deadline = time.monotonic() + 5
        while not azure.chat_calls:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        time.sleep(0.2)
        assert not held.done()

        azure.release("chat")
        assert held.result(timeout=5).status_code == 200


def test_a_delay_can_be_for_section_labels_only(azure: FakeAzure) -> None:
    azure.delay("chat", 60, only=asks_for_a_label)

    assert _ask(azure, b'{"response_format": {"type": "json_object"}}').status_code == 200
    with pytest.raises(httpx.ReadTimeout):
        _ask(azure, timeout=0.2)


def test_a_hold_can_be_for_section_labels_only(azure: FakeAzure) -> None:
    azure.hold("chat", only=asks_for_a_label)
    assert _ask(azure, b'{"response_format": {"type": "json_object"}}').status_code == 200
    with pytest.raises(httpx.ReadTimeout):
        _ask(azure, timeout=0.2)


def test_a_refused_question_is_known_but_not_paid_for(azure: FakeAzure) -> None:
    azure.script("chat", Reply(status=503))
    for _ in range(2):
        _ask(azure)
    assert len(azure.chat_requests) == 2
    assert len(set(azure.chat_requests)) == 1
    assert len(azure.chat_calls) == 1


def test_one_reply_can_be_late(azure: FakeAzure) -> None:
    azure.script("ocr", Reply(drop="after", wait=0.5))
    started = time.monotonic()

    with pytest.raises(httpx.TransportError):
        httpx.post(f"{_local(azure)}/documentintelligence/documentModels/m:analyze",
                   content=REPORT_PDF)
    assert time.monotonic() - started >= 0.5
    assert azure.ocr_submits == 1


def test_an_answer_can_kill_the_worker_that_reads_it(
    azure: FakeAzure, monkeypatch: pytest.MonkeyPatch
) -> None:
    deaths: list[str] = []
    monkeypatch.setattr(stand_ins, "die", lambda: deaths.append("killed"))
    azure.script("vectors", Reply(kill_caller=True))
    store = HttpVectorStore(f"{_local(azure)}/vectors")

    store.upsert([_item("s0")])
    assert deaths == ["killed"]
    store.upsert([_item("s0")])
    assert deaths == ["killed"]


def test_only_the_vector_store_can_kill_its_caller(azure: FakeAzure) -> None:
    with pytest.raises(ValueError, match="only the vector store"):
        azure.script("chat", Reply(kill_caller=True))


@pytest.mark.parametrize("status", [400, 404, 422])
def test_a_refusal_of_the_vector_store_is_not_an_outage(azure: FakeAzure, status: int) -> None:
    azure.script("vectors", Reply(status=status))

    with pytest.raises(httpx.HTTPStatusError):
        HttpVectorStore(f"{_local(azure)}/vectors").upsert([_item("s0")])


def test_the_vectors_of_one_report_are_given_by_chunk(azure: FakeAzure) -> None:
    HttpVectorStore(f"{_local(azure)}/vectors").upsert(
        [_item("s0"), _item("t1"), _item("s0", "d10")])

    assert azure.vectors_of("d1") == {"s0", "t1"}


def test_a_reset_forgets_faults_and_counts_but_not_what_is_stored(azure: FakeAzure) -> None:
    HttpVectorStore(f"{_local(azure)}/vectors").upsert([_item("s0")])
    _ask(azure)
    azure.script("chat", Reply(status=503))
    azure.down("vectors")
    azure.delay("chat", 60)

    azure.reset()

    assert _ask(azure).status_code == 200
    assert len(azure.chat_calls) == 1
    assert azure.faulted == {}
    assert azure.vectors_of("d1") == {"s0"}


async def test_a_scripted_reply_nobody_took_fails_the_scenario() -> None:
    with pytest.raises(ExceptionGroup) as failed:
        async with FakeAzure() as fake:
            fake.script("chat", Reply(status=429), Reply(status=429))
            _ask(fake)
    assert failed.group_contains(UnusedReplies, match="chat: 1")


async def test_replies_cleared_on_purpose_do_not_fail_the_scenario() -> None:
    async with FakeAzure() as fake:
        fake.script("chat", Reply(status=429))
        with pytest.raises(UnusedReplies):
            fake.check_script_used()
        fake.clear_script()
        fake.check_script_used()


@pytest.mark.parametrize("method", ["PUT", "PATCH", "HEAD"])
async def test_a_method_the_fake_does_not_know_fails_the_scenario(method: str) -> None:
    with pytest.raises(ExceptionGroup) as failed:
        async with FakeAzure() as fake, httpx.AsyncClient() as client:
            answer = await client.request(method, f"{_local(fake)}/vectors")
            assert answer.status_code == 404
    assert failed.group_contains(LookupError, match=f"{method} /vectors")


# --- section labels and line mappings, which run side by side ----------------

_LABEL, _MAPPING = b'{"q": "label"}', b'{"response_format": {"type": "json_object"}}'


def test_labels_and_mappings_are_counted_apart(azure: FakeAzure) -> None:
    azure.script("chat", Reply(status=503))
    for body in (_MAPPING, _MAPPING, _LABEL):
        _ask(azure, body)

    assert (len(azure.mappings.asked), len(azure.mappings.answered)) == (2, 1)
    assert azure.mappings.faulted == 1
    assert (len(azure.labels.asked), len(azure.labels.answered)) == (1, 1)
    assert azure.labels.faulted == 0
    assert len(azure.chat_calls) == 2


def test_a_check_is_no_section(azure: FakeAzure) -> None:
    """Asked as the product does, with the section's own heading in one and not the other."""
    client = AzureOpenAIClient(**_openai(azure))  # type: ignore[arg-type]
    azure.script("chat", Reply(status=503))
    for heading, text in ((CHECK_HEADING, ""), (CHECK_HEADING, "a text"), ("Notes", "")):
        client.classify(heading, text, meta=CLASSIFY, system=CLASSIFY_PROMPT.text)

    assert (len(azure.checks.asked), len(azure.checks.answered)) == (2, 1)
    assert (azure.checks.faulted, azure.labels.faulted) == (1, 0)
    assert len(azure.labels.answered) == 2
    assert azure.chat_requests == azure.chat_calls == azure.labels.answered
    azure.reset()
    assert azure.checks.asked == []


def test_a_check_is_no_line_mapping(azure: FakeAzure) -> None:
    for user in (CHECK_QUESTION, "TITLE: Revenue\n" + CHECK_QUESTION):
        _ask(azure, json.dumps({
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": user}]}).encode())
    assert (len(azure.checks.answered), len(azure.mappings.answered)) == (1, 1)


def test_only_one_kind_of_question_can_be_down(azure: FakeAzure) -> None:
    azure.down("chat", Reply(status=503), only=asks_for_a_label)
    assert _ask(azure, _MAPPING).status_code == 200
    assert _ask(azure, _LABEL).status_code == 503


async def test_a_mistake_is_raised_once_by_the_scenario_it_belongs_to() -> None:
    async with FakeAzure() as azure:
        azure.mistake(LookupError("no such request"))
        with pytest.raises(ExceptionGroup, match="the fake Azure itself failed"):
            azure.check_mistakes()
        azure.check_mistakes()
