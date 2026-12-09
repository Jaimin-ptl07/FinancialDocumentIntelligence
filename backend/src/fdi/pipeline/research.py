"""Research sessions (S8, design §5.4 / §7.3F / §8.2, ADR-0013): saved
investigations an Invitee can reopen, extend and write Research reports from.

A session holds **Findings** (each with its Claims, Evidence ids and
verification status), an **Evidence snapshot** per cited Evidence (its text
and location as found, and the Report version -- so a Finding stays checkable
after the Report is re-ingested), and the **Metric** and **comparison**
results its runs computed, with their inputs.

How things get in:
* saving a Conversation as a session imports the Claims its answers carry
  (one Finding per answer) and attaches the Conversation, so every later
  answer in it is saved too;
* a run started in a session (`agent_run.research_session_id`) saves its
  Findings and results when it finishes (`record_run`, called by the
  supervisor's `record` step) -- idempotent by key, so a resumed run saves
  them once;
* a follow-up run receives the session's verified Claims as context, the
  same way Conversation memory works (`memory`).

Everything belongs to the Invitee who created the session: another
Invitee's is "not found", the same as none.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.core.research import (
    Finding,
    finding_of,
    message_finding_key,
    result_key,
    session_memory,
)
from fdi.modules.agents.domain.claims import claim_from_body
from fdi.modules.agents.domain.runtime import TERMINAL_RUN_STATUSES
from fdi.modules.agents.repositories.conversations import ConversationRepository
from fdi.modules.agents.runtime.runs import AgentRunService, RunNotFound, RunRejected
from fdi.modules.companies.models import Company
from fdi.modules.facts.domain.evidence import parse_evidence_id
from fdi.modules.retrieval import RetrievalService
from fdi.platform.db.models import (
    AgentToolInvocationRow,
    AnalyticsResultRow,
    ComparisonResultRow,
    EvidenceSnapshotRow,
    ResearchFindingRow,
    ResearchSessionRow,
)
from fdi.platform.db.research_repository import ResearchRepository

log = structlog.get_logger(__name__)

MAX_TITLE = 200
MAX_DESCRIPTION = 2_000
MAX_SNAPSHOT_CHARS = 20_000


class ResearchNotFound(RunNotFound):
    pass


def _title(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        raise RunRejected("a Research session needs a title")
    return cleaned[:MAX_TITLE]


@dataclass(frozen=True)
class Recorded:
    findings: int
    snapshots: int
    analytics: int
    comparisons: int


class ResearchService:
    """Stateless over the caller's session: the caller commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._s = session
        self._repo = ResearchRepository(session)

    # -- sessions --------------------------------------------------------------

    async def create(self, user_id: str, *, title: str, description: str = "",
                     company_id: str | None = None, conversation_id: str | None = None,
                     retrieval: RetrievalService | None = None) -> ResearchSessionRow:
        """A new session; saving a Conversation attaches it and imports what
        its answers established (one Finding per answer that carries Claims)."""
        if company_id is not None and await self._s.get(Company, company_id) is None:
            raise RunRejected(f"no Company {company_id}")
        conversation = None
        if conversation_id is not None:
            conversation = await ConversationRepository(self._s).get_for_user(
                conversation_id, user_id)
            if conversation is None:
                raise ResearchNotFound(f"conversation {conversation_id} not found")
            if await self._repo.for_conversation(conversation_id) is not None:
                raise RunRejected("this Conversation is already saved as a Research session")
            company_id = company_id or conversation.company_id
        row = await self._repo.create(
            user_id=user_id, title=_title(title),
            description=" ".join(description.split())[:MAX_DESCRIPTION],
            company_id=company_id, conversation_id=conversation_id)
        if conversation is not None:
            await self._import_conversation(row.id, conversation.id, retrieval)
        return row

    async def _import_conversation(self, session_id: str, conversation_id: str,
                                   retrieval: RetrievalService | None) -> None:
        messages = await ConversationRepository(self._s).messages(conversation_id, limit=500)
        questions = {m.run_id: m.text for m in messages if m.role == "user" and m.run_id}
        findings: list[Finding] = []
        for m in messages:
            if m.role != "assistant" or m.kind != "answer" or not m.claims:
                continue
            claims = [c for c in (claim_from_body(b) for b in m.claims) if c is not None]
            if claims:
                question = questions.get(m.run_id, "") if m.run_id else ""
                findings.append(finding_of(message_finding_key(m.id), question or m.text,
                                           m.text, "research", claims))
        await self.save_findings(session_id, None, findings, retrieval)

    async def get(self, session_id: str, user_id: str) -> ResearchSessionRow:
        row = await self._repo.get_for_user(session_id, user_id)
        if row is None:
            raise ResearchNotFound(f"research session {session_id} not found")
        return row

    async def list_for(self, user_id: str, *, company_id: str | None = None,
                       limit: int = 50) -> list[ResearchSessionRow]:
        return await self._repo.list_for_user(user_id, company_id=company_id, limit=limit)

    async def update(self, session_id: str, user_id: str, *, title: str | None = None,
                     description: str | None = None,
                     status: str | None = None) -> ResearchSessionRow:
        values: dict[str, object] = {}
        if title is not None:
            values["title"] = _title(title)
        if description is not None:
            values["description"] = " ".join(description.split())[:MAX_DESCRIPTION]
        if status is not None:
            if status not in ("active", "archived"):
                raise RunRejected("status is 'active' or 'archived'")
            values["status"] = status
        await self.get(session_id, user_id)
        if values:
            await self._repo.update(session_id, user_id, **values)
        return await self.get(session_id, user_id)

    async def delete(self, session_id: str, user_id: str) -> None:
        """Delete the session and everything saved in it. Runs still writing
        into it are cancelled first; finished runs stay, unlinked, as audit."""
        await self.get(session_id, user_id)
        from fdi.modules.agents.repositories.runs import AgentRunRepository  # no cycle at import

        for run in await AgentRunRepository(self._s).runs_for_research_session(session_id):
            if run.status not in TERMINAL_RUN_STATUSES:
                await AgentRunService.cancel(self._s, run.id, user_id)
        await self._repo.delete(session_id, user_id)

    async def ensure_conversation(self, session_id: str, user_id: str) -> str:
        """The Conversation a session is extended through, created (and
        attached) on first use."""
        row = await self.get(session_id, user_id)
        if row.conversation_id is not None:
            return row.conversation_id
        conversation = await ConversationRepository(self._s).create(
            user_id=user_id, title=row.title, company_id=row.company_id)
        await self._repo.update(session_id, user_id, conversation_id=conversation.id)
        return conversation.id

    # -- reading -----------------------------------------------------------------

    async def findings(self, session_id: str, user_id: str) -> list[ResearchFindingRow]:
        await self.get(session_id, user_id)
        return await self._repo.findings(session_id)

    async def finding(self, finding_id: str, user_id: str) -> ResearchFindingRow:
        row = await self._repo.finding_for_user(finding_id, user_id)
        if row is None:
            raise ResearchNotFound(f"finding {finding_id} not found")
        return row

    async def snapshots(self, session_id: str, user_id: str) -> list[EvidenceSnapshotRow]:
        await self.get(session_id, user_id)
        return await self._repo.snapshots(session_id)

    async def results(self, session_id: str, user_id: str
                      ) -> tuple[list[AnalyticsResultRow], list[ComparisonResultRow]]:
        await self.get(session_id, user_id)
        return await self._repo.analytics(session_id), await self._repo.comparisons(session_id)

    async def analytics_result(self, result_id: str, user_id: str) -> AnalyticsResultRow:
        row = await self._repo.analytics_for_user(result_id, user_id)
        if row is None:
            raise ResearchNotFound(f"analytics result {result_id} not found")
        return row

    async def comparison_result(self, result_id: str, user_id: str) -> ComparisonResultRow:
        row = await self._repo.comparison_for_user(result_id, user_id)
        if row is None:
            raise ResearchNotFound(f"comparison result {result_id} not found")
        return row

    async def memory(self, session_id: str) -> list[dict[str, object]]:
        """The verified Claims a run in this session starts from."""
        rows = await self._repo.findings(session_id)
        return session_memory([{"claims": r.claims} for r in rows])

    # -- writing (the runtime, idempotent) -----------------------------------------------

    async def save_findings(self, session_id: str, run_id: str | None,
                            findings: Sequence[Finding],
                            retrieval: RetrievalService | None) -> tuple[int, int]:
        """(new Findings, new snapshots). A Finding already saved under its
        key is left as it was."""
        saved = 0
        for f in findings:
            saved += await self._repo.add_finding(
                session_id=session_id, finding_key=f.key, run_id=run_id, title=f.title,
                description=f.description, type_=f.type.value, status=f.status.value,
                claims=f.claims, concepts=f.concepts, fiscal_years=f.fiscal_years,
                evidence_ids=f.evidence_ids)
        snapshots = 0
        if retrieval is not None:
            snapshots = await self.snapshot(
                session_id, retrieval, [i for f in findings for i in f.evidence_ids])
        if saved:
            await self._repo.touch(session_id)
        return saved, snapshots

    async def snapshot(self, session_id: str, retrieval: RetrievalService,
                       evidence_ids: Iterable[str]) -> int:
        """Snapshot every Evidence not yet snapshotted in this session: its
        content and location as found now. Evidence that no longer resolves
        is recorded as not found, so the gap is visible."""
        wanted = list(dict.fromkeys(evidence_ids))
        done = await self._repo.snapshotted(session_id, wanted)
        count = 0
        for evidence_id in wanted:
            if evidence_id in done:
                continue
            found = await retrieval.inspect(evidence_id) if parse_evidence_id(evidence_id) \
                else None
            if found is None:
                await self._repo.add_snapshot(
                    session_id=session_id, evidence_id=evidence_id, kind="unknown",
                    doc_id=None, doc_key=None, report_version=None, company_id=None,
                    fiscal_year=None, page=None, section=None, basis=None, location={},
                    content="", found=False)
            else:
                e = found.evidence
                cell = found.context.get("cell")
                location: dict[str, object] = {
                    "bounding_regions": [dict(r) for r in e.bounding_regions],
                    "table_index": e.table_index,
                }
                if isinstance(cell, Mapping):
                    location |= {"row_label": cell.get("row_label"),
                                 "column_header": cell.get("column_header")}
                await self._repo.add_snapshot(
                    session_id=session_id, evidence_id=evidence_id, kind=e.kind.value,
                    doc_id=e.report.doc_id, doc_key=e.report.doc_key,
                    report_version=e.report.version, company_id=e.report.company_id,
                    fiscal_year=e.report.fiscal_year, page=e.page, section=e.section,
                    basis=e.basis, location=location,
                    content=e.content[:MAX_SNAPSHOT_CHARS], found=True)
            count += 1
        return count

    async def save_results(self, session_id: str, run_id: str,
                           invocations: Sequence[AgentToolInvocationRow]) -> tuple[int, int]:
        """(new Metric results, new comparisons) from a run's successful
        `calculate_metric` and `compare` calls -- FDI's own computations,
        kept with their inputs."""
        analytics = comparisons = 0
        for inv in invocations:
            if inv.status != "completed" or not isinstance(inv.result, Mapping):
                continue
            if inv.tool == "calculate_metric":
                results = inv.result.get("results")
                for r in results if isinstance(results, list) else []:
                    if not isinstance(r, Mapping):
                        continue
                    company = r.get("company_id") or (inv.arguments or {}).get("company_id")
                    if not company:
                        continue
                    analytics += await self._repo.add_analytics(
                        session_id=session_id, run_id=run_id,
                        result_key=result_key(run_id, r.get("metric"), company,
                                              r.get("fiscal_year"), r.get("basis")),
                        metric=str(r.get("metric")), company_id=str(company),
                        fiscal_year=str(r.get("fiscal_year")), basis=str(r.get("basis")),
                        status=str(r.get("status")), value=_opt(r.get("value")),
                        unit=str(r.get("unit") or ""), formula=str(r.get("formula") or ""),
                        inputs=_list(r.get("inputs")), reasons=_list(r.get("reasons")),
                        warnings=_list(r.get("warnings")))
            elif inv.tool == "compare":
                body = inv.result
                comparisons += await self._repo.add_comparison(
                    session_id=session_id, run_id=run_id,
                    result_key=result_key(run_id, inv.step, inv.tool_call_id),
                    mode=str(body.get("mode")), measure_kind=str(body.get("measure_kind")),
                    measure=str(body.get("measure")), comparable=bool(body.get("comparable")),
                    subjects=[{k: v.get(k) for k in ("company_id", "fiscal_year", "basis")}
                              for v in _list(body.get("values")) if isinstance(v, Mapping)],
                    values=_list(body.get("values")), verdicts=_list(body.get("verdicts")),
                    reasons=_list(body.get("reasons")))
        return analytics, comparisons

    async def record_run(self, session_id: str, run_id: str, findings: Sequence[Finding],
                         invocations: Sequence[AgentToolInvocationRow],
                         retrieval: RetrievalService | None) -> Recorded:
        if await self._repo.get(session_id) is None:
            log.warning("research.session_gone", session_id=session_id, run_id=run_id)
            return Recorded(0, 0, 0, 0)
        found, snaps = await self.save_findings(session_id, run_id, findings, retrieval)
        analytics, comparisons = await self.save_results(session_id, run_id, invocations)
        return Recorded(found, snaps, analytics, comparisons)


def _opt(value: object) -> str | None:
    return None if value is None else str(value)


def _list(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []

