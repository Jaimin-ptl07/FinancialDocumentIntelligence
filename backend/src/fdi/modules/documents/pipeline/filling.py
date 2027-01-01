"""Where the result of a step with saved answers is stored, and when a Retry makes another
one from the same inputs to fill its gaps (E2 spec §6.1). Pure.

The fuller result has a key of its own: the earlier one is neither reused nor overwritten.
From then on it is the result for these inputs, also when the Report is reprocessed. The
input hash recorded with both is the same, for both are made from the same inputs."""

from collections.abc import Mapping, Sequence

from fdi.modules.documents.domain.keys import artifact_key, derived_input_hash
from fdi.modules.documents.domain.run_facts import CompletedRun


def can_be_filled(gaps: Mapping[str, object] | None) -> bool:
    """Whether a Retry asks only for what is missing. Not for a result from before answers
    were saved, which cannot name its gaps: all of it would be paid for again."""
    return bool(gaps) and "unnamed" not in (gaps or {})


def result_key(
    doc_id: str, stage: str, version: int, input_hash: str, runs: Sequence[CompletedRun], *,
    retry_run: str | None,
) -> str:
    """`runs`: every completed run of the stage, oldest first. `retry_run`: the Processing
    run this is for, if that is a Retry. It fills a result once: made again in the same run,
    the step finds what it stored."""
    made = [r for r in runs if (r.stage_version, r.input_hash) == (version, input_hash)]
    if not made:
        return artifact_key(doc_id, stage, version, input_hash)
    latest = made[-1]
    if retry_run is None or latest.run_id == retry_run or not can_be_filled(latest.gaps):
        return latest.artifact_key
    return artifact_key(doc_id, stage, version,
                        derived_input_hash([input_hash, f"fill:{len(runs)}"]))
