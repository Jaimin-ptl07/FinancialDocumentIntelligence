"""Support for the supervisor's whole-graph tests (S7): a Company with two
Fiscal years of Reports (statements, a note a statement line refers to,
projected Financial facts), and a scripted model that answers by ROLE --
which prompt it was sent, and for research which task -- so tasks that run in
parallel still get deterministic replies."""

from __future__ import annotations

import copy
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import text as sa_text

from fdi.modules.agents.domain.responses import AgentResponse, ToolCall
from fdi.modules.agents.prompts import (
    ANALYTICS,
    COMPARISON,
    EXTRACTION,
    PLAN,
    REPORT,
    RESEARCH,
    SYNTHESIZE,
    UNDERSTAND,
    VERIFY,
)
from fdi.modules.facts import FinancialFactService
from fdi.modules.facts.domain.evidence import ref_for_fog_node
from fdi.shared.llm.call import CallMeta, require_meta
from fdi.shared.llm.pricing import LlmCallUsage
from tests.integration.financial_fixtures import (
    SCHEMA,
    Seeded,
    _artifacts,
    acme_specs,
    put_artifact,
    seed_company,
)

NOTE_TEXT = ("24. Other income\nOther income rose to ₹4,402 crore, mainly on higher "
             "interest income from treasury investments as yields rose.")


@dataclass(frozen=True)
class Acme:
    company_id: str
    name: str
    doc_2026: str
    doc_2025: str

    def fact(self, tag: str, doc: str | None = None) -> str:
        return f"{doc or self.doc_2026}:fact:consolidated:{tag}"

    @property
    def other_income_line(self) -> str:
        ref = ref_for_fog_node(self.doc_2026, "li:st:consolidated:profit_and_loss:r1")
        assert ref is not None
        return ref.id

    @property
    def note(self) -> str:
        return f"{self.doc_2026}:note:consolidated:24"


async def seed_acme(session_factory, store, *, name: str = "ACME") -> Acme:  # type: ignore[no-untyped-def]
    specs = acme_specs()
    chosen = {"2026": specs["2026"], "2025": specs["2025"]}
    async with session_factory() as s:
        await FinancialFactService(session=s, store=store, formulas_schema=SCHEMA) \
            .seed_concepts(SCHEMA)
        await s.commit()
        seeded: Seeded = await seed_company(s, store, chosen, name=name)
        company = (await s.execute(sa_text(
            "SELECT name FROM company WHERE id = :id"), {"id": seeded.company_id})).scalar_one()
    doc = seeded.docs["2026"]
    # The FY2025-26 Report's "Other income" line refers to note 24.
    arts = _artifacts(doc, chosen["2026"])
    ocr = copy.deepcopy(dict(arts["ocr"]))
    start = len(str(ocr["content"]))
    ocr["content"] = str(ocr["content"]) + "\n" + NOTE_TEXT
    fog = copy.deepcopy(dict(arts["fog_objects"]))
    region = fog["bases"]["consolidated"]  # type: ignore[index]
    region["notes"] = [{"id": "nt:consolidated:24", "ref": "24", "title": "Other income",
                        "start_offset": start + 1, "end_offset": start + 1 + len(NOTE_TEXT),
                        "page": 30, "table_indices": []}]
    region["edges"] = [{"type": "REFERENCES", "source": "li:st:consolidated:profit_and_loss:r1",
                        "target": "nt:consolidated:24"}]
    async with session_factory() as s:
        await put_artifact(s, store, doc, "ocr", ocr)
        await put_artifact(s, store, doc, "fog_objects", fog)
        # A projection reads what the latest reasoning was made from.
        await put_artifact(s, store, doc, "fog_mapping", arts["fog_mapping"])
        await put_artifact(s, store, doc, "fog_reason", arts["fog_reason"])
        await s.commit()
    for d in seeded.docs.values():
        async with session_factory() as s:
            await FinancialFactService(session=s, store=store, formulas_schema=SCHEMA).project(d)
    return Acme(seeded.company_id, str(company), doc, seeded.docs["2025"])


def usage(tokens: int = 100) -> LlmCallUsage:
    return LlmCallUsage(model="gpt-test", input_tokens=tokens, output_tokens=10, duration_ms=1)


def reply(body: Mapping[str, object], tokens: int = 100) -> AgentResponse:
    return AgentResponse(content=json.dumps(body), usage=usage(tokens))


def text(content: str, tokens: int = 100) -> AgentResponse:
    return AgentResponse(content=content, usage=usage(tokens))


def call(name: str, tokens: int = 100, call_id: str = "c1", **arguments: object
         ) -> AgentResponse:
    return AgentResponse(tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
                         usage=usage(tokens))


Reply = Callable[[list[dict[str, object]]], AgentResponse]


def last_tool_result(messages: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """The last tool result the model was sent, unwrapped from its data block."""
    content = str(next(m for m in reversed(messages) if m.get("role") == "tool")["content"])
    body = content.removeprefix("<report_data>").removesuffix("</report_data>").strip()
    return dict(json.loads(body))


class RoleAgent:
    """Answers each call from the script for its role. A specialist's
    script may be keyed by a substring of its task description
    (`"research:<substr>"`, `"analytics:<substr>"`, ...). An unscripted call
    fails loudly (AssertionError), as FakeAgentClient does."""

    _ROLES = {UNDERSTAND.text[:40]: "understand", PLAN.text[:40]: "plan",
              RESEARCH.text[:40]: "research", VERIFY.text[:40]: "verify",
              SYNTHESIZE.text[:40]: "synthesize", EXTRACTION.text[:40]: "extraction",
              ANALYTICS.text[:40]: "analytics", COMPARISON.text[:40]: "comparison",
              REPORT.text[:40]: "reporting"}
    _TASKED = frozenset({"research", "extraction", "analytics", "comparison"})

    def __init__(self, script: Mapping[str, Sequence[AgentResponse | Reply]]) -> None:
        self._script = {k: list(v) for k, v in script.items()}
        self._lock = threading.Lock()
        self.calls: list[tuple[str, list[dict[str, object]], list[dict[str, object]]]] = []
        self.metas: list[tuple[str, CallMeta]] = []
        # (role, require_tool) per call: whether that turn had to call a tool.
        self.required: list[tuple[str, bool]] = []

    def _role(self, messages: list[dict[str, object]]) -> str:
        system = str(messages[0].get("content", ""))
        for prefix, role in self._ROLES.items():
            if system.startswith(prefix[:30]):
                if role not in self._TASKED:
                    return role
                task = json.loads(str(messages[1]["content"])).get("task", "")
                for key in self._script:
                    if key.startswith(f"{role}:") and key[len(role) + 1:] in task:
                        return key
                return role
        return "plan" if "plan an investigation" in system else "unknown"

    def complete(self, messages, tools, *, meta=None, require_tool=False):  # type: ignore[no-untyped-def]
        role = self._role(messages)
        checked = require_meta(meta)  # #102: every call says what it is
        with self._lock:
            self.metas.append((role, checked))
            self.calls.append((role, copy.deepcopy(messages), list(tools)))
            self.required.append((role, require_tool))
            queue = self._script.get(role)
            if not queue:
                raise AssertionError(f"RoleAgent: no scripted reply left for {role!r}")
            item = queue.pop(0)
        # A callable reply is built from what the model was sent (a tool's
        # result the scripted findings must quote exactly).
        return item(messages) if callable(item) else item

    def roles(self) -> list[str]:
        return [r for r, _, _ in self.calls]
