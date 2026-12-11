"""Finding catalogue Metrics by the name an agent or analyst would use.

`calculate_metric` takes an exact catalogue name (`net_profit_margin`); an
agent that guesses (`NETMARGIN`, `ROE`, `debt_equity`) gets these suggestions
back with the error, so it can correct itself on its next turn. Pure and
deterministic: no I/O, and equal inputs always give the same ranking.
"""

import re
from collections.abc import Iterable, Mapping
from functools import cache
from typing import Final

from fdi.modules.facts.domain.calculation import CATALOGUE, Metric

_STOPWORDS: Final = frozenset({"a", "an", "and", "of", "on", "the", "to", "x"})
_EXACT: Final = 100
_WORD: Final = 10
_INITIALS: Final = 15
_MIN_PIECE: Final = 2


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS]


@cache
def _vocabulary() -> frozenset[str]:
    return frozenset(
        w for m in CATALOGUE.values() for w in _words(f"{m.name} {m.label}") if len(w) >= _MIN_PIECE
    )


def _segment(token: str, vocabulary: frozenset[str]) -> list[str] | None:
    """`netmargin` -> [net, margin]: a glued token split into catalogue words,
    preferring the fewest pieces; None when it cannot be split."""
    best: list[list[str] | None] = [[]] + [None] * len(token)
    for end in range(1, len(token) + 1):
        for start in range(max(0, end - 32), end - _MIN_PIECE + 1):
            head, piece = best[start], token[start:end]
            if head is not None and piece in vocabulary:
                candidate = [*head, piece]
                current = best[end]
                if current is None or len(candidate) < len(current):
                    best[end] = candidate
    return best[len(token)]


def _query_words(query: str) -> list[str]:
    vocabulary = _vocabulary()
    out: list[str] = []
    for word in _words(query):
        pieces = None if word in vocabulary else _segment(word, vocabulary)
        out.extend(pieces if pieces and len(pieces) > 1 else [word])
    return out


def _matches(word: str, metric_words: Iterable[str]) -> bool:
    return any(w == word or (len(word) >= 3 and w.startswith(word)) for w in metric_words)


def _initials(metric: Metric) -> frozenset[str]:
    every = re.findall(r"[a-z0-9]+", metric.name)
    return frozenset(
        i
        for i in ("".join(w[0] for w in every), "".join(w[0] for w in _words(metric.name)))
        if len(i) >= _MIN_PIECE
    )


def _score(query: str, words: list[str], metric: Metric) -> int:
    score = _EXACT if query.strip().lower() == metric.name else 0
    name_words = _words(metric.name)
    vocabulary = set(name_words) | set(_words(metric.label))
    overlap = sum(1 for w in words if _matches(w, vocabulary))
    if overlap:
        score += overlap * _WORD - max(0, len(name_words) - overlap)
    if any(w in _initials(metric) for w in words):
        score += _INITIALS
    return score


def search_metrics(
    query: str, *, limit: int = 5, catalogue: Mapping[str, Metric] = CATALOGUE
) -> list[Metric]:
    """The catalogue Metrics `query` most likely names, best first; empty when
    nothing in it resembles a Metric."""
    words = _query_words(query)
    scored = [(s, m.name, m) for m in catalogue.values() if (s := _score(query, words, m)) > 0]
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [m for _s, _n, m in scored[:limit]]
