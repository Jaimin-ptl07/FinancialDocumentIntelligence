"""Which services a step that ended, or still works, has shown to be there."""

from types import SimpleNamespace

import pytest

from fdi.modules.documents.pipeline.failures import BreakerRules, Service
from fdi.modules.documents.pipeline.run import BodyUsage, StageOutput
from fdi.modules.documents.services.outages import ServiceUse
from tests.unit.documents.conftest import Health


async def _trying(health: Health, service: Service) -> None:
    health.open(service, test_in=0)
    await health.take_test(service, "step")


async def test_the_pages_of_an_ocr_close_it(health: Health) -> None:
    await _trying(health, Service.AZURE_OCR)
    usage = BodyUsage()
    use = ServiceUse("step", "ocr", usage, BreakerRules())
    await use.report(SimpleNamespace())  # type: ignore[arg-type]
    assert health.state(Service.AZURE_OCR) == "testing"
    usage.ocr_pages = 3
    await use.report(SimpleNamespace())  # type: ignore[arg-type]
    assert health.state(Service.AZURE_OCR) == "closed"


@pytest.mark.parametrize(("gaps", "state"), [(None, "closed"), ({"vectors": 3}, "open")])
async def test_an_index_with_gaps_does_not_close_the_vector_store(
    health: Health, gaps: dict[str, object] | None, state: str
) -> None:
    await _trying(health, Service.VECTOR_STORE)
    use = ServiceUse("step", "index", BodyUsage(), BreakerRules())
    await use.report_end(SimpleNamespace(), StageOutput("h", gaps))  # type: ignore[arg-type]
    assert health.state(Service.VECTOR_STORE) == state
