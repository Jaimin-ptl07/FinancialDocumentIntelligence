"""The standalone question a turn is about (#139). A turn that answers what FDI
asked back ("TCS and Reliance"), or corrects the turn before ("sorry its
reliance industries."), is a question only together with the turns it belongs
to: they are merged here, in code, so the scope, the plan and the task titles
are about what was asked. A turn that asks something else stands alone.

Only the Invitee's own words are merged -- never an answer's text or a model's
-- bar the one Company FDI suggested ("Did you mean ...?") and the Invitee
confirmed. In doubt a turn is left alone: the model still reads the
conversation beside it. Pure."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Final

from fdi.modules.research.supervisor.periods import states_period

# A turn that says it corrects the one before. "Actually ..." may as well open
# a new follow-up, so it corrects only what FDI asked back.
_CORRECTS: Final = re.compile(
    r"^(?:(?:oh|sorry|oops|apologies|my\s+(?:bad|mistake)|correction|typo|actually|nope"
    r"|no(?=\s*(?:[,.;:!-]|$)|\s+(?:it'?s|i\s+mean))"
    r"|(?:what\s+)?i\s+mean(?:t)?(?:\s+to\s+(?:say|ask|type))?)\b[\s,.:;!-]*)+", re.IGNORECASE)

_ACTUALLY: Final = re.compile(r"^actually\b", re.IGNORECASE)

_CONFIRMS: Final = re.compile(
    r"^(?:yes|yeah|yep|yup|correct|right|exactly|sure|ok(?:ay)?)\b[\s,.:;!-]*", re.IGNORECASE)

_FILLER: Final = re.compile(r"^(?:it'?s|it\s+is|it\s+was|that'?s|that\s+is)\s+", re.IGNORECASE)

# A turn that leaves the question behind.
_DROPS: Final = re.compile(
    r"\b(?:never\s*mind|forget\s+(?:it|that|about)|thanks|thank\s+you"
    r"|(?:new|another|different)\s+(?:question|topic))\b", re.IGNORECASE)

# How a question opens ("what about ..." is a reply, not one) ...
_QUESTIONS: Final = re.compile(
    r"^(?:and\s+)?(?:what(?!\s+about\b)|how(?!\s+about\b)|why|when|which|who|whose|where|is|are"
    r"|was|were|do|does|did|has|have|will)\b", re.IGNORECASE)

# ... and a request, which may still only complete one ("show me standalone").
_REQUESTS: Final = re.compile(
    r"^(?:please\s+|and\s+|(?:can|could|would)\s+you\s+)*(?:show|give|tell|compare|calculate"
    r"|compute|find|list|explain|describe|summari[sz]e|get|analy[sz]e)\b", re.IGNORECASE)

# What a question asks for, by kind: a reply that names another kind than the
# question did is a new question.
_MEASURES: Final[Mapping[str, re.Pattern[str]]] = {k: re.compile(rf"\b(?:{p})\b", re.IGNORECASE)
                                                   for k, p in {
    "revenue": r"revenues?|sales|turnover|top\s*line",
    "income": r"(?:other|interest|total)\s+income",
    "profit": r"profits?|pat|pbt|ebitda?|earnings|net\s+income|loss(?:es)?|bottom\s*line",
    "margin": r"margins?",
    "eps": r"eps|earnings\s+per\s+share",
    "expense": r"expenses?|expenditures?|costs?|capex|depreciation|amorti[sz]ation",
    "tax": r"tax(?:es|ation)|(?:deferred|income)\s+tax|tax\s+(?:rate|expense|paid)",
    "debt": r"debts?|borrowings?|loans?|liabilit(?:y|ies)|leverage|gearing",
    "assets": r"assets?|inventor(?:y|ies)|receivables?|goodwill",
    "equity": r"equity|net\s*worth|reserves|share\s+capital|market\s+cap",
    "cash": r"cash|cash\s*flows?",
    "dividend": r"dividends?|buy\s*back",
    "return": r"roe|roce|roa|ratios?",
    "people": r"employees?|headcount|attrition|auditors?|directors?|ceo|cfo|chairman",
    "risk": r"risks?|litigation|contingent",
}.items()}

_BASIS: Final = re.compile(r"\b(?:consolidated|standalone)\b", re.IGNORECASE)

# Words that carry no subject of their own.
_PLAIN: Final = frozenset({
    "a", "about", "all", "an", "and", "any", "are", "as", "at", "basis", "both", "by", "called",
    "can", "companies", "company", "compare", "could", "did", "do", "does", "fdi", "figure",
    "figures", "fiscal", "financial", "for", "from", "fy", "get", "give", "have", "holds", "i",
    "in", "is", "it", "its", "latest", "limited", "ltd", "me", "mean", "most", "number",
    "numbers", "of", "on", "one", "or", "please", "recent", "reports", "show", "tell", "that",
    "the", "them", "then", "these", "they", "this", "those", "to", "use", "value", "was",
    "were", "what", "which", "will", "with", "would", "year", "years", "you", "consolidated",
    "standalone",
})

_MAX_NAME_WORDS: Final = 6


@dataclass(frozen=True)
class Turn:
    """One turn as the supervisor reads it. `question` is what the run is
    about; `text` is what this turn itself says. When `merged`, `message` is
    the turn as typed and `asked` what FDI's last clarification recorded
    (`asked_about`)."""

    question: str
    text: str
    message: str = ""
    merged: bool = False
    correction: bool = False
    # The Company name asked about gave way to this turn's in the question.
    renamed: bool = False
    asked: Mapping[str, object] = field(default_factory=dict)

    def body(self) -> dict[str, object]:
        """As the run's checkpoint holds it."""
        return asdict(self)


@dataclass(frozen=True)
class _Standing:
    """The question the conversation is on: as first asked, and what later
    turns added to it."""

    base: str
    added: tuple[str, ...] = ()

    def render(self) -> str:
        if not self.added:
            return self.base
        stem = self.base.rstrip(" .?!")
        mark = "?" if self.base.rstrip().endswith("?") else ""
        return f"{stem} ({'; '.join(self.added)}){mark}"

    def plus(self, text: str) -> "_Standing":
        return replace(self, added=(*self.added, text))

    def rename(self, old: str, new: str) -> "_Standing | None":
        """`old` read as `new` where it stands -- None unless it stands
        exactly once (else which one is meant is a guess)."""
        found = re.compile(rf"(?<!\w){re.escape(old)}(?!\w)", re.IGNORECASE)
        parts = (self.base, *self.added)
        if sum(len(found.findall(p)) for p in parts) != 1:
            return None
        base, *added = (found.sub(lambda _: new, p) for p in parts)
        return _Standing(base, tuple(added))


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower().replace("'s", "")))


def _measures(text: str) -> set[str]:
    return {k for k, pattern in _MEASURES.items() if pattern.search(text)}


def _name(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _names(value: object) -> list[str]:
    return [n for n in value if isinstance(n, str)] if isinstance(value, list | tuple) else []


def _unresolved(asked: Mapping[str, object]) -> str | None:
    return _name(asked.get("unresolved_company")) or _name(asked.get("unknown_company"))


def _own_question(text: str, known: str, *, correction: bool) -> bool:
    """Whether `text` asks something itself rather than completing `known`
    (the question it follows and what FDI asked back)."""
    if _QUESTIONS.match(text):
        return True
    measures, earlier = _measures(text), _measures(known)
    if _REQUESTS.match(text):
        return bool(measures) or bool(_words(text) - _words(known) - _PLAIN)
    return bool(measures - earlier) and bool(earlier) and not correction


def _is_name(text: str) -> bool:
    return (len(text.split()) <= _MAX_NAME_WORDS and "," not in text
            and not re.search(r"\b(?:and|or|both|all|not)\b", text, re.IGNORECASE)
            and not (_measures(text) or _BASIS.search(text) or states_period(text)
                     or _QUESTIONS.match(text) or _REQUESTS.match(text)))


def _merge(standing: _Standing, asked: Mapping[str, object] | None, ask_text: str,
           turn: str) -> tuple[_Standing, Turn] | None:
    """`turn` merged into the question before it; None when it is one of its
    own. `asked` is None when FDI did not ask back."""
    cue = _CORRECTS.match(turn)
    if _DROPS.search(turn) or (asked is None and (cue is None or _ACTUALLY.match(turn))):
        return None
    correction = cue is not None
    text = turn[cue.end():] if cue is not None else turn
    record = asked or {}
    unresolved, suggested = _unresolved(record), _name(record.get("suggested_company"))
    said: list[str] = []
    renamed = False
    confirmed = _CONFIRMS.match(text) if asked is not None else None
    if confirmed is not None:
        text = text[confirmed.end():]
    text = _FILLER.sub("", text).strip(" .,;:!?")
    if _own_question(text, f"{standing.render()} {ask_text}", correction=correction):
        return None
    if confirmed is not None and unresolved and suggested and not (text and _is_name(text)):
        # "yes" to "Did you mean ...?"
        standing = standing.rename(unresolved, suggested) or standing.plus(suggested)
        said.append(suggested)
        renamed = True
    if text:
        named = (standing.rename(unresolved, text)
                 if unresolved and not renamed and _is_name(text) and (
                     correction or _words(text) & (_words(f"{unresolved} {ask_text}") - _PLAIN))
                 else None)
        if named is not None:
            standing, renamed = named, True
        else:
            standing = standing.plus(f"correction: {text}" if correction else text)
        said.append(text)
    elif not said and asked is None:
        return None  # a bare "sorry" after an answer
    return standing, Turn(question=standing.render(), text=" ".join(said), message=turn,
                          merged=True, correction=correction, renamed=renamed, asked=record)


def read_turn(messages: Sequence[tuple[str, str, str, Mapping[str, object] | None]],
              question: str) -> Turn:
    """This turn's `question` read against the conversation before it (oldest
    first, as (role, kind, text, scope)). Every earlier turn is read the same
    way, so a chain of clarifications ends as one question."""
    standing: _Standing | None = None
    reply: tuple[str, str, Mapping[str, object]] | None = None
    turn = Turn(question=question, text=question)
    for role, kind, text, scope in [*messages, ("user", "question", question, None)]:
        if role != "user":
            reply = (kind, text, scope or {})
            continue
        flat = " ".join(text.split())
        merged = None
        if standing is not None and reply is not None:
            reply_kind, ask_text, record = reply
            asked = (record if reply_kind == "clarification" or record.get("unknown_company")
                     else None)
            merged = _merge(standing, asked, ask_text, flat)
        standing, turn = merged or (_Standing(flat), Turn(question=text, text=text))
        reply = None
    return turn


# --------------------------------------------------------------------------
# The Companies it names
# --------------------------------------------------------------------------


def _same(a: str, b: str) -> bool:
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def _said_in(names: Sequence[str], text: str) -> list[str]:
    """The `names` that `text` itself gives. One that is only part of another
    ("Reliance" in "Reliance Industries") is not given on its own."""
    said = {n: words for n in names
            if (words := _words(n) - {"limited", "ltd"}) and words <= _words(text)}
    return [n for n, words in said.items() if not any(words < o for o in said.values())]


def _replaced(names: Sequence[str], turn: Turn) -> list[str]:
    """The names asked about earlier that a later turn's name replaced."""
    unresolved = _unresolved(turn.asked)
    out = _names(turn.asked.get("replaced_names"))
    if unresolved and (turn.renamed or _said_in(names, turn.text)):
        out.append(unresolved)
    return out


def companies_named(understood: Sequence[str], turn: Turn, *, carried: int) -> list[str]:
    """The Company names a turn is about: the model's reading and, for a turn
    answering a clarification, the names the earlier turns gave -- so none is
    dropped when the model reads only the last message -- less those a later
    name replaced. `carried` is how many Companies the previous answer had."""
    if not turn.merged:
        return list(understood)
    earlier = _names(turn.asked.get("company_names"))
    unresolved = _unresolved(turn.asked)
    here = _said_in(understood, turn.text)
    if here and turn.correction and not unresolved and (len(earlier) or carried) <= 1:
        return here  # "sorry, I meant Infosys": instead of the one Company
    replaced = [r for r in _replaced(understood, turn) if not any(_same(r, h) for h in here)]
    out: list[str] = []
    for n in [*earlier, *([unresolved] if unresolved else []), *understood]:
        if not any(_same(n, o) for o in [*out, *replaced]):
            out.append(n)
    return out


def asked_about(names: Sequence[str], turn: Turn, *, unresolved: str | None = None,
                suggested: Sequence[str] = (), basis: object = None) -> dict[str, object]:
    """What a clarification leaves for the turn that answers it, kept as its
    message's scope: the other Companies named, the name it asks about, the
    one Company it suggests, the names already replaced, and the basis. Holds
    no `company_ids`: `carried_scope` passes over it."""
    body: dict[str, object] = {
        "company_names": [n for n in names if unresolved is None or not _same(n, unresolved)],
        "unresolved_company": unresolved,
        "suggested_company": suggested[0] if len(suggested) == 1 else None,
        "replaced_names": _replaced(names, turn) if turn.merged else [],
        "asked_basis": basis,
    }
    return {k: v for k, v in body.items() if v}
