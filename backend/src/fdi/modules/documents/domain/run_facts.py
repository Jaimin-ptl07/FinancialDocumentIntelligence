"""What the stage-run registry records about one stage's last run (`RunFacts`) and
about each of its completed runs (`CompletedRun`): the pure input of
`DagResolver`'s staleness math. No I/O."""

from collections.abc import Mapping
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
    held, `finished_at` when it recorded its own (see `lock_document`). `gaps`: what it
    said is missing. `run_id`: the Processing run it belongs to, if any."""

    output_hash: str
    artifact_key: str
    began_at: datetime
    finished_at: datetime
    gaps: Mapping[str, object] | None = None
    input_hash: str = ""
    stage_version: int = 0
    run_id: str | None = None
