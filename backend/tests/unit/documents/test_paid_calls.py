"""Every paid answer is saved with its cost as it arrives, and never asked for twice
(E2 spec §6.1). Over the in-memory worker of test_run_step.py; on Postgres in
tests/integration/documents/test_paid_answers.py."""

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
import structlog

from fdi.core.config import Settings
from fdi.infrastructure.llm.model_policy import ModelCallPolicy
from fdi.modules.documents import StepFailure
from fdi.modules.documents.domain.semantic import CLASSIFY_PROMPT
from fdi.modules.documents.pipeline.failures import FailureKind, RetryRules
from fdi.modules.documents.repositories.steps import ClaimedStep
from fdi.modules.documents.services.paid_calls import PaidCalls, PaidCallSettings
from fdi.modules.documents.services.retries import last_attempt_for
from fdi.modules.jobs import LeaseLost
from fdi.shared.llm.call import CallMeta, ModelChoice, Operation
from fdi.shared.llm.paid import CallFailed
from fdi.shared.llm.pricing import LlmCallUsage
from tests.unit.documents.test_run_step import Worker, worker  # noqa: F401

META = CLASSIFY_PROMPT.meta(Operation.SEMANTIC_CLASSIFY)
USAGE = LlmCallUsage(model="gpt-4o", input_tokens=1000, output_tokens=100, duration_ms=5)
COST = Decimal("0.3325")  # (1000 * 2.5 + 100 * 10) / 1e6 USD, at 95 INR
CHOICE = ModelChoice(version=1, deployment="d", model="m", temperature=0.0,
                     input_usd_per_mtok=2.5, output_usd_per_mtok=10.0)


class Caller:
    """A step that asks a model. Its answers are words, kept as {"word": ...}."""

    def __init__(self, worker: Worker) -> None:  # noqa: F811
        self.worker = worker
        self.asked: list[str] = []
        self.during: Callable[[], object] = lambda: None
        self.answer = "yes"

    async def begin(self) -> "Caller":
        """The step is claimed, by this worker."""
        await self.worker.request("a")
        claimed = await self.worker.claim(self.worker.id_of("a"), "token")
        assert claimed is not None
        self.step: ClaimedStep = claimed
        self.calls = self.attempt()
        return self

    def attempt(self, **options: object) -> PaidCalls:
        calls = PaidCalls(
            self.worker.lease, self.step, token="token",  # type: ignore[arg-type]
            **options)  # type: ignore[arg-type]
        calls.load()
        return calls

    def ask(self, question: str = "q", *, meta: CallMeta = META,
            usage: LlmCallUsage | None = USAGE) -> str:
        def fn() -> str:
            self.asked.append(question)
            self.during()
            return self.answer

        return self.calls.call(
            source="semantic_classify", request={"question": question}, meta=meta, fn=fn,
            usage_of=lambda _: usage, dump=lambda word: {"word": word},
            load=lambda saved: saved["word"])  # type: ignore[index]


@pytest.fixture
async def caller(worker: Worker) -> Caller:  # noqa: F811
    return await Caller(worker).begin()


async def test_an_answer_is_saved_with_its_charge(caller: Caller) -> None:
    assert caller.ask() == "yes"
    w = caller.worker
    assert [a.answer for a in w.answers.values()] == [{"word": "yes"}]
    assert w.usage == [caller.step.id] and w.cost == COST


async def test_a_saved_answer_is_not_paid_for_again(caller: Caller) -> None:
    """In the same attempt, and in the next one."""
    caller.ask()
    assert caller.ask() == "yes"
    caller.calls = caller.attempt()
    assert caller.ask() == "yes"
    assert caller.asked == ["q"] and caller.worker.cost == COST


@pytest.mark.parametrize("change", [
    {"prompt_version": 2}, {"prompt_hash": "other"}, {"prompt_name": "other"},
    {"model": replace(CHOICE, deployment="e")}, {"model": replace(CHOICE, model="n")},
    {"model": replace(CHOICE, temperature=0.5)}])
async def test_another_prompt_or_model_is_asked_again(
    caller: Caller, change: dict[str, object]
) -> None:
    caller.ask(meta=replace(META, model=CHOICE))
    caller.ask(meta=replace(META, **{"model": CHOICE, **change}))  # type: ignore[arg-type]
    assert len(caller.asked) == 2


async def test_another_price_is_the_same_question(caller: Caller) -> None:
    caller.ask(meta=replace(META, model=CHOICE))
    caller.ask(meta=replace(META, model=replace(CHOICE, version=2, input_usd_per_mtok=9.0)))
    assert len(caller.asked) == 1


async def test_without_a_pinned_model_the_clients_own_counts(caller: Caller) -> None:
    caller.ask()
    caller.calls = caller.attempt(settings=PaidCallSettings(deployment="another"))
    caller.ask()
    assert len(caller.asked) == 2


async def test_a_price_of_the_model_config_goes_before_the_settings(caller: Caller) -> None:
    caller.ask(usage=replace(USAGE, cost_usd=Decimal("0.01")))
    assert caller.worker.cost == Decimal("0.95")


async def test_an_answer_without_usage_is_saved_without_a_charge(caller: Caller) -> None:
    caller.ask(usage=None)
    assert len(caller.worker.answers) == 1
    assert caller.worker.usage == [] and caller.worker.cost == 0


async def test_an_answer_in_an_older_format_is_asked_again_once(caller: Caller) -> None:
    caller.ask()
    [key] = caller.worker.answers
    caller.worker.answers[key] = replace(caller.worker.answers[key], answer=["older"])
    caller.calls = caller.attempt()
    assert caller.ask() == "yes"
    caller.calls = caller.attempt()
    assert caller.ask() == "yes"
    assert len(caller.asked) == 2 and len(caller.worker.answers) == 1
    assert caller.worker.cost == 2 * COST, "it was paid for twice"


async def test_no_call_starts_once_the_lease_is_not_safe(caller: Caller) -> None:
    """A renewal would succeed, but nothing is paid for in the hope of one."""
    caller.worker.lease.is_safe, caller.worker.lease.regains = False, True
    with pytest.raises(LeaseLost):
        caller.ask()
    assert caller.asked == []


async def test_nothing_is_sent_again_once_the_lease_is_not_safe(caller: Caller) -> None:
    """One call may send several requests, with waits of up to a minute between them."""
    sent: list[bool] = []
    lease = caller.worker.lease

    def send() -> str:
        sent.append(lease.safe())
        raise TimeoutError

    policy = ModelCallPolicy(sleep=lambda _: setattr(lease, "is_safe", False))
    caller.during = lambda: policy.call(send, meta=META)
    with pytest.raises(LeaseLost):
        caller.ask()
    assert sent == [True]


async def test_an_error_of_the_call_is_told_from_one_of_saving(caller: Caller) -> None:
    def fail() -> None:
        raise ConnectionError("Azure")

    caller.during = fail
    with pytest.raises(CallFailed) as failed:
        caller.ask()
    assert isinstance(failed.value.error, ConnectionError)
    assert failed.value.__cause__ is failed.value.error
    assert caller.worker.answers == {}


# --- saving ------------------------------------------------------------------------


async def test_saving_is_tried_again_while_postgres_is_away(caller: Caller) -> None:
    caller.worker.lease.failures = [ConnectionResetError(), ConnectionRefusedError()]
    assert caller.ask() == "yes"
    assert caller.asked == ["q"] and caller.worker.cost == COST


async def test_saving_waits_as_long_as_the_lease_may_still_be_renewed(caller: Caller) -> None:
    """An outage that outlasts the two thirds in which the lease is safe, not the lease."""
    lease = caller.worker.lease
    caller.during = lambda: (setattr(lease, "is_safe", False), setattr(lease, "regains", True))
    lease.failures = [ConnectionRefusedError(), ConnectionRefusedError()]
    assert caller.ask() == "yes"
    assert caller.asked == ["q"] and caller.worker.cost == COST


async def test_a_save_whose_reply_was_lost_is_not_counted_twice(caller: Caller) -> None:
    commit = caller.worker.lease.run

    def commit_and_lose_the_reply(fn: Callable[..., object]) -> object:
        commit(fn)
        caller.worker.lease.run = commit  # type: ignore[method-assign]
        raise ConnectionResetError

    caller.worker.lease.run = commit_and_lose_the_reply  # type: ignore[method-assign]
    assert caller.ask() == "yes"
    assert caller.worker.usage == [caller.step.id] and caller.worker.cost == COST


async def test_an_outage_longer_than_the_lease_loses_the_answer_and_says_so(
    caller: Caller,
) -> None:
    tries: list[int] = []

    def down(fn: object) -> object:
        tries.append(1)
        caller.worker.lease.is_safe = len(tries) < 3
        raise ConnectionRefusedError

    caller.worker.lease.run = down  # type: ignore[method-assign]
    with (structlog.testing.capture_logs() as logs,
          pytest.raises(ConnectionRefusedError)):
        caller.ask()
    assert len(tries) == 4, "once more after the lease stopped being safe"
    [lost] = [line for line in logs if line["event"] == "paid_call.not_saved"]
    assert lost["cost_inr"] == str(COST) and lost["input_tokens"] == 1000


async def test_a_worker_that_lost_the_step_writes_nothing(caller: Caller) -> None:
    """The next attempt may have asked the same already (spec §4.3)."""
    caller.during = lambda: setattr(caller.worker.steps[0], "lease_token", "another worker")
    with structlog.testing.capture_logs() as logs, pytest.raises(LeaseLost):
        caller.ask()
    assert caller.worker.answers == {} and caller.worker.usage == []
    assert caller.worker.cost == 0
    assert "paid_call.not_saved" in [line["event"] for line in logs]


async def test_the_first_answer_saved_is_the_one_used(caller: Caller) -> None:
    """Two threads ask the same: both get one answer, and both charges are counted."""
    def meanwhile() -> None:
        other = Caller(caller.worker)
        other.step, other.answer = caller.step, "first"
        other.calls = other.attempt()
        other.ask()

    caller.during = meanwhile
    assert caller.ask() == "first"
    assert caller.worker.cost == 2 * COST and len(caller.worker.usage) == 2


async def test_the_charge_of_a_second_answer_is_not_counted_twice_either(
    caller: Caller,
) -> None:
    """Another answer was first, and the reply to the commit that says so is lost."""
    commit = caller.worker.lease.run

    def commit_and_lose_the_reply(fn: Callable[..., object]) -> object:
        commit(fn)
        caller.worker.lease.run = commit  # type: ignore[method-assign]
        raise ConnectionResetError

    def meanwhile() -> None:
        other = Caller(caller.worker)
        other.step, other.answer = caller.step, "first"
        other.calls = other.attempt()
        other.ask()
        caller.worker.lease.run = commit_and_lose_the_reply  # type: ignore[method-assign]

    caller.during = meanwhile
    assert caller.ask() == "first"
    assert caller.worker.cost == 2 * COST and len(caller.worker.usage) == 2


async def test_answers_are_not_logged(caller: Caller) -> None:
    caller.answer = "text of the Report"
    caller.worker.lease.failures = [ConnectionResetError()]
    with structlog.testing.capture_logs() as logs:
        caller.ask()
        [key] = caller.worker.answers
        caller.worker.answers[key] = replace(
            caller.worker.answers[key], answer=["text of the Report"])
        caller.calls = caller.attempt()
        caller.ask()
    assert logs and "text of the Report" not in repr(logs)


# --- from saved answers only ---------------------------------------------------------


async def test_a_step_that_may_not_pay_cannot(caller: Caller) -> None:
    caller.ask()
    caller.calls = caller.attempt(may_pay=False)
    assert caller.ask() == "yes"
    with pytest.raises(StepFailure) as refused:
        caller.ask("another")
    assert refused.value.kind is FailureKind.MISSING_INPUT
    assert caller.asked == ["q"]


# --- the last attempt ------------------------------------------------------------------


# These are never tried again in the same way.
ONCE = {"missing_input", "outdated_input", "refused", "interrupted"}


@pytest.mark.parametrize(("earlier", "used_up"), [
    ([], set()), (["unavailable"] * 3, set()), (["unavailable"] * 4, {"unavailable"}),
    (["rate_limited"] * 4, {"rate_limited"}), (["worker_lost"] * 2, {"worker_lost"}),
    (["worker_lost", "timed_out", "resource"] * 2 + ["code_error"], set(FailureKind))])
async def test_the_last_attempt_is_the_one_after_which_this_failure_gets_no_other(
    worker: Worker, earlier: list[str], used_up: set[str]  # noqa: F811
) -> None:
    await worker.request("a")
    for n, kind in enumerate(earlier, start=1):
        worker.steps[-1].status, worker.steps[-1].error_kind = "failed", kind
        await worker.queue_step(run_id="0", doc_id="doc", stage="a", attempt=n + 1)
    kinds = await last_attempt_for(worker, "0", "a", RetryRules())  # type: ignore[arg-type]
    assert set(kinds) - ONCE == used_up - ONCE


def test_the_settings_hold_the_same_prices() -> None:
    values = {name: f.default for name, f in Settings.model_fields.items()}
    assert PaidCallSettings.from_settings(
        SimpleNamespace(**values)) == PaidCallSettings()  # type: ignore[arg-type]
