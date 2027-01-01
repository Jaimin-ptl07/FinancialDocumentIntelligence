"""Where the result of a step with saved answers is stored, and when a Retry makes another
one from the same inputs to fill its gaps (E2 spec §6.1). Pure.

The fuller result has a key of its own: the earlier one is neither reused nor overwritten.
From then on it is the result for these inputs, also when the Report is reprocessed. The
input hash recorded with both is the same, for both are made from the same inputs."""

from collections.abc import Collection, Mapping, Sequence
from typing import Final

from fdi.modules.documents.domain.keys import artifact_key, derived_input_hash
from fdi.modules.documents.domain.run_facts import CompletedRun
from fdi.modules.documents.pipeline.resolver import RunHistory

# In a result's gaps: how many of them were answered, with something that is no answer.
INVALID_ANSWERS: Final = "invalid_answers"


def can_be_filled(gaps: Mapping[str, object] | None) -> bool:
    """Whether a Retry asks only for what is missing. Not for a result from before answers
    were saved, which cannot name its gaps: all of it would be paid for again. Nor where
    every gap has a saved answer that is of no use, which would only be read again."""
    if not gaps or "unnamed" in gaps:
        return False
    named = sum(len(items) for items in gaps.values() if isinstance(items, list))
    invalid = gaps.get(INVALID_ANSWERS, 0)
    return not isinstance(invalid, int) or named > invalid


def kept_result(
    history: RunHistory, stage: str, deps: Collection[str], *, version: int, input_hash: str
) -> CompletedRun | None:
    """The result a Batch leaves as it is, gaps and all: made from the same inputs as now, but
    by another prompt, model or version. Saved answers belong to those, so filling its gaps
    would pay for all of it again. None if there is no such result, or an earlier one was
    made from exactly what is current: that one is used again (`result_key`).

    `input_hash` covers inputs and prompt alike. Which of them differs is told from the
    results the dependencies held when this one was begun."""
    if not (runs := history.get(stage)):
        return None
    if any((r.stage_version, r.input_hash) == (version, input_hash) for r in runs):
        return None
    latest = runs[-1]

    def unchanged(dep: str) -> bool:
        then = [r for r in history.get(dep, ()) if r.finished_at <= latest.began_at]
        return bool(then) and then[-1].output_hash == history[dep][-1].output_hash

    return latest if all(map(unchanged, deps)) else None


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
