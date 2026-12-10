"""R4 final review M2: one item's live and draft runs pin the same versions
everywhere except the draft's own key; anything else is "live moved"."""

from types import SimpleNamespace

import pytest

from fdi.modules.evaluation.services.llm_eval.common import LIVE_MOVED, EvalFailed
from fdi.modules.evaluation.services.llm_eval.s1 import _check_same_pins

EV = SimpleNamespace(kind="prompt", draft=SimpleNamespace(prompt_name="synthesize",
                                                          operation="synthesize"))


def _pins(synthesize: int, plan: int = 2, model: int = 1) -> dict[str, object]:
    return {"prompts": {"synthesize": synthesize, "plan": plan},
            "models": {"synthesize": model}}


def test_only_the_drafts_key_may_differ() -> None:
    _check_same_pins(EV, _pins(1), _pins(7))  # type: ignore[arg-type]


@pytest.mark.parametrize("draft", [_pins(7, plan=3), _pins(7, model=2), {"prompts": {}}, None])
def test_anything_else_is_live_moving(draft: object) -> None:
    with pytest.raises(EvalFailed, match=LIVE_MOVED):
        _check_same_pins(EV, _pins(1), draft)  # type: ignore[arg-type]


def test_a_model_draft_may_differ_only_in_its_model() -> None:
    ev = SimpleNamespace(kind="model", draft=SimpleNamespace(operation="synthesize"))
    _check_same_pins(ev, _pins(1), _pins(1, model=2))  # type: ignore[arg-type]
    with pytest.raises(EvalFailed):
        _check_same_pins(ev, _pins(1), _pins(2, model=2))  # type: ignore[arg-type]
