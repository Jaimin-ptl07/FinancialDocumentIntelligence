"""The standalone question a turn is about (#139): a turn that answers what
FDI asked back, or corrects the turn before, is merged with the question it
belongs to; a turn that asks something else is not. Pure -- and never a word
no Invitee turn holds, bar the one Company FDI suggested and the Invitee
confirmed."""

from collections.abc import Mapping, Sequence

import pytest

from fdi.modules.research.supervisor.periods import states_period
from fdi.modules.research.supervisor.question import Turn, asked_about, companies_named, read_turn

Row = tuple[str, str, str, Mapping[str, object] | None]

FIRST = "Compare two companies' revenue from operations in their latest Fiscal year"
WHICH = "Which two companies, and consolidated or standalone?"


def _asked(text: str = WHICH, scope: Mapping[str, object] | None = None) -> Row:
    return ("assistant", "clarification", text, scope)


def _said(text: str) -> Row:
    return ("user", "question", text, None)


def _answered(text: str = "Revenue was X.") -> Row:
    return ("assistant", "answer", text, {"company_ids": ["tcs"]})


ISSUE: Sequence[Row] = [
    _said(FIRST), _asked(),
    _said("TCS and Reliance"),
    _asked('Which company do you mean by "Reliance": Reliance Industries, Reliance Power?',
           {"company_names": ["TCS"], "unresolved_company": "Reliance"}),
    _said("standalone revenue figures reliane industries"),
    ("assistant", "refusal", 'FDI holds no Reports for a company called "reliane industries".',
     {"unknown_company": "reliane industries", "company_names": ["TCS"],
      "replaced_names": ["Reliance"], "asked_basis": "standalone"}),
]


def test_the_issues_four_turns_read_as_one_question() -> None:
    turn = read_turn(ISSUE, "sorry its reliance industries.")
    assert turn.merged and turn.correction
    assert turn.question == (f"{FIRST} (TCS and Reliance; "
                             "standalone revenue figures reliance industries)")


def test_the_merged_question_holds_only_words_the_invitee_wrote() -> None:
    last = "sorry its reliance industries."
    said = " ".join([t for role, _, t, _ in ISSUE if role == "user"] + [last]).lower()
    for word in read_turn(ISSUE, last).question.lower().replace("(", " ").split():
        assert word.strip(").;,") in said


def test_an_answer_fills_the_question_before_its_question_mark() -> None:
    turn = read_turn([_said("What was the profit?"), _asked("Which company do you mean?")],
                     "Acme, consolidated")
    assert turn.question == "What was the profit (Acme, consolidated)?"


def test_the_company_asked_about_is_replaced_in_place() -> None:
    rows = [_said("Compare TCS and Reliance on revenue"),
            _asked('Which company do you mean by "Reliance": Reliance Industries, '
                   'Reliance Power?', {"unresolved_company": "Reliance"})]
    assert read_turn(rows, "Reliance Industries").question \
        == "Compare TCS and Reliance Industries on revenue"


def test_yes_confirms_the_one_suggested_company() -> None:
    rows = [_said("Revenue of reliane?"), _asked("... Did you mean Reliance Industries Limited?", {
        "unresolved_company": "reliane", "suggested_company": "Reliance Industries Limited"})]
    assert read_turn(rows, "Yes.").question == "Revenue of Reliance Industries Limited?"
    assert read_turn(rows, "yes, standalone").question \
        == "Revenue of Reliance Industries Limited (standalone)?"
    # Refusing the suggestion keeps the question; nothing is guessed.
    assert read_turn(rows, "no").question == "Revenue of reliane?"


@pytest.mark.parametrize("text", [
    "What was Infosys's net profit in FY2024-25?",
    "What is Infosys's revenue from operations in FY2024-25?",
    "Net debt of Infosys",
    "What's the weather in Pune?",
    "Who audits Infosys?",
    "What is standalone?",
    "never mind, thanks",
    "New question: TCS and its dividend",
    "sorry, what is Infosys's total debt?",
])
def test_a_turn_that_changes_topic_is_not_merged(text: str) -> None:
    turn = read_turn([_said(FIRST), _asked()], text)
    assert turn == Turn(question=text, text=text)


def test_after_an_unmerged_turn_the_new_question_is_the_one_continued() -> None:
    rows = [_said(FIRST), _asked(), _said("What was the net debt?"), _asked("Which company?")]
    assert read_turn(rows, "Infosys").question == "What was the net debt (Infosys)?"


@pytest.mark.parametrize("text", [
    "What about the year before?", "Now the same for Reliance.", "Its net profit?",
    "Calculate the growth percentage.", "standalone", "Actually the growth over last year",
    "No reports for Infosys?", "sorry",
])
def test_a_follow_up_to_an_answer_is_not_merged(text: str) -> None:
    """The carried scope (F-AN-8), not the earlier question, is its context."""
    assert not read_turn([_said("Revenue of TCS?"), _answered()], text).merged


def test_a_correction_of_an_answered_turn_is_merged_and_said_to_be_one() -> None:
    turn = read_turn([_said("Standalone revenue of TCS?"), _answered()],
                     "sorry, I meant consolidated")
    assert turn.question == "Standalone revenue of TCS (correction: consolidated)?"


@pytest.mark.parametrize("text", ["show me standalone", "what about TCS and Reliance?",
                                  "TCS and Reliance?"])
def test_an_elliptical_reply_to_a_clarification_is_merged(text: str) -> None:
    assert read_turn([_said(FIRST), _asked()], text).question.startswith(f"{FIRST} (")


def test_a_no_that_corrects_nothing_is_not_a_correction() -> None:
    assert not read_turn([_said(FIRST), _asked()], "no idea").correction
    assert read_turn([_said(FIRST), _asked()], "No, TCS and Infosys").correction


def test_a_first_question_and_a_turn_after_a_failure_stand_alone() -> None:
    assert not read_turn([], "sorry, TCS").merged
    assert not read_turn([_said(FIRST), ("assistant", "failure", "failed", None)], "TCS").merged


# ------------------------------------------------------------ Companies


def test_earlier_companies_are_kept_when_the_model_names_only_this_turns() -> None:
    turn = read_turn(ISSUE, "sorry its reliance industries.")
    assert companies_named(["reliance industries"], turn, carried=0) \
        == ["TCS", "reliance industries"]
    # Nor is a name already asked about and replaced asked about again.
    assert companies_named(["TCS", "Reliance", "reliance industries"], turn, carried=0) \
        == ["TCS", "reliance industries"]


def test_a_name_still_open_is_asked_about_again() -> None:
    rows = [_said("Revenue of Reliance?"), _asked("Which ...?", {
        "unresolved_company": "Reliance"})]
    assert companies_named([], read_turn(rows, "standalone"), carried=0) == ["Reliance"]


def test_a_corrected_company_replaces_the_answered_one() -> None:
    turn = read_turn([_said("Revenue of TCS?"), _answered()], "sorry, I meant Infosys")
    assert companies_named(["TCS", "Infosys"], turn, carried=1) == ["Infosys"]
    # Of several, which one it corrects is the model's reading.
    assert companies_named(["TCS", "Infosys"], turn, carried=2) == ["TCS", "Infosys"]


def test_an_unmerged_turns_companies_are_the_models_reading() -> None:
    assert companies_named(["TCS"], Turn("q", "q"), carried=1) == ["TCS"]


def test_what_a_clarification_records_for_the_next_turn() -> None:
    turn = read_turn(ISSUE[:4], "standalone revenue figures reliane industries")
    names = companies_named(["reliane industries"], turn, carried=0)
    assert asked_about(names, turn, unresolved="reliane industries", basis="standalone",
                       suggested=["Reliance Industries Limited"]) == {
        "company_names": ["TCS"], "unresolved_company": "reliane industries",
        "suggested_company": "Reliance Industries Limited",
        "replaced_names": ["Reliance"], "asked_basis": "standalone"}
    assert asked_about([], Turn("q", "q")) == {}


def test_which_turn_states_its_own_period() -> None:
    assert states_period("sorry, last financial year") and states_period("FY2024-25")
    assert not states_period("sorry its reliance industries.")
