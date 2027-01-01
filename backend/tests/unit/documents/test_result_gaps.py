"""What the last step of search and of the figures says when it stored nothing: a Report is
of use only if one of them did store something (E2 spec §9)."""

import pytest

from fdi.modules.documents.pipeline.effects import stage_gaps
from fdi.modules.facts.service import AWAITING_CONFIRMATION
from fdi.modules.facts.stages.facts import FactsStage
from fdi.modules.retrieval.stages.index import IndexStage


@pytest.mark.parametrize(("body", "gaps"), [
    ({"upserted": 3}, None),
    ({"upserted": 0}, {"nothing_to_search": True}),
    ({"upserted": 0, "skipped": "vector_store not configured"}, {"nothing_to_search": True}),
])
def test_a_report_without_search_entries_says_so(body: object, gaps: object) -> None:
    assert stage_gaps(IndexStage(), body) == gaps


@pytest.mark.parametrize(("body", "gaps"), [
    ({"status": "projected", "reason": "", "observations": 4}, None),
    ({"status": "unchanged", "reason": "", "observations": 4}, None),
    ({"status": "projected", "reason": "", "observations": 0}, {"no_figures": True}),
    ({"status": "skipped", "reason": "no Fiscal year", "observations": 0}, {"no_figures": True}),
    ({"status": "skipped", "reason": AWAITING_CONFIRMATION, "observations": 0},
     {"awaiting_confirmation": True}),
])
def test_a_report_without_figures_says_so(body: object, gaps: object) -> None:
    assert stage_gaps(FactsStage(), body) == gaps
