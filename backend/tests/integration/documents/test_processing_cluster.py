"""The processing harness itself: real worker, API and relay containers of the
working tree, driven against a fake Azure. The failure scenarios build on it.
"""

import json
import textwrap
from collections.abc import AsyncIterator

import docker
import pytest
import pytest_asyncio

from tests.harness.processing.cluster import LABEL, Cluster
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.report import REPORT_PDF


@pytest.mark.harness
async def test_a_report_is_processed_by_real_workers(scenario) -> None:
    scenario.row("P0", fault="none", expected="every step done", epic="E2")
    async with FakeAzure() as azure, Cluster(azure) as c:
        doc = await c.upload(REPORT_PDF, year="FY2024-25")
        # Steps run again as later ones finish, so wait until none is left open.
        await c.until(lambda s: s.latest(doc, "index") == "done"
                      and s.latest(doc, "fog_reason") == "done"
                      and all(step["status"] == "done" for step in s.steps), timeout_s=90)
        assert azure.ocr_submits == 1
        assert len(azure.chat_calls) == len(set(azure.chat_calls)) > 0
        # `index` also ends as done when a worker has no vector store at all.
        assert azure.vectors
        assert all(key.startswith(f"{doc}:") for key in azure.vectors)


# Before the tests that share a cluster: one at a time is what a machine can take.
async def test_a_failed_start_leaves_nothing_behind() -> None:
    async with FakeAzure() as azure:
        broken = Cluster(azure, env={"FDI_NO_SUCH_SETTING": "1"})
        with pytest.raises(RuntimeError, match="FDI_NO_SUCH_SETTING"):
            async with broken:
                pass

    client = docker.from_env()
    mine = {"label": f"{LABEL}={broken.id}"}
    assert client.containers.list(all=True, filters=mine) == []
    assert client.networks.list(filters=mine) == []


# --- the controls the failure scenarios use ----------------------------------


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def azure() -> AsyncIterator[FakeAzure]:
    async with FakeAzure() as fake:
        yield fake


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def cluster(azure: FakeAzure) -> AsyncIterator[Cluster]:
    # The shortest the product allows, so that what was lost comes back within a test.
    quick = {"FDI_STEP_RESEND_AFTER_SECONDS": "30", "FDI_STEP_LEASE_SECONDS": "30"}
    async with Cluster(azure, workers=2, apis=2, relays=2, env=quick) as c:
        yield c


def _report(n: int) -> bytes:
    """The same Report under another checksum: a PDF may end with a comment."""
    return REPORT_PDF + b"%% copy %d\n" % n


# pymilvus loads the nearest .env when imported, so it goes first.
_WHAT_IT_SEES = textwrap.dedent("""
    import json, os
    before = dict(os.environ)
    import pymilvus
    import fdi
    from fdi.core.config import get_settings
    s = get_settings()
    print(json.dumps({
        "fdi": fdi.__file__,
        "env_file_loaded": dict(os.environ) != before,
        "azure": [s.azure_di_endpoint, s.gpt_endpoint],
        "off": [s.langfuse_host, s.sentry_dsn, s.atlas_endpoint, s.milvus_uri],
    }))
""")


@pytest.mark.parametrize("role", ["worker", "api", "relay"])
async def test_a_container_runs_the_working_tree_and_knows_only_the_fake(
    cluster: Cluster, azure: FakeAzure, role: str
) -> None:
    seen = json.loads(
        (await cluster.run_in(role, "python", "-c", _WHAT_IT_SEES)).splitlines()[-1])

    assert seen == {
        "fdi": "/work/backend/src/fdi/__init__.py",
        "env_file_loaded": False,
        "azure": [azure.url, azure.url],
        "off": [None, None, None, None],
    }


async def test_a_scenario_cannot_point_a_container_at_another_service(
    azure: FakeAzure,
) -> None:
    with pytest.raises(ValueError, match="FDI_GPT_ENDPOINT"):
        Cluster(azure, env={"FDI_GPT_ENDPOINT": "https://example.openai.azure.com"})


async def test_queued_work_survives_a_restart_of_the_services(
    cluster: Cluster, azure: FakeAzure
) -> None:
    submits = azure.ocr_submits
    try:
        await cluster.kill("worker", 0)
        await cluster.kill("worker", 1)
        doc = await cluster.upload(_report(1), year="FY2023-24")

        for service in ("rabbitmq", "postgres", "minio", "redis"):
            try:
                await cluster.stop_service(service)
            finally:
                await cluster.start_service(service)
        [waiting] = await cluster.steps(doc)
        assert (waiting["stage_name"], waiting["status"], waiting["started_at"]) == (
            "ocr", "queued", None)

        await cluster.start("worker")
        await cluster.until(lambda s: s.latest(doc, "ocr") == "done", timeout_s=60)
        assert azure.ocr_submits == submits + 1
        assert (await cluster.steps(doc))[0]["stage_name"] == "ocr"
    finally:
        await cluster.restore("worker")


async def test_a_purged_queue_loses_no_work(cluster: Cluster) -> None:
    try:
        await cluster.kill("worker", 0)
        await cluster.kill("worker", 1)
        lost = await cluster.upload(_report(2), year="FY2022-23")
        await cluster.purge_queue()
        kept = await cluster.upload(_report(3), year="FY2021-22")
    finally:
        await cluster.restore("worker")
    await cluster.until(lambda s: s.latest(kept, "ocr") == s.latest(lost, "ocr") == "done",
                        timeout_s=120)


async def test_another_api_takes_over_and_a_killed_api_and_relay_return(
    cluster: Cluster,
) -> None:
    try:
        await cluster.kill("relay")
        await cluster.kill("api")
        assert await cluster.upload(_report(4), year="FY2020-21")
    finally:
        await cluster.restore("api")
        await cluster.restore("relay")  # returns once it relays again
    for role in ("api", "relay"):
        assert await cluster.run_in(role, "echo", "up") == "up\n"


async def test_a_hung_api_fails_the_upload(cluster: Cluster) -> None:
    client = docker.from_env()
    apis = client.containers.list(
        filters={"label": f"{LABEL}={cluster.id}", "name": f"harness-{cluster.id}-api"})
    for api in apis:
        api.kill(signal="SIGSTOP")  # still up and accepting connections
    try:
        with pytest.raises(RuntimeError, match="the API does not answer"):
            await cluster.upload(_report(6), year="FY2018-19")
    finally:
        for api in apis:
            api.kill(signal="SIGCONT")


async def test_a_timeout_says_what_the_steps_and_containers_did(cluster: Cluster) -> None:
    doc = await cluster.upload(_report(5), year="FY2019-20")
    await cluster.until(lambda s: s.latest(doc, "ocr") == "done", timeout_s=60)

    with pytest.raises(TimeoutError) as timeout:
        await cluster.until(lambda s: s.latest(doc, "no_such_step") == "done", timeout_s=0.5)
    assert f"{doc} ocr: done" in str(timeout.value)
    assert "--- worker 0" in str(timeout.value)
