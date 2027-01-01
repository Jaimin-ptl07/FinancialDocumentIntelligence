"""What a step made of many model calls makes of those that fail (E2 spec §6.1)."""

import pytest

from fdi.shared.llm.call import Operation, Prompt
from fdi.shared.llm.paid import CallFailed, CallsFailed, CallTally, DirectCalls
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.shared.llm.usage import UsageAccumulator

META = Prompt("p", 1, "text").meta(Operation.SEMANTIC_CLASSIFY)


def tally(*, final: bool) -> CallTally:
    return CallTally(final_attempt=final)


def test_what_is_refused_is_a_gap_at_once() -> None:
    t = tally(final=False)
    t.failed("Risks", temporary=False, refused=True)
    assert t.gaps() == ["Risks"]


def test_a_temporary_failure_is_tried_again_and_a_gap_only_at_the_end() -> None:
    error = TimeoutError()
    t = tally(final=False)
    t.failed("Risks", temporary=True, refused=False, error=error)
    with pytest.raises(CallsFailed) as raised:
        t.gaps()
    assert raised.value.__cause__ is error
    t = tally(final=True)
    t.failed("Risks", temporary=True, refused=False, error=error)
    assert t.gaps() == ["Risks"]


@pytest.mark.parametrize("final", [False, True])
def test_three_temporary_failures_in_a_row_are_an_outage(final: bool) -> None:
    t, error = tally(final=final), TimeoutError()
    t.failed("1", temporary=True, refused=False)
    t.failed("2", temporary=True, refused=False)
    with pytest.raises(CallsFailed) as raised:
        t.failed("3", temporary=True, refused=False, error=error)
    assert raised.value.__cause__ is error


@pytest.mark.parametrize("works_again", ["answer", "refusal"])
def test_any_reply_shows_that_the_service_works(works_again: str) -> None:
    t = tally(final=True)
    for n in range(6):
        t.failed(str(n), temporary=True, refused=False)
        if works_again == "answer":
            t.succeeded()
        else:
            t.failed("no", temporary=False, refused=True)
    assert len([gap for gap in t.gaps() if gap != "no"]) == 6


def test_the_cause_given_is_the_one_that_can_pass() -> None:
    t, passing = tally(final=False), TimeoutError()
    t.failed("1", temporary=True, refused=False, error=passing)
    t.failed("2", temporary=False, refused=True, error=ValueError())
    assert t.cause is passing and t.count == 2


def test_direct_calls_record_their_usage_and_save_nothing() -> None:
    usage = UsageAccumulator()
    calls, spent = DirectCalls(usage), LlmCallUsage("m", 1, 1, 1)

    def ask(fn: object, of: object = spent) -> object:
        return calls.call(source="semantic_classify", request={}, meta=META,
                          fn=fn, usage_of=lambda _: of,  # type: ignore
                          dump=lambda a: a, load=lambda a: a)

    assert calls.final_attempt, "nothing tries again"
    assert ask(lambda: "yes") == "yes" and ask(lambda: "yes", None) == "yes"
    assert [call.usage for call in usage.llm_calls] == [spent]
    with pytest.raises(CallFailed) as failed:
        ask(lambda: 1 / 0)
    assert isinstance(failed.value.error, ZeroDivisionError)
