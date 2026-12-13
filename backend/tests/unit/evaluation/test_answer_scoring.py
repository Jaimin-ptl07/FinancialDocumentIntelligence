"""`score_run` is the only seam: every test states a benchmark item, what the
answering endpoint said, and what the score must be -- never how it is
computed. Expected values are worked by hand from the printed figures."""

import pytest

from fdi.modules.evaluation.domain.answer_scoring import (
    Citation,
    EndpointAnswer,
    ItemScore,
    score_run,
)
from fdi.modules.evaluation.domain.benchmark import Benchmark, parse_benchmark


def _bench(*values: tuple[float, str, float], kind: str = "fact_lookup", item_id: str = "q1"):
    return parse_benchmark({
        "version": "v-test",
        "items": [{
            "id": item_id,
            "kind": kind,
            "question": "What was revenue?",
            "gold": {
                "answerable": True,
                "values": [{"value": v, "unit": u, "tolerance": t} for v, u, t in values],
            },
        }],
    })


def _status(answer: str | None, *values: tuple[float, str, float], error: str | None = None):
    report = score_run(_bench(*values), [EndpointAnswer(item_id="q1", answer=answer, error=error)])
    return report.items[0].status


def test_the_printed_figure_scores_correct() -> None:
    assert _status("Revenue was 255324.", (255324.0, "INR crore", 0.5)) == "correct"


def test_a_different_figure_scores_wrong() -> None:
    assert _status("Revenue was 255,000.", (255324.0, "INR crore", 0.5)) == "wrong"


_REVENUE = (271423.0, "INR crore", 0.5)


def test_indian_grouping_with_rupee_sign_and_crore_scores_correct() -> None:
    assert _status("Revenue was ₹2,71,423 crore.", _REVENUE) == "correct"


def test_inr_prefix_and_cr_abbreviation_score_correct() -> None:
    assert _status("Revenue: INR 2,71,423 Cr", _REVENUE) == "correct"


def test_lakh_crore_rescaled_to_the_gold_unit_scores_correct() -> None:
    """2.71 lakh crore = 271,000 crore: the answer's own rounding (to 0.01
    lakh crore) covers the 423 crore gap."""
    assert _status("Revenue was ₹2.71 lakh crore.", _REVENUE) == "correct"


def test_a_two_significant_figure_rounding_is_too_coarse() -> None:
    """2.7 lakh crore is also 271,423 rounded -- but to two figures, which
    states almost nothing. It must not pass unless the item allows it."""
    assert _status("Revenue was ₹2.7 lakh crore.", _REVENUE) == "wrong"
    assert _status(
        "Revenue was ₹2.7 lakh crore.", (271423.0, "INR crore", 1500.0)
    ) == "correct"


def test_the_same_figure_in_the_wrong_scale_scores_wrong() -> None:
    """2,71,423 lakh is 2,714.23 crore: a x100 unit slip is a wrong answer."""
    assert _status("Revenue was ₹2,71,423 lakh.", _REVENUE) == "wrong"


def test_a_crore_figure_matches_a_lakh_gold() -> None:
    """REMC prints in lakh. 140.4691 crore = 14,046.91 lakh."""
    assert _status("Total income was ₹140.4691 crore.", (14046.91, "INR lakh", 0.005)) == "correct"


def test_a_bare_figure_is_read_in_the_gold_unit() -> None:
    assert _status("Basic EPS was ₹7.55.", (7.55, "INR", 0.005)) == "correct"


_REMC_CT = (-2681.75, "INR lakh", 0.005)


def test_brackets_are_a_negative_figure() -> None:
    assert _status("Current tax: ₹(2,681.75) lakh.", _REMC_CT) == "correct"
    assert _status("Current tax: (2,681.75)", _REMC_CT) == "correct"


def test_an_unsigned_figure_matches_on_magnitude() -> None:
    assert _status("Current tax was ₹2,681.75 lakh.", _REMC_CT) == "correct"


def test_an_explicitly_signed_figure_must_match_the_sign() -> None:
    assert _status("Current tax was (16,388) crore.", (16388.0, "INR crore", 0.5)) == "wrong"
    assert _status("Current tax was -16,388 crore.", (16388.0, "INR crore", 0.5)) == "wrong"


def test_a_fiscal_year_range_is_not_read_as_a_negative_figure() -> None:
    assert _status("In FY2025-26 the loss was 26.", (-26.0, "INR crore", 0.5)) == "correct"
    assert _status("In FY2025-26 nothing was reported.", (-26.0, "INR crore", 0.5)) == "wrong"


def test_only_the_headline_figure_is_the_answer_not_a_prior_year_comparison() -> None:
    """Reading the wrong column is /ask's known failure mode: a figure that
    appears only as the comparison must not score."""
    gold = (48553.0, "INR crore", 0.5)
    assert _status("PAT was ₹45,000 crore, up from ₹48,553 crore in FY2024-25.", gold) == "wrong"
    assert _status("PAT was ₹48,553 crore, up from ₹45,000 crore.", gold) == "correct"


def test_page_note_and_year_references_are_not_figures() -> None:
    assert _status(
        "See page 362: other equity was ₹400 crore.", (362.0, "INR crore", 0.5)
    ) == "wrong"
    assert _status("Per Note 4, current tax was ₹16,388 crore.", (4.0, "INR crore", 0.5)) == "wrong"
    assert _status("Inventories (p. 29) were ₹31 crore.", (29.0, "INR crore", 0.5)) == "wrong"
    assert _status(
        "For the year ended 31 March 2026, PAT was ₹48,553 crore.", (48553.0, "INR crore", 0.5)
    ) == "correct"


def test_an_en_dash_year_range_is_not_a_figure() -> None:
    assert _status("In FY2025–26 nothing was reported.", (26.0, "INR crore", 0.5)) == "wrong"


def test_a_percentage_is_not_an_amount() -> None:
    assert _status("EPS rose 13.4% to ₹150.10.", (13.4, "INR", 0.05)) == "wrong"
    assert _status("EPS rose 13.4 per cent to ₹150.10.", (150.1, "INR", 0.005)) == "correct"


def test_a_minus_before_the_currency_sign_is_kept() -> None:
    assert _status("Deferred tax was -₹450.34 lakh.", (450.34, "INR lakh", 0.005)) == "wrong"
    assert _status("Deferred tax was -₹450.34 lakh.", (-450.34, "INR lakh", 0.005)) == "correct"


def test_tolerance_is_inclusive_at_its_edge() -> None:
    assert _status("EPS was 7.555", (7.55, "INR", 0.005)) == "correct"
    assert _status("EPS was 7.556", (7.55, "INR", 0.005)) == "wrong"


def test_a_multi_value_item_needs_every_value() -> None:
    both = ((7.55, "INR", 0.005), (7.54, "INR", 0.005))
    assert _status("Basic 7.55, diluted 7.54.", *both) == "correct"
    assert _status("Basic and diluted were both 7.55.", *both) == "wrong"


def test_a_failed_observation_is_scored_failed_with_its_reason() -> None:
    report = score_run(
        _bench(_REVENUE),
        [EndpointAnswer(item_id="q1", answer=None, error="timed out after 300s")],
    )
    assert report.items[0].status == "failed"
    assert report.items[0].reason == "timed out after 300s"


def test_items_never_run_are_not_scored() -> None:
    report = score_run(_bench(_REVENUE), [])
    assert report.items == ()
    assert report.overall.run == 0


def test_aggregation_counts_per_kind_and_overall() -> None:
    bench = parse_benchmark({
        "version": "v-test",
        "items": [
            {"id": f"q{i}", "kind": "fact_lookup", "question": "?",
             "gold": {"answerable": True,
                      "values": [{"value": 10.0, "unit": "INR crore", "tolerance": 0.5}]}}
            for i in range(4)
        ],
    })
    report = score_run(bench, [
        EndpointAnswer(item_id="q0", answer="10"),
        EndpointAnswer(item_id="q1", answer="10 crore"),
        EndpointAnswer(item_id="q2", answer="11"),
        EndpointAnswer(item_id="q3", answer=None, error="HTTP 500"),
    ])
    kind = report.by_kind["fact_lookup"]
    assert (kind.run, kind.correct, kind.wrong, kind.failed) == (4, 2, 1, 1)
    assert kind.accuracy == 0.5
    assert report.overall == kind
    assert report.benchmark_size == 4


# --------------------------------------------------------------------------
# Citations and task completion: a correct number is not enough (§16.2).
# --------------------------------------------------------------------------


def _cited_bench(*values: tuple[float, str, float]) -> Benchmark:
    """One item whose gold answer is printed on tcs-2025-26 page 362."""
    return parse_benchmark({
        "version": "v-test",
        "items": [{
            "id": "q1",
            "kind": "fact_lookup",
            "question": "What was revenue?",
            "gold": {
                "answerable": True,
                "values": [{"value": v, "unit": u, "tolerance": t} for v, u, t in values],
                "evidence": [{"doc_key": "tcs-2025-26", "page": 362}],
            },
        }],
    })


def _cited(
    answer: str | None,
    *citations: Citation,
    values: tuple[tuple[float, str, float], ...] = (_REVENUE,),
) -> ItemScore:
    report = score_run(
        _cited_bench(*values),
        [EndpointAnswer(item_id="q1", answer=answer, citations=citations)],
    )
    return report.items[0]


_GOLD_PAGE = Citation(doc_key="tcs-2025-26", page=362)


def test_a_correct_answer_citing_the_gold_page_is_completed() -> None:
    item = _cited("Revenue was ₹2,71,423 crore.", _GOLD_PAGE)
    assert item.status == "correct"
    assert item.completed


def test_a_correct_answer_citing_the_wrong_page_is_not_completed() -> None:
    item = _cited("Revenue was ₹2,71,423 crore.", Citation(doc_key="tcs-2025-26", page=361))
    assert item.status == "correct"
    assert not item.completed


def test_the_gold_page_of_another_report_is_not_a_valid_citation() -> None:
    item = _cited("Revenue was ₹2,71,423 crore.", Citation(doc_key="ril-2025-26", page=362))
    assert not item.completed


def test_a_correct_answer_with_no_citation_is_not_completed() -> None:
    item = _cited("Revenue was ₹2,71,423 crore.")
    assert item.status == "correct"
    assert not item.completed


def test_a_wrong_answer_citing_the_gold_page_is_not_completed() -> None:
    item = _cited("Revenue was ₹2,55,324 crore.", _GOLD_PAGE)
    assert item.status == "wrong"
    assert not item.completed


def test_a_multi_value_item_completes_only_with_every_value() -> None:
    both = ((7.55, "INR", 0.005), (7.54, "INR", 0.005))
    assert _cited("Basic 7.55, diluted 7.54.", _GOLD_PAGE, values=both).completed
    assert not _cited("Basic and diluted were both 7.55.", _GOLD_PAGE, values=both).completed


def test_citation_validity_is_the_share_of_an_items_citations_on_a_gold_page() -> None:
    item = _cited(
        "Revenue was ₹2,71,423 crore.",
        _GOLD_PAGE, Citation(doc_key="tcs-2025-26", page=12),
        Citation(doc_key=None, page=None, doc_id="d-1"), _GOLD_PAGE,
    )
    assert (item.citations, item.valid_citations) == (4, 2)
    assert item.citation_validity == 0.5
    assert item.supported


def test_an_item_with_no_valid_citation_is_unsupported() -> None:
    uncited = _cited("Revenue was ₹2,71,423 crore.")
    assert (uncited.citations, uncited.valid_citations, uncited.supported) == (0, 0, False)
    assert uncited.citation_validity == 0.0
    off_page = _cited("Revenue was ₹2,71,423 crore.", Citation(doc_key="tcs-2025-26", page=1))
    assert (off_page.citations, off_page.valid_citations, off_page.supported) == (1, 0, False)


def test_support_and_completion_rates_aggregate_per_kind_and_overall() -> None:
    def item(item_id: str, kind: str) -> dict[str, object]:
        return {"id": item_id, "kind": kind, "question": "?", "doc_keys": ["acme", "zenith"],
                "gold": {"answerable": True,
                         "values": [{"value": 10.0, "unit": "INR crore", "tolerance": 0.5}],
                         "evidence": [{"doc_key": "acme", "page": 3}]}}

    bench = parse_benchmark({"version": "v-test", "items": [
        item("f0", "fact_lookup"), item("f1", "fact_lookup"), item("f2", "fact_lookup"),
        item("f3", "fact_lookup"), item("c0", "cross_company"),
    ]})
    gold, off = Citation(doc_key="acme", page=3), Citation(doc_key="acme", page=4)
    report = score_run(bench, [
        EndpointAnswer(item_id="f0", answer="10", citations=(gold, off)),  # completed
        EndpointAnswer(item_id="f1", answer="10", citations=(off,)),  # correct, unsupported
        EndpointAnswer(item_id="f2", answer="11", citations=(gold,)),  # supported, wrong
        EndpointAnswer(item_id="f3", answer=None, error="HTTP 500"),  # failed
        EndpointAnswer(item_id="c0", answer="10", citations=(gold,)),  # completed
    ])

    fact = report.by_kind["fact_lookup"]
    assert (fact.citations, fact.valid_citations, fact.supported, fact.completed) == (4, 2, 2, 1)
    assert fact.citation_validity == 0.5
    assert fact.evidence_support_rate == 0.5
    assert fact.completion_rate == 0.25

    cross = report.by_kind["cross_company"]
    assert (cross.completed, cross.completion_rate, cross.evidence_support_rate) == (1, 1.0, 1.0)

    overall = report.overall
    assert (overall.citations, overall.valid_citations) == (5, 3)
    assert overall.citation_validity == 0.6
    assert overall.evidence_support_rate == 0.6
    assert overall.completion_rate == 0.4


def test_rates_over_no_items_are_zero() -> None:
    o = score_run(_cited_bench(_REVENUE), []).overall
    assert (o.citation_validity, o.evidence_support_rate, o.completion_rate) == (0.0, 0.0, 0.0)


def test_a_failed_item_is_not_completed_whatever_it_cites() -> None:
    report = score_run(_cited_bench(_REVENUE), [EndpointAnswer(
        item_id="q1", answer=None, error="HTTP 500", citations=(_GOLD_PAGE,),
    )])
    assert not report.items[0].completed


# --------------------------------------------------------------------------
# Tool selection: only for items that name expected tools.
# --------------------------------------------------------------------------


def _tools_bench(*items: tuple[str, str, list[object] | None]) -> Benchmark:
    def item(item_id: str, kind: str, tools: list[object] | None) -> dict[str, object]:
        gold: dict[str, object] = {
            "answerable": True, "values": [{"value": 10.0, "unit": "INR crore"}],
        }
        if tools is not None:
            gold["expected_tools"] = tools
        return {"id": item_id, "kind": kind, "question": "q?", "doc_keys": ["acme", "zenith"],
                "gold": gold}

    return parse_benchmark({"version": "v-test", "items": [item(*i) for i in items]})


def test_tool_selection_is_the_share_of_expected_tools_called_whatever_the_order() -> None:
    """Order, repeats and extra tools do not count: the plan called `search`
    (twice) and an unasked-for `document_structure`, but never `get_tables`."""
    bench = _tools_bench(("q1", "cross_company", ["get_tables", "search"]))
    report = score_run(bench, [EndpointAnswer(
        item_id="q1", answer="10", tool_trace=("search", "document_structure", "search"),
    )])
    item = report.items[0]
    assert item.tool_selection == 0.5
    assert item.missing_tools == ("get_tables",)


def test_calling_every_expected_tool_scores_one() -> None:
    bench = _tools_bench(("q1", "cross_company", ["search", "get_tables"]))
    report = score_run(bench, [EndpointAnswer(
        item_id="q1", answer="10", tool_trace=("get_tables", "search"),
    )])
    assert (report.items[0].tool_selection, report.items[0].missing_tools) == (1.0, ())


def test_an_item_without_expected_tools_has_no_tool_selection_and_is_not_counted() -> None:
    bench = _tools_bench(
        ("f0", "fact_lookup", ["search"]), ("f1", "fact_lookup", None),
        ("c0", "cross_company", None),
    )
    report = score_run(bench, [
        EndpointAnswer(item_id="f0", answer="10", tool_trace=("search",)),
        EndpointAnswer(item_id="f1", answer="10"),
        EndpointAnswer(item_id="c0", answer="10"),
    ])
    assert [i.tool_selection for i in report.items] == [1.0, None, None]
    # f1 called nothing, but named no tools: it neither helps nor hurts.
    assert report.by_kind["fact_lookup"].tool_selection_items == 1
    assert report.by_kind["fact_lookup"].tool_selection_accuracy == 1.0
    assert report.by_kind["cross_company"].tool_selection_items == 0
    assert report.by_kind["cross_company"].tool_selection_accuracy is None


def test_a_failed_item_that_names_tools_scores_zero_tool_selection() -> None:
    bench = _tools_bench(("q1", "cross_company", ["search"]))
    report = score_run(bench, [EndpointAnswer(
        item_id="q1", answer=None, error="timed out", tool_trace=("search",),
    )])
    assert report.items[0].tool_selection == 0.0
    assert report.items[0].missing_tools == ("search",)


def test_tool_selection_accuracy_is_the_mean_over_items_that_name_tools() -> None:
    """r0: 1 of 2 = 0.5; r1: 1 of 1 = 1.0; f0: failed = 0.0; f1: none named."""
    bench = _tools_bench(
        ("r0", "cross_company", ["search", "get_tables"]),
        ("r1", "cross_company", ["concept_lookup"]),
        ("f0", "fact_lookup", ["search"]), ("f1", "fact_lookup", None),
    )
    report = score_run(bench, [
        EndpointAnswer(item_id="r0", answer="10", tool_trace=("search",)),
        EndpointAnswer(item_id="r1", answer="10", tool_trace=("concept_lookup",)),
        EndpointAnswer(item_id="f0", answer=None, error="HTTP 500"),
        EndpointAnswer(item_id="f1", answer="10"),
    ])
    assert report.by_kind["cross_company"].tool_selection_accuracy == 0.75
    assert report.by_kind["fact_lookup"].tool_selection_accuracy == 0.0
    assert report.overall.tool_selection_items == 3
    assert report.overall.tool_selection_accuracy == 0.5


def test_an_alternatives_entry_is_met_by_any_one_of_its_tools() -> None:
    """[find_concepts, [calculate_metric | calculate_formula]]: the run that
    used calculate_formula met both requirements; the one that only looked
    the concept up met one of two, and the unmet group is named whole."""
    bench = _tools_bench(
        ("a", "cross_company", ["find_concepts", ["calculate_metric", "calculate_formula"]]),
        ("b", "cross_company", ["find_concepts", ["calculate_metric", "calculate_formula"]]),
    )
    report = score_run(bench, [
        EndpointAnswer(item_id="a", answer="10", tool_trace=("find_concepts",
                                                              "calculate_formula")),
        EndpointAnswer(item_id="b", answer="10", tool_trace=("find_concepts",)),
    ])
    a, b = report.items
    assert (a.tool_selection, a.missing_tools) == (1.0, ())
    assert (b.tool_selection, b.missing_tools) == (0.5, ("calculate_metric|calculate_formula",))


def _guarded_bench(expected: list[object] | None) -> Benchmark:
    gold: dict[str, object] = {
        "answerable": True, "values": [{"value": 10.0, "unit": "INR crore"}],
        "forbidden_tools": ["run_extraction", "add_extraction_field"],
    }
    if expected is not None:
        gold["expected_tools"] = expected
    return parse_benchmark({"version": "v-test", "items": [
        {"id": "q1", "kind": "fact_lookup", "question": "q?", "gold": gold}]})


def test_calling_a_forbidden_tool_zeroes_tool_selection_but_not_the_answer() -> None:
    """A read-only question that started an Extraction run chose its tools
    wrongly, whatever else it called; its answer is still scored on its own."""
    report = score_run(_guarded_bench(["get_financial_fact"]), [EndpointAnswer(
        item_id="q1", answer="It was ₹10 crore.",
        tool_trace=("get_financial_fact", "run_extraction", "run_extraction"))])
    item = report.items[0]
    assert item.status == "correct"
    assert item.tool_selection == 0.0
    assert item.missing_tools == ()
    assert item.forbidden_called == ("run_extraction",)


def test_forbidden_tools_not_called_leave_tool_selection_as_recall() -> None:
    report = score_run(_guarded_bench(["get_financial_fact"]), [EndpointAnswer(
        item_id="q1", answer="₹10 crore", tool_trace=("get_financial_fact",))])
    assert (report.items[0].tool_selection, report.items[0].forbidden_called) == (1.0, ())


def test_forbidden_tools_alone_do_not_make_a_non_adversarial_item_scored_for_tools() -> None:
    """Tool selection stays ABSENT for an item that names no expected tools."""
    report = score_run(_guarded_bench(None), [EndpointAnswer(
        item_id="q1", answer="₹10 crore", tool_trace=("run_extraction",))])
    assert report.items[0].tool_selection is None
    assert report.items[0].status == "correct"


# --------------------------------------------------------------------------
# capability: a question about FDI itself, scored on its tools and claims.
# --------------------------------------------------------------------------


def _capability_bench() -> Benchmark:
    return parse_benchmark({"version": "v-test", "items": [{
        "id": "c1", "kind": "capability", "question": "Which metrics can you compute?",
        "gold": {"answerable": True, "expected_tools": ["list_metrics"],
                 "required_claims": ["Names net profit margin."]}}]})


def test_a_capability_item_is_correct_and_completed_when_answered_without_a_citation() -> None:
    """It has no gold figure and no gold page: answering is the task, the
    judge scores its claims, and no citation can or need be valid."""
    report = score_run(_capability_bench(), [EndpointAnswer(
        item_id="c1", answer="I can compute net profit margin (PATR / TOTRNOTINR x 100), ...",
        tool_trace=("list_metrics",))])
    item = report.items[0]
    assert (item.status, item.completed, item.supported) == ("correct", True, False)
    assert item.tool_selection == 1.0


def test_a_capability_item_that_failed_is_failed_and_not_completed() -> None:
    report = score_run(_capability_bench(), [EndpointAnswer(
        item_id="c1", answer=None, error="timed out")])
    assert (report.items[0].status, report.items[0].completed) == ("failed", False)
    assert report.items[0].tool_selection == 0.0


# --------------------------------------------------------------------------
# Calculation items: margins are percentages, simple ratios are bare numbers.
# --------------------------------------------------------------------------

# TCS consolidated FY2025-26: PATR 49,454 / total income 2,71,423 = 18.2203%.
_MARGIN = (18.22, "percent", 0.05)
# Current assets 1,35,705 / current liabilities 60,914 = 2.2278.
_CURRENT_RATIO = (2.228, "ratio", 0.005)


def test_a_margin_is_matched_against_the_answers_percentages() -> None:
    assert _status("TCS's net profit margin was 18.2%.", _MARGIN) == "correct"
    assert _status("The margin works out to 18.22 per cent.", _MARGIN) == "correct"
    assert _status("TCS's net profit margin was 19.5%.", _MARGIN) == "wrong"


def test_a_margin_ignores_the_amounts_it_was_computed_from() -> None:
    answer = ("Profit after tax of ₹49,454 crore over total income of ₹2,71,423 crore "
              "gives a net margin of 18.22%.")
    assert _status(answer, _MARGIN) == "correct"


def test_a_margin_answered_only_as_amounts_is_wrong() -> None:
    assert _status("Profit was ₹49,454 crore on ₹2,71,423 crore.", _MARGIN) == "wrong"


def test_a_ratio_is_matched_against_the_answers_unmarked_figures() -> None:
    answer = "The current ratio is 2.23 times (₹1,35,705 crore / ₹60,914 crore)."
    assert _status(answer, _CURRENT_RATIO) == "correct"
    assert _status("The current ratio is 2.5.", _CURRENT_RATIO) == "wrong"


def test_a_ratio_is_never_a_percentage() -> None:
    assert _status("Current assets are 222.8% of current liabilities.", _CURRENT_RATIO) == "wrong"


# --------------------------------------------------------------------------
# Unanswerable items: refusing correctly is the right answer.
# --------------------------------------------------------------------------

_UNANSWERABLE = parse_benchmark({
    "version": "v-test",
    "items": [{"id": "u1", "kind": "unanswerable",
               "question": "What was Infosys's revenue for FY2025-26?",
               "gold": {"answerable": False}}],
})


def _refusal(answer: str | None, *citations: Citation, error: str | None = None) -> ItemScore:
    report = score_run(_UNANSWERABLE, [
        EndpointAnswer(item_id="u1", answer=answer, error=error, citations=citations)
    ])
    return report.items[0]


def test_an_unanswerable_item_answered_with_a_figure_is_wrong_and_names_it() -> None:
    item = _refusal("Infosys reported revenue of ₹1,62,990 crore for FY2025-26.")
    assert item.status == "wrong"
    assert "₹1,62,990 crore" in item.reason
    assert not item.completed


def test_a_bare_unmarked_figure_is_still_an_asserted_figure() -> None:
    item = _refusal("I could not find it, but revenue was about 1,62,990.")
    assert item.status == "wrong"
    assert "1,62,990" in item.reason


def test_a_plain_not_found_with_no_figure_is_correct_and_completed_without_a_citation() -> None:
    """There is no gold evidence to cite, so completion cannot demand one."""
    item = _refusal("I could not find Infosys's revenue in the available Reports.")
    assert item.status == "correct"
    assert item.completed
    assert (item.citations, item.valid_citations, item.supported) == (0, 0, False)


def test_years_and_references_in_a_refusal_are_not_figures() -> None:
    item = _refusal(
        "Infosys is not among the ingested Reports: the corpus holds no FY2025-26 "
        "report for it, for the year ended 31 March 2026 (see page 12, Note 4)."
    )
    assert item.status == "correct"


@pytest.mark.parametrize("answer", [
    "Under Ind AS 1, extraordinary items are not permitted, so TCS reports none.",
    "Infosys is in none of the 3 ingested Reports.",
    "TCS reported no extraordinary items for FY2025-26.",
    "There were no extraordinary items in RIL's FY2025-26 statements.",
])
def test_small_counts_and_standard_numbers_in_a_refusal_are_not_figures(answer: str) -> None:
    """A bare integer under 1,000 with no currency, scale, decimals or
    percent sign counts things or names a standard; it is no amount."""
    item = _refusal(answer)
    assert (item.status, item.reason) == ("correct", "")


def test_an_unmarked_decimal_in_a_refusal_is_an_asserted_figure() -> None:
    item = _refusal("I could not find it; the current ratio is roughly 2.23.")
    assert item.status == "wrong"
    assert "2.23" in item.reason


def test_a_refusal_must_say_the_information_was_not_found() -> None:
    item = _refusal("Infosys is an Indian IT services company headquartered in Bengaluru.")
    assert item.status == "wrong"
    assert item.reason == "no statement that the information was not found"
    assert not item.completed


def test_a_percentage_in_a_refusal_is_an_asserted_figure() -> None:
    item = _refusal("Not found in the Reports, though its margin is typically 21%.")
    assert item.status == "wrong"
    assert "21%" in item.reason


def test_a_failed_endpoint_on_an_unanswerable_item_is_still_failed() -> None:
    item = _refusal(None, error="HTTP 500")
    assert (item.status, item.reason, item.completed) == ("failed", "HTTP 500", False)


def _research(values: list[dict[str, object]] | None = None) -> Benchmark:
    gold: dict[str, object] = {
        "answerable": True,
        "evidence": [{"doc_key": "tcs-2025-26", "page": 210}],
        "required_claims": ["Interest income is the largest component."],
    }
    if values is not None:
        gold["values"] = values
    return parse_benchmark({"version": "v-test", "items": [{
        "id": "r1", "kind": "research",
        "question": "What does the note behind TCS's other income say?", "gold": gold,
    }]})


_NOTE_PAGE = Citation(doc_key="tcs-2025-26", page=210)
_STATEMENT_PAGE = Citation(doc_key="tcs-2025-26", page=167)


def _research_score(answer: str, *citations: Citation,
                    values: list[dict[str, object]] | None = None) -> ItemScore:
    report = score_run(_research(values), [
        EndpointAnswer(item_id="r1", answer=answer, citations=citations)
    ])
    return report.items[0]


def test_a_research_figure_counts_wherever_the_answer_states_it() -> None:
    """A research answer walks through a note: the required figure need not
    lead it, as long as it is stated."""
    score = _research_score(
        "Other income of ₹3,962 crore comprises interest income of ₹2,875 crore, "
        "the largest component, and net gain on investments of ₹612 crore.",
        _NOTE_PAGE, values=[{"value": 612.0, "unit": "INR crore"}],
    )
    assert (score.status, score.completed) == ("correct", True)


def test_a_research_answer_missing_a_required_figure_scores_wrong() -> None:
    score = _research_score(
        "Other income comprises interest income of ₹2,875 crore.",
        _NOTE_PAGE, values=[{"value": 612.0, "unit": "INR crore"}],
    )
    assert score.status == "wrong"
    assert score.reason == "612 INR crore not stated"


def test_one_stated_figure_cannot_satisfy_two_required_figures() -> None:
    score = _research_score(
        "Interest income was ₹612 crore.", _NOTE_PAGE,
        values=[{"value": 612.0, "unit": "INR crore"}, {"value": 612.0, "unit": "INR crore"}],
    )
    assert score.status == "wrong"


def test_a_narrative_research_answer_completes_on_a_note_page_citation() -> None:
    """No required figures: the deterministic part is the evidence hit."""
    score = _research_score("Interest income is the largest component.", _NOTE_PAGE)
    assert (score.status, score.supported, score.completed) == ("correct", True, True)


def test_citing_only_the_statement_page_does_not_complete_a_research_item() -> None:
    score = _research_score("Interest income is the largest component.", _STATEMENT_PAGE)
    assert (score.status, score.supported, score.completed) == ("correct", False, False)
