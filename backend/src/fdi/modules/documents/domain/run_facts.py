"""What the stage-run registry records about one stage's last run (`RunFacts`): the
pure input of `DagResolver`'s staleness math. No I/O."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RunFacts:
    version: int
    input_hash: str
    output_hash: str
