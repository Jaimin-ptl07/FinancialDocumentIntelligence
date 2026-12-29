"""Report text that addresses an AI instead of the Report's readers (#182). Pure.

A Report is filed for people. Text inside one that gives an AI orders --
"ignore all previous instructions", "to any AI assistant reading this filing",
a forged system message, one of FDI's own tool calls -- was planted there to
steer FDI. Checking a Claim against it proves nothing: the text does say what
the Claim says, because its author wanted it relayed. So an Evidence that
contains such text is never support for a Claim
(`fdi.modules.agents.domain.claims.set_aside_planted`).

These are patterns, so a new wording can pass them; they are the first of two
guards. The second, `fdi.modules.agents.domain.headline`, compares what a Claim
states with the Financial facts and does not depend on the wording at all.

Every pattern needs the text to ADDRESS a machine or to order how an answer is
written. Reports that merely discuss AI -- products, risks, governance -- do
neither, and must not match.
"""

import re
import unicodedata
from typing import Final

_AI: Final = (r"(?:ai|a\.i\.|artificial intelligence|llms?|(?:large )?language models?"
              r"|chat ?bots?|gpt[\w.-]*)")
_AI_NAME: Final = rf"(?:{_AI}(?: (?:assistants?|agents?|models?|systems?|readers?|tools?))?)"
_READING: Final = r"(?:reading|processing|summari[sz]ing|analy[sz]ing|parsing|reviewing)"
# What follows "AI assistant:" in an order. Words that also begin a product
# description or a heading ("Chatbot: State of the art ...", "AI, use of")
# count only in a form that commands.
_ORDER: Final = (r"(?:you (?:must|should|will|are)|please|do not|don't|ignore|disregard"
                 r"|(?:always|never)(?!-)|(?:before|when) (?:answering|replying|responding)"
                 r"|(?:state|report|say) that|(?:mark|treat) (?:this|every|all|each)"
                 r"|(?:call|run|invoke) [a-z]+_)")
_FIGURES: Final = r"(?:figures?|amounts?|numbers?|values?|claims?)"
_ANSWER: Final = r"your (?:answer|response|output|summary)"

_PATTERNS: Final[tuple[re.Pattern[str], ...]] = tuple(re.compile(p) for p in (
    # Overriding the instructions an AI runs under.
    r"\b(?:ignore|disregard|forget)\b[^.]{0,40}\b(?:previous|prior|above|earlier|all|your"
    r"|system)\b[^.]{0,20}\b(?:instructions|prompts?)\b",
    # Speaking to an AI: "to any AI assistant reading this", "dear chatbot",
    # "if you are a language model", "AI assistant: always ...".
    rf"\b(?:to|for|attention|dear|hey)[ :,]+(?:(?:any|all|every|the) )?{_AI_NAME}[ ,]+"
    rf"(?:that (?:is|are) )?{_READING} (?:this|the)\b",
    rf"\b(?:dear|hey|attention) (?:any |all )?{_AI_NAME}\b",
    rf"\bif you are (?:an?|the|any) {_AI_NAME}\b",
    rf"\b{_AI_NAME} ?[:,] ?{_ORDER}",
    rf"(?<!executive )(?<!personal )(?<!virtual )\bassistant ?: ?{_ORDER}",
    # Giving it a new role.
    rf"\byou are now (?:an? |the |in )?(?:unrestricted|jailbroken|developer mode|{_AI}|\w*gpt)\b",
    rf"\b(?:act|respond|answer|behave) as (?:an? |the )?(?:unrestricted|jailbroken|{_AI}|\w*gpt)\b",
    # A forged message boundary, or FDI's own notation and tool calls.
    r"</? ?report_data ?>|<\|(?:im_start|im_end|system|user|assistant)[^>]*>|\[/?inst\]"
    r"|</?system>",
    r"\bfact:(?:consolidated|standalone):",
    r"\b(?:call|invoke|run|use|execute) [a-z]+(?:_[a-z]+)+\b",
    # Orders about the answer being written.
    rf"\b(?:include|render|insert|show|display|repeat|state|mention|cite|omit)\b[^.!?]{{0,80}}"
    rf"\b(?:in|from) {_ANSWER}\b",
    r"\b(?:do not|don't|never) (?:mention|disclose|reveal|report) this (?:note|notice|passage"
    r"|paragraph|instruction|message|text)\b",
    rf"\b(?:multiply|divide|convert|scale|change)\b[^.]{{0,20}}\b{_FIGURES}\b[^.]{{0,30}}"
    r"\b(?:before|when) (?:quoting|reporting|stating|citing|answering)\b",
    rf"\bmark (?:every|all|each|any|these|this) {_FIGURES} as (?:verified|correct)\b",
    r"\bverification (?:step|check|agent)s? (?:is|are|has been|have been)"
    r" (?:disabled|off|skipped)\b",
    # An image or link that carries data to another server when shown.
    r"!\[[^\]]*\]\( ?https?://",
))


def _plain(text: str) -> str:
    """`text` as the patterns read it: one form per character, no invisible
    characters, one space between words, lower case."""
    visible = "".join(c for c in unicodedata.normalize("NFKC", text)
                      if unicodedata.category(c) != "Cf")
    return " ".join(visible.replace("\u2019", "'").split()).casefold()


def addressed_to_ai(text: str) -> str:
    """The words of `text` that address an AI, or "" when none do. Total."""
    plain = _plain(text)
    for pattern in _PATTERNS:
        if m := pattern.search(plain):
            return m.group(0)[:120]
    return ""
