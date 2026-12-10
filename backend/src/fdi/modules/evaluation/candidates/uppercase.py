"""UppercaseCandidate: a trivial candidate that uppercases input."""

from fdi.modules.evaluation.domain.types import Dataset, EvalCase


class UppercaseCandidate:
    name = "uppercase"
    version = 1

    def predict(self, given: object) -> object:
        return str(given).upper()


def toy_dataset() -> Dataset:
    """Small fixed dataset for testing and seeding."""
    return Dataset(
        name="toy",
        version=1,
        cases=(
            EvalCase("c1", "hello", "HELLO"),
            EvalCase("c2", "world", "WORLD"),
        ),
    )
