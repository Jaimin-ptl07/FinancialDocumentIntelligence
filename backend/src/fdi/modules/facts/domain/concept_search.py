"""Finding taxonomy Concepts by what an analyst would call them.

The standard schema's tags are opaque (`TOTRNOTINR` is "Total Rev. from
operation and Other Income"), so an agent that must name a Concept looks it
up here rather than guessing a tag. The same search suggests the Concepts an
unknown tag most likely meant. Pure and deterministic: no I/O, and equal
inputs always give the same ranking.
"""

import re
from collections.abc import Mapping
from typing import Final

from fdi.modules.facts.domain.financial_facts import Concept

# Words that carry no meaning in a Concept's name ("Profit (loss) After Tax":
# the "(loss)" is the sign convention, not part of what is measured).
_STOPWORDS: Final = frozenset({
    "a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to",
    "loss", "minus", "plus",
})
# What analysts say for a Concept whose name uses other words.
_ALIASES: Final[Mapping[tuple[str, ...], tuple[str, ...]]] = {
    ("eps",): ("earnings", "per", "share"),
    ("pat",): ("profit", "after", "tax"),
    ("pbt",): ("profit", "before", "tax"),
    ("net", "profit"): ("profit", "after", "tax"),
    ("net", "worth"): ("total", "equity"),
    ("sales",): ("revenue",),
    ("turnover",): ("revenue",),
}
_MIN_PREFIX: Final = 3


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower())
            if w not in _STOPWORDS and not w.isdigit()]


def _expand(words: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(words):
        for phrase, meaning in _ALIASES.items():
            if tuple(words[i:i + len(phrase)]) == phrase:
                out.extend(meaning)
                i += len(phrase)
                break
        else:
            out.append(words[i])
            i += 1
    return out


def _same_word(query: str, name: str) -> bool:
    """Equal, or one is a prefix of the other ("rev." and "revenue",
    "operation" and "operations") when both are long enough to mean it."""
    if query == name:
        return True
    return (min(len(query), len(name)) >= _MIN_PREFIX
            and (name.startswith(query) or query.startswith(name)))


def search_concepts(
    query: str, concepts: Mapping[str, Concept], *, limit: int = 8,
) -> list[Concept]:
    """The Concepts `query` most likely names, best first, at most `limit`.

    A query word that is a Concept's tag (any case) puts that Concept first;
    the rest are ranked by how many query words the Concept's name contains,
    then by how much of the name they cover, then shorter names first. A
    Concept that shares no word with the query is never returned. Total."""
    raw = re.findall(r"[a-z0-9/]+", query.lower())
    by_tag = {tag.lower(): tag for tag in concepts}
    tag_hits = {by_tag[w] for w in raw if w in by_tag}
    if query.strip().lower() in by_tag:
        tag_hits.add(by_tag[query.strip().lower()])
    words = _expand([w for w in _words(query) if w not in by_tag])

    ranked: list[tuple[tuple[int, float, float, int, str], Concept]] = []
    for tag, concept in concepts.items():
        name_words = _words(concept.name)
        matched = sum(1 for q in words if any(_same_word(q, n) for n in name_words))
        hit = tag in tag_hits
        if not hit and matched == 0:
            continue
        coverage = matched / len(words) if words else 0.0
        covered = sum(1 for n in name_words if any(_same_word(q, n) for q in words))
        precision = covered / len(name_words) if name_words else 0.0
        ranked.append(((int(hit), coverage, precision, -len(concept.name), tag), concept))
    ranked.sort(key=lambda item: (-item[0][0], -item[0][1], -item[0][2], -item[0][3], item[0][4]))
    return [concept for _key, concept in ranked[:max(limit, 0)]]
