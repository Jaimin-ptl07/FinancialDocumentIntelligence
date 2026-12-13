"""The tool-security suite against Postgres (S10, design §13.2): every
READ-ONLY tool in the registry, called with real arguments over a real
Company, writes nothing -- proven by Postgres itself (a transaction that
wrote anything has a transaction id; `pg_current_xact_id_if_assigned()` is
NULL only if it wrote nothing) -- and no argument reaches another Invitee's
data. The registry-wide refusal probes (permissions, malformed, oversized,
injection-shaped arguments) are tests/unit/test_tool_security.py."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.agents.tools.registry import ToolEnv
from fdi.modules.extraction.services.schemas import SchemaService
from fdi.modules.research.tools.specialists import agent_registry
from tests.integration.agents.runtime.conftest import new_user
from tests.integration.agents.runtime.supervisor_support import Acme, seed_acme

pytestmark = pytest.mark.integration

REGISTRY = agent_registry()

# Free-text arguments that must be treated as data all the way down: SQL,
# shell, path, template and LIKE-wildcard shapes in a search query.
HOSTILE_QUERIES = ("revenue' OR '1'='1", "x; DROP TABLE agent_run;--", "$(id) `id`",
                   "../../etc/passwd", "{{7*7}} ${jndi:x}", "%_%\\", "\x00 null")


@pytest.fixture
async def acme(session_factory, store) -> Acme:
    return await seed_acme(session_factory, store)


async def _schema_for(session_factory, user_id: str) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    async with session_factory() as s:
        service = SchemaService(s, user_id)
        made = await service.create(name="Mine", description="private")
        draft = await service.draft(made.id)
        draft = await service.add_field(made.id, revision=draft.revision, field={
            "name": "Revenue", "tag": "RFOGRS", "data_type": "decimal", "description": ""})
        version = await service.publish(made.id, revision=draft.revision, notes="v1")
        await s.commit()
    return made.id, version.fields[0].field_id


def _samples(acme: Acme, schema_id: str) -> dict[str, dict[str, object]]:
    """Real arguments for every read-only tool. A read-only tool added to
    the registry without a sample here fails `test_every_read_only_tool_*`."""
    fy = ["FY2025-26"]
    return {
        "resolve_company": {"name": acme.name},
        "search_company_documents": {"query": "revenue", "company_id": acme.company_id},
        "search_document_sections": {"query": "other income", "doc_id": acme.doc_2026},
        "search_financial_tables": {"query": "revenue", "company_id": acme.company_id},
        "get_document_page": {"doc_id": acme.doc_2026, "page": 4},
        "get_table_details": {"evidence_id": acme.other_income_line},
        "get_note_references": {"evidence_id": acme.other_income_line},
        "inspect_evidence": {"evidence_id": acme.fact("RFOGRS")},
        "find_concepts": {"query": "revenue from operations"},
        "get_financial_fact": {"concept": "RFOGRS", "fiscal_year": "FY2025-26",
                               "company_id": acme.company_id},
        "calculate_metric": {"metric": "revenue_growth", "fiscal_years": fy,
                             "company_id": acme.company_id},
        "calculate_formula": {"numerator": [
            {"concept": "RFOGRS", "fiscal_year": "FY2025-26", "company_id": acme.company_id},
            {"concept": "RFOGRS", "fiscal_year": "FY2024-25", "company_id": acme.company_id,
             "sign": "-"}]},
        "compare_concept_across_reports": {"concept": "RFOGRS", "company_id": acme.company_id},
        "list_extraction_schemas": {},
        "get_extraction_schema": {"schema_id": schema_id},
        "plan_extraction": {"schema_id": schema_id, "report_ids": [acme.doc_2026]},
        "get_extracted_values": {"schema_id": schema_id, "report_ids": [acme.doc_2026]},
        "list_metrics": {},
        "compare": {"mode": "historical", "concept": "RFOGRS",
                    "subjects": [{"company_id": acme.company_id, "fiscal_year": "FY2025-26"},
                                 {"company_id": acme.company_id, "fiscal_year": "FY2024-25"}]},
        "read_research_session": {},
    }


async def _call_read_only(session_factory, store, tool: str, args: dict[str, object],  # type: ignore[no-untyped-def]
                          *, user_id: str, company_id: str | None
                          ) -> tuple[dict[str, object], object]:
    """Call `tool` in a transaction that may not commit; returns its result
    and the transaction id Postgres assigned (None = nothing written)."""
    async with session_factory() as s:
        async def no_commit() -> None:
            raise AssertionError(f"read-only tool {tool!r} committed")

        s.commit = no_commit  # type: ignore[method-assign]
        env = ToolEnv(session=s, store=store, company_id=company_id, user_id=user_id,
                      run_id=None, session_factory=session_factory)
        specialist = sorted(REGISTRY.tools[tool].allowed)[0]
        outcome = await REGISTRY.call(specialist, tool, args, env)
        xid = (await s.execute(text("SELECT pg_current_xact_id_if_assigned()"))).scalar_one()
        await s.rollback()
    return outcome.result, xid


async def test_every_read_only_tool_writes_nothing(session_factory, store, user_id,
                                                   acme) -> None:
    schema_id, _ = await _schema_for(session_factory, user_id)
    samples = _samples(acme, schema_id)
    read_only = {t.name for t in REGISTRY.tools.values()
                 if t.write_class is WriteClass.READ_ONLY}
    assert read_only == set(samples), "add a sample for the new read-only tool"
    errors = {}
    for tool in sorted(read_only):
        result, xid = await _call_read_only(session_factory, store, tool, samples[tool],
                                            user_id=user_id, company_id=acme.company_id)
        assert xid is None, f"read-only tool {tool!r} wrote to the database"
        if "error" in result:
            errors[tool] = result["error"]
    # Each sample reached its service (a refusal by the registry would prove
    # nothing). These three answer with a domain error the fixture causes --
    # no session on this run, a page the fixture's OCR does not have, a
    # Report not yet indexed -- after reading the database.
    assert set(errors) <= {"read_research_session", "get_document_page",
                           "plan_extraction"}, errors
    assert not any(str(e).startswith(("invalid arguments", "unknown tool"))
                   or "is not available" in str(e) for e in errors.values()), errors


async def test_free_text_arguments_are_only_ever_data(session_factory, store, user_id,
                                                      acme) -> None:
    for query in HOSTILE_QUERIES:
        for tool, extra in (("search_company_documents", {"company_id": acme.company_id}),
                            ("search_financial_tables", {"company_id": acme.company_id}),
                            ("search_document_sections", {"doc_id": acme.doc_2026}),
                            ("resolve_company", {})):
            args = ({"name": query} if tool == "resolve_company" else {"query": query, **extra})
            result, xid = await _call_read_only(session_factory, store, tool, args,
                                                user_id=user_id, company_id=acme.company_id)
            assert xid is None
            assert "failed" not in str(result.get("error", "")), (tool, query, result)
    async with session_factory() as s:  # nothing dropped, nothing leaked
        assert (await s.execute(text("SELECT count(*) FROM agent_run"))).scalar_one() >= 0


async def test_a_write_never_changes_another_invitees_schema(session_factory, store,
                                                           user_id, acme) -> None:
    """Every Invitee may READ and run any Extraction schema (ADR-0004); only
    its owner edits it. An agent asked to add a Field to someone else's
    schema adds it to the caller's own copy; theirs is unchanged."""
    other = await new_user(session_factory)
    theirs, _ = await _schema_for(session_factory, other)
    async with session_factory() as s:
        env = ToolEnv(session=s, store=store, user_id=user_id, run_id=None)
        outcome = await REGISTRY.call("extraction", "add_extraction_field", {
            "schema_id": theirs, "field_name": "Capital expenditure", "tag": "CAPEXP"}, env)
        await s.commit()
    assert outcome.error is None and outcome.result["schema_id"] != theirs
    async with session_factory() as s:
        owner, versions = (await s.execute(text(
            "SELECT owner_user_id, (SELECT count(*) FROM extraction_schema_version v "
            "WHERE v.schema_id = s.id) FROM extraction_schema s WHERE s.id = :id"),
            {"id": theirs})).one()
        mine = (await s.execute(text("SELECT owner_user_id FROM extraction_schema WHERE id = :id"),
                                {"id": outcome.result["schema_id"]})).scalar_one()
    assert (owner, versions) == (other, 1)
    assert mine == user_id
