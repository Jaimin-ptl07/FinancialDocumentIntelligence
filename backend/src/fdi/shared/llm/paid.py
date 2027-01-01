"""Model calls that cost money, for a step that makes many of them (E2 spec §6.1): how it
makes one (`PaidCaller`), and what it makes of those that fail (`CallTally`).

Pure. The caller that saves every answer is `documents.services.paid_calls.PaidCalls`."""

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Final, Protocol

from fdi.shared.llm.call import CallMeta
from fdi.shared.llm.pricing import LlmCallUsage
from fdi.shared.llm.usage import UsageAccumulator

# So many temporary failures in a row look like an outage, not trouble with single items.
OUTAGE_AFTER: Final = 3


class CallFailed(Exception):
    """The call itself failed, with `error`. Anything else that `PaidCaller.call` raises
    is no fault of the item that was asked about, and ends the step."""

    def __init__(self, error: Exception) -> None:
        super().__init__(type(error).__name__)
        self.error = error


class CallsFailed(Exception):
    """Calls failed that are worth trying again later."""


class StepYield(Exception):
    """The step gives its place back after the call it was in, and is no failure.
    `reason`: "paused" or "spending_limit". `needs_inr`: what the call was expected to cost,
    if that was known."""

    def __init__(self, reason: str, *, needs_inr: Decimal | None = None) -> None:
        super().__init__(reason)
        self.reason, self.needs_inr = reason, needs_inr


class PaidCaller(Protocol):
    def is_last_attempt(self, kind: str) -> bool:
        """Whether no other attempt follows if this one ends in a failure of `kind`."""
        ...

    def call[T](
        self, *, source: str, request: Mapping[str, object], meta: CallMeta,
        fn: Callable[[], T], usage_of: Callable[[T], LlmCallUsage | None],
        dump: Callable[[T], object], load: Callable[[object], T],
    ) -> T:
        """The answer to `request`: a saved one, or that of `fn`, which is then recorded
        with its usage. Raises `CallFailed` from an error of `fn`.

        `request` is everything besides `meta` that the answer depends on. `dump` turns an
        answer into JSON, and `load` turns that back, or raises if it cannot be used."""
        ...

    @property
    def tells_outages(self) -> bool:
        """Whether a step should find out (`sign_of_life`) if the service is away, when a
        call failed and nothing was answered after it. Then it is waited for."""
        ...

    def sign_of_life[T](
        self, *, source: str, meta: CallMeta, fn: Callable[[], T],
        usage_of: Callable[[T], LlmCallUsage | None],
    ) -> None:
        """Make a call only to see that it is answered: it is recorded with its usage, and
        its answer is not kept. Raises `CallFailed` from an error of `fn`."""
        ...


class DirectCalls:
    """Calls without a database: nothing is saved, and the usage goes to `usage`."""

    def __init__(self, usage: UsageAccumulator) -> None:
        self._usage = usage

    def is_last_attempt(self, kind: str) -> bool:
        return True

    def call[T](
        self, *, source: str, request: Mapping[str, object], meta: CallMeta,
        fn: Callable[[], T], usage_of: Callable[[T], LlmCallUsage | None],
        dump: Callable[[T], object], load: Callable[[object], T],
    ) -> T:
        return self._make(source, meta, fn, usage_of)

    @property
    def tells_outages(self) -> bool:
        return False

    def sign_of_life[T](
        self, *, source: str, meta: CallMeta, fn: Callable[[], T],
        usage_of: Callable[[T], LlmCallUsage | None],
    ) -> None:
        self._make(source, meta, fn, usage_of)

    def _make[T](
        self, source: str, meta: CallMeta, fn: Callable[[], T],
        usage_of: Callable[[T], LlmCallUsage | None],
    ) -> T:
        result = attempt_call(fn)
        usage = usage_of(result)
        if usage is not None:
            self._usage.record_llm(source, usage, meta=meta)
        return result


def attempt_call[T](fn: Callable[[], T], *, passing: tuple[type[Exception], ...] = ()) -> T:
    """Run `fn`; its errors become `CallFailed`, but for those `passing` through."""
    try:
        return fn()
    except passing:
        raise
    except Exception as exc:
        raise CallFailed(exc) from exc


class CallTally[Item]:
    """Which items of a step failed, and whether it can end without them.

    What the service refuses stays refused: it is a gap. What fails for now is tried again
    in the next attempt, and is a gap only if none follows. An outage never is: the caller
    settles it if the tally is `in_doubt`."""

    def __init__(self) -> None:
        self._failed: list[Item] = []
        self._in_a_row = 0
        self._in_doubt = False
        self._try_again = False
        self._error: BaseException | None = None
        self._temporary_error: BaseException | None = None

    def failed(self, item: Item, *, temporary: bool, refused: bool, last: bool = False,
               of_service: bool = True, error: BaseException | None = None) -> None:
        """Raises `CallsFailed` from `error` after `OUTAGE_AFTER` temporary failures with
        no reply in between. Neither `temporary` nor `refused`: it is not known why.
        `of_service`: a temporary failure may be the service's, and not only the worker's.
        `last`: no other attempt follows a temporary failure of this kind."""
        self._failed.append(item)
        self._error = error
        if temporary:
            if not last or not self._try_again:  # one that is tried again says the kind
                self._temporary_error = error
            self._try_again = self._try_again or not last
            self._in_a_row += 1
            self._in_doubt = self._in_doubt or of_service
            if self._in_a_row >= OUTAGE_AFTER:
                raise CallsFailed(
                    f"{self._in_a_row} calls in a row failed") from self._temporary_error
        elif refused:
            self.succeeded()

    def succeeded(self) -> None:
        """The service answered. Not for a saved answer, which says nothing about it."""
        self._in_a_row, self._in_doubt = 0, False

    @property
    def in_doubt(self) -> bool:
        """Nothing was answered after a temporary failure `of_service`: the item may be at
        fault or the service."""
        return self._in_doubt

    @property
    def count(self) -> int:
        return len(self._failed)

    @property
    def cause(self) -> BaseException | None:
        """The error that says how the step failed: one that can pass, if there was any."""
        return self._temporary_error or self._error

    def gaps(self) -> list[Item]:
        """The items the result is missing. Raises `CallsFailed` if some are to be tried
        again."""
        if self._try_again:
            raise CallsFailed(
                f"{self.count} calls failed, of which some can be tried again"
            ) from self._temporary_error
        return list(self._failed)
