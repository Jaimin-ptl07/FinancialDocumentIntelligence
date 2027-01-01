"""What a step made of many model calls makes of those that fail (E2 spec §6.1)."""

import pytest

from fdi.shared.llm.call import Operation, Prompt
from fdi.shared.llm.paid import CallFailed, CallsFailed, CallTally, DirectCalls
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.shared.llm.usage import UsageAccumulator

META = Prompt("p", 1, "text").meta(Operation.SEMANTIC_CLASSIFY)


TEMPORARY = {"temporary": True, "refused": False}


def test_what_is_refused_is_a_gap_at_once() -> None:
    t = CallTally()
    t.failed("Risks", temporary=False, refused=True)
    assert t.gaps() == ["Risks"]


def test_a_temporary_failure_is_tried_again_and_a_gap_only_at_the_end() -> None:
    error = TimeoutError()
    t = CallTally()
    t.failed("Risks", **TEMPORARY, error=error)
    with pytest.raises(CallsFailed) as raised:
        t.gaps()
    assert raised.value.__cause__ is error
    t = CallTally()
    t.failed("Risks", **TEMPORARY, last=True, error=error)
    assert t.gaps() == ["Risks"]


@pytest.mark.parametrize("order", [(True, False), (False, True)])
def test_one_that_has_another_attempt_decides(order: tuple[bool, bool]) -> None:
    """The step must end in the kind of failure that is tried again."""
    t, errors = CallTally(), {True: TimeoutError("last"), False: TimeoutError("not last")}
    for last in order:
        t.failed("Risks", **TEMPORARY, last=last, error=errors[last])
    with pytest.raises(CallsFailed) as raised:
        t.gaps()
    assert raised.value.__cause__ is errors[False] and t.cause is errors[False]


@pytest.mark.parametrize("final", [False, True])
def test_three_temporary_failures_in_a_row_are_an_outage(final: bool) -> None:
    t, error = CallTally(), TimeoutError()
    t.failed("1", **TEMPORARY, last=final)
    t.failed("2", **TEMPORARY, last=final)
    with pytest.raises(CallsFailed) as raised:
        t.failed("3", **TEMPORARY, last=final, error=error)
    assert raised.value.__cause__ is error


def test_an_outage_is_of_the_kind_that_has_another_attempt() -> None:
    """Two timeouts, and then a 429 in the last attempt for those: it is tried again."""
    t, timeout = CallTally(), TimeoutError()
    t.failed("1", **TEMPORARY)
    t.failed("2", **TEMPORARY, error=timeout)
    with pytest.raises(CallsFailed) as raised:
        t.failed("3", **TEMPORARY, last=True, error=ConnectionError("429"))
    assert raised.value.__cause__ is timeout


def test_it_says_whether_the_service_answered_after_the_last_failure() -> None:
    t = CallTally()
    assert not t.in_doubt
    t.failed("1", **TEMPORARY)
    assert t.in_doubt
    t.succeeded()
    assert not t.in_doubt
    t.failed("2", **TEMPORARY)
    t.failed("3", temporary=False, refused=True)
    assert not t.in_doubt, "a refusal is an answer"
    t.failed("4", **TEMPORARY, of_service=False)
    assert not t.in_doubt, "the worker lacked memory, say"


@pytest.mark.parametrize("works_again", ["answer", "refusal"])
def test_any_reply_shows_that_the_service_works(works_again: str) -> None:
    t = CallTally()
    for n in range(6):
        t.failed(str(n), **TEMPORARY, last=True)
        if works_again == "answer":
            t.succeeded()
        else:
            t.failed("no", temporary=False, refused=True)
    assert len([gap for gap in t.gaps() if gap != "no"]) == 6


def test_the_cause_given_is_the_one_that_can_pass() -> None:
    t, passing = CallTally(), TimeoutError()
    t.failed("1", **TEMPORARY, error=passing)
    t.failed("2", temporary=False, refused=True, error=ValueError())
    assert t.cause is passing and t.count == 2


def test_direct_calls_record_their_usage_and_save_nothing() -> None:
    usage = UsageAccumulator()
    calls, spent = DirectCalls(usage), LlmCallUsage("m", 1, 1, 1)

    def ask(fn: object, of: object = spent) -> object:
        return calls.call(source="semantic_classify", request={}, meta=META,
                          fn=fn, usage_of=lambda _: of,  # type: ignore
                          dump=lambda a: a, load=lambda a: a)

    assert calls.is_last_attempt("unavailable"), "nothing tries again"
    assert ask(lambda: "yes") == "yes" and ask(lambda: "yes", None) == "yes"
    assert [call.usage for call in usage.llm_calls] == [spent]
    with pytest.raises(CallFailed) as failed:
        ask(lambda: 1 / 0)
    assert isinstance(failed.value.error, ZeroDivisionError)
