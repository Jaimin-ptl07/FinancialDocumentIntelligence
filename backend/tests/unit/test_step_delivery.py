"""What a worker does with one `fdi.run_step` message, around `run_step` itself."""

from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace

import pytest
from minio.error import S3Error
from urllib3.exceptions import MaxRetryError

from fdi.core.config import Settings
from fdi.modules.documents import BreakerRules, FailureKind, RetryRules, StepFailure
from fdi.modules.documents.models import StageRun
from fdi.modules.documents.pipeline.breakers import says_away
from fdi.modules.documents.pipeline.failures import classify, missing_object, retry_delay
from fdi.workers import tasks


class Worker:
    def __init__(self, stage: str, status: str | None) -> None:
        self.step = None if status is None else SimpleNamespace(
            doc_id="doc", stage_name=stage, status=status)
        self.did: list[str] = []
        self.start_error: Exception | None = None
        self.run_error: Exception | None = None
        self.schema_errors: list[Exception] = []  # one for each time it is read
        self.services: dict[str, object] = {}

    async def get_step(self, step_id: str) -> object:
        return self.step

    async def deliver(self) -> list[str]:
        self.did.clear()
        await tasks._run_step_async("s1", db_url="postgresql+asyncpg://h/d")
        return self.did


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    def build(stage: str = "issuer", status: str | None = "queued") -> Worker:
        w = Worker(stage, status)

        @asynccontextmanager
        async def runtime(**_: object):  # type: ignore[no-untyped-def]
            if w.start_error:
                raise w.start_error
            yield SimpleNamespace(
                session_factory=nullcontext, store=None, database_url="",
                clients=SimpleNamespace(stage_services=dict),
                settings=SimpleNamespace(
                    **{name: f.default for name, f in Settings.model_fields.items()
                       if name.startswith(("step_", "split_", "circuit_breaker", "gpt_",
                                           "llm_", "usd_"))},
                    azure_di_model="", azure_di_polling_timeout_s=600, ocr_cost_per_page_inr=1,
                    extraction_schema_path="", standard_schema_path=""))

        async def run_step(step_id: str, **values: object) -> tuple[str, ...]:
            w.did.append(f"run, {values['lanes'].total} at once")
            assert values["rules"] == RetryRules()
            w.services = values["services"]  # type: ignore[assignment]
            if w.run_error:
                raise w.run_error
            assert w.step is not None
            w.step.status = "done"
            return ()

        async def flush(self: object, *, wait: bool = False) -> None:
            w.did.append(f"flush, wait={wait}")

        async def record(step_id: str, error: Exception, db_url: str | None) -> None:
            w.did.append(f"record {error}")

        async def schema(**_: object) -> tuple[dict[str, object], str]:
            if w.schema_errors:
                raise w.schema_errors.pop(0)
            return {"modules": ["one"]}, "seed"

        monkeypatch.setattr(tasks, "task_runtime", runtime)
        monkeypatch.setattr(tasks, "StepRepository", lambda s: w)
        monkeypatch.setattr(tasks, "run_step", run_step)
        monkeypatch.setattr(tasks, "_record_unstarted", record)
        monkeypatch.setattr(tasks, "load_schema", schema)
        monkeypatch.setattr(tasks, "llm_registry", lambda settings: None)
        monkeypatch.setattr(tasks.StepDispatcher, "from_settings",
                            lambda *a, **k: SimpleNamespace(flush=lambda **kw: flush(None, **kw)))
        return w

    return build


async def test_a_step_runs_and_what_it_made_due_is_sent(  # type: ignore[no-untyped-def]
    worker,
) -> None:
    assert await worker().deliver() == ["run, 2 at once", "flush, wait=True"]


@pytest.mark.parametrize("status", ["done", "running", "failed", None])
async def test_a_second_delivery_runs_nothing(  # type: ignore[no-untyped-def]
    worker, status: str | None
) -> None:
    """Found `running`, its worker may be lost: the sweep counts that, and no loop starts."""
    assert await worker("issuer", status).deliver() == ["flush, wait=True"]


def test_a_step_waiting_to_be_sent_again_is_not_shown_as_failed() -> None:
    waiting = StageRun(status="queued", error="no MinIO")
    assert waiting.failure is None
    assert StageRun(status="failed", error="no MinIO").failure == "no MinIO"


async def test_a_step_that_could_not_start_is_recorded(worker) -> None:  # type: ignore[no-untyped-def]
    w = worker()
    w.start_error = ConnectionError("no MinIO")
    with pytest.raises(ConnectionError):
        await w.deliver()
    assert w.did == ["record no MinIO"]
    w.start_error, w.run_error = None, KeyError("unknown stage")
    with pytest.raises(KeyError):
        await w.deliver()
    assert w.did == ["run, 2 at once", "flush, wait=True", "record 'unknown stage'"]


async def test_what_kept_a_step_from_starting_counts_by_the_rules_of_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postponed: list[tuple[object, ...]] = []

    class Session:
        async def commit(self) -> None:
            postponed.append(("commit",))

    class Engine:
        async def dispose(self) -> None: ...

    async def postpone(s: object, step_id: str, error: str, *, cause: object,
                       breakers: BreakerRules) -> bool:
        postponed.append((step_id, error, cause, breakers.failures, breakers.enabled))
        return True

    values = {name: f.default for name, f in Settings.model_fields.items()}
    monkeypatch.setattr(tasks, "get_settings", lambda: SimpleNamespace(
        **{**values, "circuit_breaker_failures": 7, "circuit_breakers_enabled": False}))
    monkeypatch.setattr(tasks, "make_engine", lambda url: Engine())
    monkeypatch.setattr(tasks, "make_session_factory",
                        lambda engine: lambda: nullcontext(Session()))
    monkeypatch.setattr(tasks, "postpone_step", postpone)
    down = ConnectionError("no MinIO")
    await tasks._record_unstarted("s1", down, "postgresql+asyncpg://h/d")
    assert postponed == [("s1", repr(down), down, 7, False), ("commit",)]


def _minio(code: str, status: int) -> S3Error:
    return S3Error(SimpleNamespace(status=status), code, "", "", "", "",  # type: ignore[arg-type]
                   bucket_name="b", object_name="k")


DOWN = MaxRetryError(None, "/artifacts")  # type: ignore[arg-type]


@pytest.mark.parametrize("stage", ["fog_mapping", "fog_reason", "facts"])
@pytest.mark.parametrize("error", [DOWN, _minio("SlowDown", 503)])
async def test_a_step_that_needs_the_taxonomy_waits_while_it_cannot_be_read(  # type: ignore[no-untyped-def]
    worker, stage: str, error: Exception
) -> None:
    """Begun without it, the step would end with no figures, for good."""
    w = worker(stage)
    w.schema_errors = [error]
    with pytest.raises(type(error)):
        await w.deliver()
    assert w.did == ["flush, wait=True", f"record {error}"]
    assert await w.deliver() == ["run, 2 at once", "flush, wait=True"]
    assert w.services["schema"] == {"modules": ["one"]}


async def test_the_other_steps_do_not_wait_for_the_taxonomy(  # type: ignore[no-untyped-def]
    worker,
) -> None:
    w = worker("ocr")
    w.schema_errors = [DOWN]
    assert await w.deliver() == ["run, 2 at once", "flush, wait=True"]


@pytest.mark.parametrize("stage", ["fog_mapping", "fog_reason", "facts"])
@pytest.mark.parametrize(("error", "kind"), [
    (ValueError("no JSON"), FailureKind.UNAVAILABLE),
    (_minio("NoSuchKey", 404), FailureKind.UNAVAILABLE),
    (_minio("NoSuchBucket", 404), FailureKind.UNAVAILABLE),
    (_minio("AccessDenied", 403), FailureKind.REFUSED),
])
async def test_only_a_store_that_is_away_is_waited_for(  # type: ignore[no-untyped-def]
    worker, stage: str, error: Exception, kind: FailureKind
) -> None:
    """No waiting helps against these, and no circuit breaker ends it. The step begins, and
    fails for want of the taxonomy: that uses an attempt, so it ends."""
    w = worker(stage)
    w.schema_errors = [error]
    assert await w.deliver() == ["run, 2 at once", "flush, wait=True"]
    assert "schema" not in w.services
    told = w.services["schema_failure"]
    assert isinstance(told, StepFailure)
    failure = classify(told, stage)
    assert failure.kind is kind
    assert repr(error) in failure.detail
    assert not says_away(failure, stage), "it uses an attempt"
    assert missing_object(told) is None, "no stored result is made again for it"
    stops_at_once = retry_delay(failure, 1, rand=lambda: 0.5) is None
    assert stops_at_once is (kind is FailureKind.REFUSED)
