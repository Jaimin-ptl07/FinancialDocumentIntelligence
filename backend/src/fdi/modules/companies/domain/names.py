"""How a Company is found by the names people actually use (S2.4).

Pure and total: no I/O, never raises. The company registry searches and
resolves through these functions, so every spelling rule lives here:

* a name's *key* ignores case, punctuation, spacing and the usual legal-form
  abbreviations -- "Reliance Industries Ltd." and "RELIANCE INDUSTRIES
  LIMITED" have one key;
* a search query matches a run of whole words of a name, alias or
  identifier, in order -- "RIL" finds the alias "RIL", never "April";
* a misspelled name ("reliane industries") is a near miss of the name it
  nearly spells -- offered back as "did you mean", never matched (#136);
* a typed identifier (NSE symbol, BSE code, ISIN, alias) has one canonical
  form, or is malformed and rejected (None).

Only the CIN is ever detected from a Report (`fdi.modules.companies.domain.issuer`); every other
identifier is entered by an Invitee, which is why they are validated here.
"""

import re
import unicodedata

IDENTIFIER_KINDS = ("nse_symbol", "bse_code", "isin", "alias")

# Abbreviations that name the same legal form or connective as their long
# spelling. Applied per word after punctuation is gone.
_WORD_EQUIVALENTS = {
    "ltd": "limited",
    "pvt": "private",
    "co": "company",
    "corp": "corporation",
    "&": "and",
}
# Dots and apostrophes join (R.I.L. -> ril, Moody's -> moodys); every other
# non-alphanumeric separates words. `&` is kept as its own word.
_JOINERS_RE = re.compile(r"[.'’]")
_SEPARATORS_RE = re.compile(r"[^0-9a-z&]+")

_CIN_RE = re.compile(r"[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}")
_NSE_RE = re.compile(r"[A-Z0-9][A-Z0-9&\-]{0,19}")
_BSE_RE = re.compile(r"\d{6}")
_ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = _JOINERS_RE.sub("", folded).replace("&", " & ")
    return [_WORD_EQUIVALENTS.get(w, w) for w in _SEPARATORS_RE.split(folded) if w]


def name_key(text: str) -> str:
    """The spelling-independent form of a name; "" when nothing is left."""
    return " ".join(_words(text))


def is_same_name(a: str, b: str) -> bool:
    """Whether two spellings name the same thing. An empty name is never the
    same as anything, itself included."""
    key = name_key(a)
    return bool(key) and key == name_key(b)


def matches_query(query: str, candidate: str) -> bool:
    """Whether `query` is a run of whole words of `candidate`, in order."""
    wanted = _words(query)
    words = _words(candidate)
    if not wanted:
        return False
    n = len(wanted)
    return any(words[i : i + n] == wanted for i in range(len(words) - n + 1))


# Words an abbreviation leaves out ("State Bank of India" -> SBI) and the
# legal forms it may leave out or keep ("Tata Consultancy Services Limited"
# -> TCS, "Reliance Industries Limited" -> RIL). Both after `_words`, so the
# abbreviations already read as their long spelling.
_CONNECTIVES = frozenset({"and", "of", "the", "for", "in"})
_LEGAL_FORMS = frozenset({"limited", "private", "company", "corporation", "inc", "plc", "llp"})
# An abbreviation is short: two letters at least (one names nothing), and no
# longer than the longest initials a registered name plausibly has.
_MIN_INITIALS, _MAX_INITIALS = 2, 8


def _abbreviation(query: str) -> str | None:
    """`query` as initials -- "tcs" from "TCS", "R.I.L." or "L & T" -> "lt"
    -- or None when it is not written as an abbreviation: a word longer than
    one letter beside others ("Tata Steel") is a name, and search's job."""
    words = [w for w in _words(query) if w not in _CONNECTIVES]
    if len(words) == 1:
        letters = words[0]
    elif words and all(len(w) == 1 for w in words):
        letters = "".join(words)
    else:
        return None
    ok = letters.isalpha() and _MIN_INITIALS <= len(letters) <= _MAX_INITIALS
    return letters if ok else None


def initialisms(name: str) -> frozenset[str]:
    """The abbreviations a name is known by: the initials of its words with
    connectives skipped, with and without its trailing legal form."""
    words = [w for w in _words(name) if w not in _CONNECTIVES]
    forms = {"".join(w[0] for w in words)}
    while words and words[-1] in _LEGAL_FORMS:
        words = words[:-1]
        forms.add("".join(w[0] for w in words))
    return frozenset(f for f in forms if len(f) >= _MIN_INITIALS)


def matches_initialism(query: str, name: str) -> bool:
    """Whether `query` is an abbreviation of `name` -- "TCS" of "Tata
    Consultancy Services Limited". Never a prefix of the initials ("TC"),
    and never a word of the name: those are `matches_query`'s."""
    wanted = _abbreviation(query)
    return wanted is not None and wanted in initialisms(name)


# A misspelled name (#136). How many slips a word may carry grows with its
# length -- none below four letters, where one slip makes another word
# ("ITC"/"IDC"); one up to seven; two from eight -- and a query carries at
# most two in all. A word holding a digit is a code and is never misspelled.
_MAX_SLIPS = 2


def _slips_allowed(a: str, b: str) -> int:
    shorter = min(len(a), len(b))
    if not (a.isalpha() and b.isalpha()) or shorter < 4:
        return 0
    return 1 if shorter < 8 else 2


def _edit_distance(a: str, b: str) -> int:
    """Insertions, deletions, substitutions and swaps of neighbouring letters
    (optimal string alignment) that turn `a` into `b`."""
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[len(b)]


def _without_legal_form(words: list[str]) -> list[str]:
    while words and words[-1] in _LEGAL_FORMS:
        words = words[:-1]
    return words


def misspelling_distance(query: str, name: str) -> int | None:
    """How many slips of the keyboard `query` is from the start of `name` --
    "reliane industries" is 1 from "Reliance Industries Limited" -- or None
    when it is not a near miss at all. The query must spell the name's
    leading words, in order (a trailing legal form on either side aside),
    each within its slips and all within `_MAX_SLIPS`: a misspelled generic
    word ("Industres") alone is near nothing. Only ever a suggestion to offer
    back, never a match: "Bajaj Finserv" is not near "Bajaj Finance"."""
    wanted = _without_legal_form(_words(query))
    words = _without_legal_form(_words(name))
    if not wanted or len(wanted) > len(words):
        return None
    total = 0
    for typed, word in zip(wanted, words, strict=False):
        if typed == word:
            continue
        slips = _edit_distance(typed, word)
        if slips > _slips_allowed(typed, word):
            return None
        total += slips
    return total if total <= _MAX_SLIPS else None


def normalize_cin(value: str) -> str | None:
    """The CIN in canonical (upper-case, unspaced) form, or None if it is not
    a 21-character CIN."""
    cin = re.sub(r"\s+", "", value).upper()
    return cin if _CIN_RE.fullmatch(cin) else None


def normalize_identifier(kind: str, value: str) -> str | None:
    """The value as it is stored and shown, or None when `kind` is unknown or
    the value is malformed for it. An alias keeps its own spelling."""
    stripped = value.strip()
    if kind == "alias":
        return stripped if name_key(stripped) else None
    upper = stripped.upper()
    pattern = {"nse_symbol": _NSE_RE, "bse_code": _BSE_RE, "isin": _ISIN_RE}.get(kind)
    if pattern is None or not pattern.fullmatch(upper):
        return None
    return upper


def identifier_key(kind: str, value: str) -> str | None:
    """What makes two identifiers of a kind the same -- the key that is
    unique per (kind, key). Aliases compare by name key, so "RIL" and "r.i.l"
    are one alias; the coded kinds compare by canonical form."""
    canonical = normalize_identifier(kind, value)
    if canonical is None:
        return None
    return name_key(canonical) if kind == "alias" else canonical
