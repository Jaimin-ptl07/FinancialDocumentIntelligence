"""Finding a taxonomy Concept by what an analyst would call it (L7 live run,
2026-12-07: the Research agent invented tags such as `RFOGRS_total_income`
and `BASICEPS` because nothing let it look one up)."""

import pytest

from fdi.modules.facts.domain.concept_search import search_concepts
from fdi.modules.facts.domain.financial_facts import Concept, PeriodKind

_NAMES = {
    "RFOGRS": ("Gross Revenue from Operations", "Profit and Loss"),
    "RFONET": ("Net Revenue From Operations (1 minus 2)", "Profit and Loss"),
    "TOTOTIN": ("Other income", "Profit and Loss"),
    "NONOI": ("Non Operating Income", "Profit and Loss"),
    "TOTRNOTINR": ("Total Rev. from operation and Other Income", "Profit and Loss"),
    "PBTR": ("Profit (loss) before tax", "Profit and Loss"),
    "PATR": ("Profit (loss) After Tax", "Profit and Loss"),
    "EPSB": ("Basic earnings per share", "Profit and Loss"),
    "EPSD": ("Diluted earnings per share", "Profit and Loss"),
    "TOTBOR": ("Total Borrowings", "Liabilities"),
    "BOR": ("Borrowings", "Liabilities"),
    "IRA": ("Income received in advance", "Liabilities"),
    "CFPBT": ("Profit before tax", "Cash Flow"),
}
CONCEPTS = {
    tag: Concept(tag, name, statement, PeriodKind.DURATION)
    for tag, (name, statement) in _NAMES.items()
}


def tags(query: str, limit: int = 3) -> list[str]:
    return [c.tag for c in search_concepts(query, CONCEPTS, limit=limit)]


@pytest.mark.parametrize(("query", "expected"), [
    ("total income", "TOTRNOTINR"),
    ("Total revenue from operations and other income", "TOTRNOTINR"),
    ("basic EPS", "EPSB"),
    ("basic earnings per share", "EPSB"),
    ("diluted eps", "EPSD"),
    ("revenue from operations", "RFOGRS"),
    ("profit after tax", "PATR"),
    ("net profit", "PATR"),
    ("PAT", "PATR"),
    ("total borrowings", "TOTBOR"),
])
def test_an_analyst_s_name_finds_the_concept_first(query: str, expected: str) -> None:
    assert tags(query)[0] == expected


def test_an_exact_tag_comes_first_whatever_its_case() -> None:
    assert tags("PATR")[0] == "PATR"
    assert tags("epsb")[0] == "EPSB"


@pytest.mark.parametrize(("invented", "expected"), [
    ("RFOGRS_total_income", "TOTRNOTINR"),
    ("RFOGRS_total_income", "RFOGRS"),
    ("BASICEPS", "EPSB"),
    ("Total_Income", "TOTRNOTINR"),
])
def test_an_invented_tag_is_matched_to_the_concepts_it_meant(invented: str, expected: str) -> None:
    assert expected in tags(invented, limit=5)


def test_results_are_bounded_deterministic_and_never_unrelated() -> None:
    assert len(tags("income", limit=2)) == 2
    assert tags("income", limit=5) == tags("income", limit=5)
    assert tags("goodwill impairment") == []
    assert tags("") == []
    assert tags("of the and") == []
