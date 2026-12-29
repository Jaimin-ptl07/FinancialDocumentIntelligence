"""What the stage-run registry records about one stage's last run (`RunFacts`) and
about each of its completed runs (`CompletedRun`): the pure input of
`DagResolver`'s staleness math. No I/O."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class RunFacts:
    version: int
    input_hash: str
    output_hash: str


@dataclass(frozen=True)
class CompletedRun:
    """One done run. `began_at` is when it read which outputs its dependencies
    held, `finished_at` when it recorded its own (see `lock_document`)."""

    output_hash: str
    artifact_key: str
    began_at: datetime
    finished_at: datetime
