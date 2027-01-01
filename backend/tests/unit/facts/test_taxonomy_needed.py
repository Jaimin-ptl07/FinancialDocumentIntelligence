"""The steps that make figures need the taxonomy. Without it they would end well, with no
figures, and nobody would be told to try again."""

import pytest

from fdi.modules.documents import FailureKind, StageContext, StepFailure
from fdi.modules.facts import FogMappingStage, FogReasonStage


async def artifact(doc_id: str, stage: str) -> object:
    return {"bases": {}}


@pytest.mark.parametrize("stage", [FogMappingStage(), FogReasonStage()])
@pytest.mark.parametrize("services", [{}, {"schema": None}, {"schema": {}}])
async def test_a_step_fails_without_the_taxonomy(stage, services) -> None:  # type: ignore[no-untyped-def]
    ctx = StageContext(doc_id="d", read_artifact=artifact, services=services)
    with pytest.raises(StepFailure, match="taxonomy") as failed:
        await stage.run(ctx)
    assert failed.value.kind is FailureKind.UNAVAILABLE
