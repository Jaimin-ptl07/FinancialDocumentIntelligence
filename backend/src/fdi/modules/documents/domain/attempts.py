"""Which attempts at a step count against its limits (E2 spec §5.1). Pure."""

from collections.abc import Iterable
from typing import Protocol


class Attempt(Protocol):
    @property
    def attempt(self) -> int: ...


def counted[A: Attempt](newest_first: Iterable[A]) -> list[A]:
    """Of a step's attempts in one Processing run: those since it was last queued for another
    reason than a failure, oldest first. One that an outage ended was made again under its
    own number, and only the last of each number counts."""
    series: list[A] = []
    for row in newest_first:
        series.append(row)
        if row.attempt <= 1:
            break
    return list({row.attempt: row for row in reversed(series)}.values())
