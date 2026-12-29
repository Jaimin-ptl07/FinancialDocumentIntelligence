"""The Extraction agent's tools (S8, design §4.3, Workflow A, ADR-0013).

Thin views over S3's services -- the agent never prompts a model to extract;
S3's engine does, and only for the Field x Report pairs its planner says are
missing or stale:

    list_extraction_schemas   SchemaService.list_all                read
    get_extraction_schema     SchemaService.version                 read
    add_extraction_field      SchemaService.create/add_field/publish  controlled write
    plan_extraction           ExtractionService.plan                read
    run_extraction            ExtractionService.create_run + execute_run
                                                                    controlled write;
                              Approval above the cost threshold, or when it would
                              overwrite a value the Invitee accepted or corrected
    get_extracted_values      ExtractionService.report_values       read

Writes are the calling Invitee's own (`env.user_id`) and idempotent: a
repeated `add_extraction_field` finds the Field it added, and a repeated
`run_extraction` (a resumed step) finds the run its first attempt created
(`agent_write`) and resumes it -- `execute_run` itself never pays twice.
"""

from collections.abc import Mapping, Sequence
from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field, StringConstraints

from fdi.modules.agents import EXTRACTION, Args, Gate, RegisteredTool, ToolEnv, ToolResult
from fdi.modules.agents.domain.runtime import WriteClass
from fdi.modules.extraction import (
    EngineDeps,
    ExtractionService,
    PlanView,
    ResultTable,
    SchemaService,
    VersionView,
    execute_run,
)
from fdi.modules.extraction.domain.value_checks import MODEL_VALUE
from fdi.modules.research.repository import ResearchRepository
from fdi.shared.llm.usage import EVAL_SOURCE_PREFIX

_Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
_Tag = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{1,31}$")]
_REVIEWED: Final = frozenset({"accepted", "corrected"})
MAX_PLAN_CELLS: Final = 60
_ONLY: Final = frozenset({EXTRACTION})


def _user(env: ToolEnv) -> str:
    if not env.user_id:
        raise RuntimeError("extraction tools act for an Invitee; the run has none")
    return env.user_id


def _fields(view: VersionView) -> list[dict[str, object]]:
    return [{"field_id": f.field_id, "name": f.name, "tag": f.tag, "origin": f.origin,
             "data_type": f.data_type, "group": f.group, "unit": f.unit}
            for f in view.fields]


def _plan_body(plan: PlanView) -> dict[str, object]:
    extract = [c for c in plan.cells if c.action == "extract"]
    return {
        "schema_id": plan.schema_id, "version": plan.version,
        "to_extract": len(extract), "to_reuse": sum(1 for c in plan.cells
                                                   if c.action == "reuse"),
        "model_calls": plan.model_calls, "max_model_calls": plan.max_model_calls,
        "by_reason": dict(plan.summary),
        "cells": [{"doc_id": c.doc_id, "field_id": c.field_id, "action": c.action,
                   "reason": c.reason} for c in plan.cells[:MAX_PLAN_CELLS]],
    }


def _values(table: ResultTable, field_ids: Sequence[str] | None) -> list[dict[str, object]]:
    by_id = {c.field_id: c for c in table.columns}
    wanted = set(field_ids) if field_ids else None
    rows: list[dict[str, object]] = []
    for r in table.rows:
        values = []
        for v in r.values:
            if wanted is not None and v.field_id not in wanted:
                continue
            col = by_id.get(v.field_id)
            ids = v.provenance.get("evidence_ids") if isinstance(v.provenance, Mapping) else None
            values.append({
                "field_id": v.field_id, "name": col.name if col else v.field_id,
                "tag": col.tag if col else None, "status": v.status, "value": v.value,
                "confidence": v.confidence, "basis": v.basis, "read_id": v.read_id,
                "page": v.provenance.get("page") if isinstance(v.provenance, Mapping) else None,
                "evidence_ids": [str(i) for i in ids] if isinstance(ids, list) else [],
                "stale": v.stale,
                # FDI replaced the model's cut-off number with the printed one
                **({MODEL_VALUE: v.provenance[MODEL_VALUE]}
                   if MODEL_VALUE in v.provenance else {}),
            })
        rows.append({"doc_id": r.doc_id, "doc_key": r.doc_key, "fiscal_year": r.fiscal_year,
                     "values": values})
    return rows


def _needs_review(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for r in rows:
        for v in r.get("values") or []:  # type: ignore[attr-defined]
            if isinstance(v, Mapping) and v.get("status") == "needs_review":
                out.append({"doc_id": r.get("doc_id"), "field_id": v.get("field_id"),
                            "tag": v.get("tag"), "read_id": v.get("read_id")})
    return out


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


class _NoArgs(Args):
    pass


async def _list_schemas(args: BaseModel, env: ToolEnv) -> ToolResult:
    schemas = await SchemaService(env.session, _user(env)).list_all()
    return ToolResult({"schemas": [{
        "schema_id": s.id, "name": s.name, "is_standard": s.is_standard,
        "owned_by_me": s.owned_by_me, "latest_version": s.latest_version,
        "field_count": s.field_count} for s in schemas]})


class GetSchemaArgs(Args):
    schema_id: _Id
    version: int | None = Field(default=None, ge=1)


async def _get_schema(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = GetSchemaArgs.model_validate(args)
    view = await SchemaService(env.session, _user(env)).version(a.schema_id, a.version)
    return ToolResult({"schema_id": view.schema_id, "version": view.summary.version,
                       "groups": [{"key": g.key, "title": g.title} for g in view.groups],
                       "fields": _fields(view)})


class AddFieldArgs(Args):
    schema_id: _Id = Field(description="the schema to add to; when it is not yours, your "
                                       "own copy of it is made first")
    field_name: Annotated[str, StringConstraints(min_length=2, max_length=120)] = Field(
        description="the Field's name, e.g. Capital expenditure")
    tag: _Tag = Field(description="the Field's tag, e.g. CAPEXP")
    group: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,32}$")] | None = None
    description: Annotated[str, StringConstraints(max_length=500)] = ""
    data_type: Literal["decimal", "integer", "string", "text", "boolean", "date"] = "decimal"


async def _own_schema_with(service: SchemaService, tag: str) -> VersionView | None:
    for s in await service.list_all():
        if s.owned_by_me and s.latest_version is not None:
            view = await service.version(s.id, None)
            if any(f.tag == tag for f in view.fields):
                return view
    return None


async def _add_field(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = AddFieldArgs.model_validate(args)
    user = _user(env)
    repo = ResearchRepository(env.session)
    if env.run_id and env.write_key:
        done = await repo.write_for(env.run_id, env.write_key)
        if done is not None:
            return ToolResult(dict(done.detail) | {"created": False})
    service = SchemaService(env.session, user)
    existing = await _own_schema_with(service, a.tag)
    if existing is not None:
        f = next(f for f in existing.fields if f.tag == a.tag)
        return ToolResult({"schema_id": existing.schema_id,
                           "version": existing.summary.version, "field_id": f.field_id,
                           "tag": a.tag, "created": False,
                           "note": "you already have this Field; nothing was changed"})
    base = await service.get(a.schema_id)
    if base.owned_by_me:
        schema_id = base.id
    else:
        copy = await service.create(name=f"{base.name} + {a.field_name}"[:200],
                                    description=f"Copy of {base.name} with {a.field_name}",
                                    copy_from=base.id)
        schema_id = copy.id
    draft = await service.draft(schema_id)
    field_body: dict[str, object] = {"name": a.field_name, "tag": a.tag,
                                     "data_type": a.data_type,
                                     "description": a.description}
    if a.group:
        field_body["group"] = a.group
    draft = await service.add_field(schema_id, revision=draft.revision, field=field_body)
    version = await service.publish(schema_id, revision=draft.revision,
                                    notes=f"Added {a.field_name} ({a.tag}) at the agent's "
                                          "request")
    added = next(f for f in version.fields if f.tag == a.tag)
    detail = {"schema_id": schema_id, "version": version.summary.version,
              "field_id": added.field_id, "tag": a.tag}
    if env.run_id and env.write_key:
        await repo.record_write(run_id=env.run_id, write_key=env.write_key,
                                kind="extraction_field", target_id=added.field_id,
                                detail=detail)
    return ToolResult(detail | {"created": True})


class PlanArgs(Args):
    schema_id: _Id
    report_ids: list[_Id] = Field(min_length=1, max_length=10)
    field_ids: list[_Id] | None = Field(
        default=None, max_length=200,
        description="the Fields to cover, by field_id or tag (default: every Field)")


async def _resolve(env: ToolEnv, schema_id: str, given: Sequence[str] | None
                   ) -> list[str] | None:
    """Field ids for what the model named: a field_id, or a tag of the
    schema's latest version. An unknown name is kept, so S3 refuses it by name."""
    if given is None:
        return None
    view = await SchemaService(env.session, _user(env)).version(schema_id, None)
    by_tag = {f.tag: f.field_id for f in view.fields if f.tag}
    ids = {f.field_id for f in view.fields}
    return list(dict.fromkeys(g if g in ids else by_tag.get(g, g) for g in given))


async def _plan(env: ToolEnv, a: PlanArgs, forced: Sequence[str] = ()) -> PlanView:
    return await ExtractionService(env.session, _user(env)).plan(
        schema_id=a.schema_id, version=None, report_ids=a.report_ids,
        field_ids=await _resolve(env, a.schema_id, a.field_ids),
        forced_field_ids=await _resolve(env, a.schema_id, forced) or [], client=env.extractor,
        pinned=env.pinned)


async def _plan_extraction(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = PlanArgs.model_validate(args)
    return ToolResult(_plan_body(await _plan(env, a)))


class RunArgs(PlanArgs):
    force_field_ids: list[_Id] = Field(
        default_factory=list, max_length=50,
        description="Fields (field_id or tag) to read again even when fresh (overwriting a "
                    "value the Invitee accepted or corrected needs their Approval)")


async def _reviewed(env: ToolEnv, a: RunArgs) -> list[dict[str, object]]:
    """Forced Fields whose current value the Invitee accepted or corrected."""
    forced = set(await _resolve(env, a.schema_id, a.force_field_ids) or [])
    if not forced:
        return []
    service = ExtractionService(env.session, _user(env))
    out: list[dict[str, object]] = []
    for doc_id in a.report_ids:
        table = await service.report_values(doc_id, schema_id=a.schema_id, version=None)
        for v in table.rows[0].values if table.rows else ():
            if v.field_id in forced and v.status in _REVIEWED:
                out.append({"doc_id": doc_id, "field_id": v.field_id, "status": v.status})
    return out


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


async def _run_gate(args: BaseModel, env: ToolEnv) -> Gate | None:
    a = RunArgs.model_validate(args)
    if env.run_id and env.write_key and await ResearchRepository(env.session).write_for(
            env.run_id, env.write_key) is not None:
        return None  # already started (and approved, if it had to be)
    reviewed = await _reviewed(env, a)
    if reviewed:
        fields = sorted({str(r["field_id"]) for r in reviewed})
        reports = sorted({str(r["doc_id"]) for r in reviewed})
        return Gate(action="overwrite_reviewed_values",
                    write_class=WriteClass.CONSEQUENTIAL_WRITE,
                    summary={"values": len(reviewed), "fields": fields, "reports": reports},
                    reason=f"Reading again would overwrite {_n(len(reviewed), 'value')} you "
                           "accepted or corrected.",
                    impact=f"{_n(len(reviewed), 'reviewed value')} in "
                           f"{_n(len(fields), 'Field')} across {_n(len(reports), 'Report')} "
                           "would be replaced by a new reading.")
    plan = await _plan(env, a, a.force_field_ids)
    cells = sum(1 for c in plan.cells if c.action == "extract")
    if cells > env.extraction_approval_cells:
        return Gate(action="run_extraction", write_class=WriteClass.CONTROLLED_WRITE,
                    summary={"cells": cells, "reports": len(a.report_ids),
                             "threshold": env.extraction_approval_cells},
                    reason=f"This extraction reads {_n(cells, 'value')}, more than the "
                           f"{env.extraction_approval_cells} FDI reads without asking.",
                    impact=f"{_n(cells, 'value')} to read from "
                           f"{_n(len(a.report_ids), 'Report')} in "
                           f"{_n(plan.model_calls, 'model call')}, at most "
                           f"{plan.max_model_calls} if replies leave values out.")
    return None


async def _run_extraction(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = RunArgs.model_validate(args)
    user = _user(env)
    if env.session_factory is None or env.extractor is None:
        return ToolResult({"error": "extraction is not configured on this worker"})
    service = ExtractionService(env.session, user)
    repo = ResearchRepository(env.session)
    run_id: str | None = None
    if env.run_id and env.write_key:
        done = await repo.write_for(env.run_id, env.write_key)
        run_id = done.target_id if done is not None else None
    plan: PlanView | None = None
    if run_id is None:
        plan = await _plan(env, a, a.force_field_ids)
        if not any(c.action == "extract" for c in plan.cells):
            # Everything is fresh: reuse it, read nothing, pay nothing.
            rows = await _report_rows(env, service, a)
            return ToolResult({"extraction_run_id": None, "status": "reused",
                               "plan": _plan_body(plan), "reports": rows,
                               "needs_review": _needs_review(rows)})
        run_id = await service.create_run(
            schema_id=a.schema_id, version=None, report_ids=a.report_ids,
            field_ids=await _resolve(env, a.schema_id, a.field_ids),
            forced_field_ids=await _resolve(env, a.schema_id, a.force_field_ids) or [])
        if env.run_id and env.write_key:
            await repo.record_write(run_id=env.run_id, write_key=env.write_key,
                                    kind="extraction_run", target_id=run_id)
        await env.session.commit()
    summary = await execute_run(
        run_id, session_factory=env.session_factory,
        deps=EngineDeps(store=env.store, embedder=env.embedder,
                        vector_store=env.vector_store, client=env.extractor,
                        pinned=env.pinned,
                        usage_source_prefix=EVAL_SOURCE_PREFIX if env.eval_run else ""))
    table = await service.results(run_id)
    rows = _values(table, await _resolve(env, a.schema_id, a.field_ids))
    return ToolResult({"extraction_run_id": run_id, "status": summary.get("status"),
                       "counts": summary.get("counts"),
                       "plan": _plan_body(plan) if plan is not None else None,
                       "reports": rows, "needs_review": _needs_review(rows)})


async def _report_rows(env: ToolEnv, service: ExtractionService, a: PlanArgs
                       ) -> list[dict[str, object]]:
    wanted = await _resolve(env, a.schema_id, a.field_ids)
    rows: list[dict[str, object]] = []
    for doc_id in a.report_ids:
        table = await service.report_values(doc_id, schema_id=a.schema_id, version=None)
        rows.extend(_values(table, wanted))
    return rows


async def _get_values(args: BaseModel, env: ToolEnv) -> ToolResult:
    a = PlanArgs.model_validate(args)
    rows = await _report_rows(env, ExtractionService(env.session, _user(env)), a)
    return ToolResult({"reports": rows, "needs_review": _needs_review(rows)})


def extraction_tools() -> list[RegisteredTool]:
    read, write = WriteClass.READ_ONLY, WriteClass.CONTROLLED_WRITE
    return [
        RegisteredTool("list_extraction_schemas",
                       "The Extraction schemas you can use: the standard one, and your own.",
                       _NoArgs, read, _ONLY, _list_schemas),
        RegisteredTool("get_extraction_schema",
                       "One schema version's Fields (field_id, name, tag, group).",
                       GetSchemaArgs, read, _ONLY, _get_schema),
        RegisteredTool("add_extraction_field",
                       "Add a Field to your own copy of a schema and publish it. Returns the "
                       "schema and field_id to extract with. Re-adding a tag you already "
                       "have changes nothing.",
                       AddFieldArgs, write, _ONLY, _add_field),
        RegisteredTool("plan_extraction",
                       "Which Field x Report pairs are missing or stale and would be read, "
                       "and which are reused. Reads nothing.",
                       PlanArgs, read, _ONLY, _plan_extraction),
        RegisteredTool("run_extraction",
                       "Extract the schema's Fields (or field_ids) from the Reports: only "
                       "missing or stale pairs are read; fresh ones are reused. Returns the "
                       "values and which need the Invitee's review.",
                       RunArgs, write, _ONLY, _run_extraction, gate=_run_gate,
                       timeout_s=None),
        RegisteredTool("get_extracted_values",
                       "The current Extracted values of a schema's Fields in the Reports.",
                       PlanArgs, read, _ONLY, _get_values),
    ]
