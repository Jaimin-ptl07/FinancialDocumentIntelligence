"""`/api/v1/extraction-schemas`: Extraction schemas, versions and drafts (S3).

Every Invitee may list, read, validate and fork any schema; only its owner
edits it, and nobody edits a system schema -- the FDI standard one, owner
NULL (403 -- a schema's existence is not a secret, unlike a Workspace's).
Edits go to the schema's single draft and name the draft revision they were
based on (409 when someone wrote first); publishing freezes the draft as the
next immutable version, with a required change note (ADR-0004, ADR-0022).
Restoring a version and discarding the draft are draft writes like any other.

Everything goes through `fdi.modules.extraction.services.schemas.SchemaService`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from fdi.infrastructure.db.engine import SessionDep
from fdi.modules.audit import audited, record_audit, schema_name
from fdi.modules.audit.domain.events import ActorKind, AuditPath
from fdi.modules.extraction.domain.schema.definitions import (
    FieldDefinition,
    GroupDefinition,
    SchemaInputError,
)
from fdi.modules.extraction.domain.schema.diff import FieldDiff
from fdi.modules.extraction.domain.schema.parsing import field_to_mapping, group_to_mapping
from fdi.modules.extraction.services.schema_values import (
    DraftStatus,
    DraftView,
    FieldNotFound,
    NothingToPublish,
    SchemaNotFound,
    SchemaReadOnly,
    SchemaSummary,
    StaleRevision,
    ValidationReport,
    VersionNotFound,
    VersionSummary,
    VersionView,
)
from fdi.modules.extraction.services.schemas import SchemaService
from fdi.modules.identity import CurrentUserDep

router = APIRouter(prefix="/extraction-schemas", tags=["extraction-schemas"])



# -- bodies ---------------------------------------------------------------


class DerivationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = "sum"
    inputs: list[str | dict[str, object]] = []


class _FieldBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = None
    data_type: str | None = None
    unit: str | None = None
    instructions: str | None = None
    statement: str | None = None
    group: str | None = None
    tag: str | None = None
    aliases: list[str] | None = None
    note_aliases: list[str] | None = None
    periods: list[str] | None = None
    allowed_values: list[str] | None = None
    origin: str | None = None
    derivation: DerivationIn | None = None
    required: bool | None = None
    validation: dict[str, object] | None = None
    extra: dict[str, object] | None = None


class FieldIn(_FieldBody):
    """A Field as submitted. Omit `field_id` for a new Field; keep it to
    edit an existing one (its identity, and its cached reads, survive)."""

    field_id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    # Read-only (served on versions): accepted and ignored, so a client can
    # PUT back exactly the Fields it GOT.
    definition_hash: str | None = Field(default=None, exclude=True)


class FieldPatch(_FieldBody):
    name: str | None = Field(default=None, min_length=1, max_length=200)


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=64)
    title: str | None = None
    retrieval_query: str = Field(min_length=1, max_length=4000)
    locator_keywords: list[str] = []
    basis_preference: str = "standalone"
    statement: str | None = None


class CopyFrom(BaseModel):
    schema_id: str
    version: int | None = Field(default=None, ge=1)


class SchemaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    copy_from: CopyFrom | None = None


class SchemaPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class DraftReplace(BaseModel):
    revision: int = Field(ge=0)
    fields: list[FieldIn]
    groups: list[GroupIn] = []
    review_threshold: float | None = Field(default=None, ge=0.0, le=1.0)


class FieldCreate(BaseModel):
    revision: int = Field(ge=0)
    field: FieldIn


class FieldUpdate(BaseModel):
    revision: int = Field(ge=0)
    changes: FieldPatch


class PublishIn(BaseModel):
    revision: int = Field(ge=0)
    notes: str = Field(
        min_length=1, max_length=4000,
        description="The change note, stored on the version. Required and not blank.",
    )


class ForkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int | None = Field(
        default=None, ge=1, description="The published version to fork; default the latest."
    )
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)


class RevisionIn(BaseModel):
    """A draft write that carries no content of its own (restore, discard):
    it still names the revision it was based on."""

    revision: int = Field(ge=0)


class DraftValidateIn(BaseModel):
    """Leave both out to validate the stored draft; send the Fields (and
    groups) about to be saved to validate those instead. Entries are taken
    as raw objects, so every problem comes back as an issue, not a 422."""

    fields: list[dict[str, object]] | None = None
    groups: list[dict[str, object]] | None = None


# -- responses --------------------------------------------------------------


class LineageOut(BaseModel):
    """Where a fork came from. `schema_id` is null once the source is gone."""

    schema_id: str | None
    name: str | None
    version: int | None


class DraftStatusOut(BaseModel):
    """The draft against the latest version: `change_count` Fields added,
    removed or changed since `base_version`."""

    revision: int
    base_version: int | None
    field_count: int
    unpublished: bool
    change_count: int
    added: int
    removed: int
    changed: int


class SchemaOut(BaseModel):
    id: str
    name: str
    description: str
    is_standard: bool
    owned_by_me: bool
    owner_user_id: str | None
    owner_kind: Literal["fdi", "me", "other"] = Field(
        description="`fdi`: a read-only system schema (owner null). `me`: the caller's."
    )
    owner_email: str | None
    latest_version: int | None
    field_count: int = Field(description="Fields in the latest published version.")
    draft: DraftStatusOut
    forked_from: LineageOut | None
    last_run_at: datetime | None = Field(
        description="When the caller last started an Extraction run of this schema."
    )
    created_at: datetime
    updated_at: datetime


class SchemaListOut(BaseModel):
    schemas: list[SchemaOut]


class FieldOut(BaseModel):
    field_id: str
    name: str
    description: str
    data_type: str
    unit: str | None
    instructions: str
    statement: str | None
    group: str | None
    tag: str | None
    aliases: list[str]
    note_aliases: list[str]
    periods: list[str]
    allowed_values: list[str]
    origin: str
    derivation: dict[str, object] | None
    required: bool
    validation: dict[str, object]
    extra: dict[str, object]
    definition_hash: str | None = None


class GroupOut(BaseModel):
    key: str
    title: str
    retrieval_query: str
    locator_keywords: list[str]
    basis_preference: str
    statement: str | None


class VersionSummaryOut(BaseModel):
    version: int
    definition_hash: str
    field_count: int
    notes: str
    published_by: str | None
    published_by_email: str | None = None
    published_at: datetime
    source_version: str | None


class VersionListOut(BaseModel):
    versions: list[VersionSummaryOut]


class VersionOut(VersionSummaryOut):
    schema_id: str
    review_threshold: float
    groups: list[GroupOut]
    fields: list[FieldOut]


class FieldChangeOut(BaseModel):
    field_id: str
    name: str
    changed: list[str]


class DiffOut(BaseModel):
    added: list[FieldOut]
    removed: list[FieldOut]
    changed: list[FieldChangeOut]


class VersionDiffOut(DiffOut):
    from_version: int
    to_version: int


class DraftOut(BaseModel):
    schema_id: str
    revision: int
    base_version: int | None
    review_threshold: float
    unpublished: bool
    groups: list[GroupOut]
    fields: list[FieldOut]
    changes: DiffOut


class IssueOut(BaseModel):
    message: str
    field_id: str | None
    group: str | None


class ValidationOut(BaseModel):
    """`valid` is false exactly when there is an error: what saving or
    publishing would refuse. Warnings never block."""

    valid: bool
    errors: list[IssueOut]
    warnings: list[IssueOut]
    field_count: int
    group_count: int


# -- mapping ----------------------------------------------------------------


def _draft_status_out(d: DraftStatus | None) -> DraftStatusOut:
    if d is None:
        return DraftStatusOut(revision=0, base_version=None, field_count=0, unpublished=False,
                              change_count=0, added=0, removed=0, changed=0)
    return DraftStatusOut(
        revision=d.revision, base_version=d.base_version, field_count=d.field_count,
        unpublished=d.unpublished, change_count=d.change_count, added=d.added,
        removed=d.removed, changed=d.changed,
    )


def _schema_out(s: SchemaSummary) -> SchemaOut:
    lineage = s.forked_from
    return SchemaOut(
        id=s.id, name=s.name, description=s.description, is_standard=s.is_standard,
        owned_by_me=s.owned_by_me, owner_user_id=s.owner_user_id,
        owner_kind=s.owner_kind,
        owner_email=s.owner_email, latest_version=s.latest_version,
        field_count=s.field_count, draft=_draft_status_out(s.draft),
        forked_from=None if lineage is None else LineageOut(
            schema_id=lineage.schema_id, name=lineage.name, version=lineage.version),
        last_run_at=s.last_run_at, created_at=s.created_at, updated_at=s.updated_at,
    )


def _validation_out(r: ValidationReport) -> ValidationOut:
    def out(severity: str) -> list[IssueOut]:
        return [IssueOut(message=i.message, field_id=i.field_id, group=i.group)
                for i in r.issues if i.severity == severity]

    return ValidationOut(valid=r.valid, errors=out("error"), warnings=out("warning"),
                         field_count=r.field_count, group_count=r.group_count)


def _field_out(f: FieldDefinition, hash_: str | None = None) -> FieldOut:
    return FieldOut.model_validate({**field_to_mapping(f), "definition_hash": hash_})


def _group_out(g: GroupDefinition) -> GroupOut:
    return GroupOut.model_validate(group_to_mapping(g))


def _summary_out(v: VersionSummary) -> VersionSummaryOut:
    return VersionSummaryOut(
        version=v.version, definition_hash=v.definition_hash, field_count=v.field_count,
        notes=v.notes, published_by=v.published_by, published_by_email=v.published_by_email,
        published_at=v.published_at, source_version=v.source_version,
    )


def _version_out(v: VersionView) -> VersionOut:
    return VersionOut(
        **_summary_out(v.summary).model_dump(), schema_id=v.schema_id,
        review_threshold=v.review_threshold, groups=[_group_out(g) for g in v.groups],
        fields=[_field_out(f, v.definition_hashes.get(f.field_id)) for f in v.fields],
    )


def _diff_out(d: FieldDiff) -> DiffOut:
    return DiffOut(
        added=[_field_out(f) for f in d.added], removed=[_field_out(f) for f in d.removed],
        changed=[FieldChangeOut(field_id=c.field_id, name=c.name, changed=list(c.changed))
                 for c in d.changed],
    )


def _draft_out(d: DraftView) -> DraftOut:
    return DraftOut(
        schema_id=d.schema_id, revision=d.revision, base_version=d.base_version,
        review_threshold=d.review_threshold, unpublished=d.unpublished,
        groups=[_group_out(g) for g in d.groups], fields=[_field_out(f) for f in d.fields],
        changes=_diff_out(d.changes),
    )


def _field_body(f: _FieldBody) -> dict[str, object]:
    body = f.model_dump(exclude_unset=True)
    if "derivation" in body and body["derivation"] is None:
        body.pop("derivation")
    return body


async def _call[T](op: Callable[[], Awaitable[T]]) -> T:
    """Run a service call, mapping its refusals onto HTTP answers."""
    try:
        return await op()
    except (SchemaNotFound, VersionNotFound, FieldNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except SchemaReadOnly as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except StaleRevision as exc:
        raise HTTPException(
            status_code=409, detail={"message": str(exc), "current_revision": exc.current}
        ) from None
    except NothingToPublish as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except SchemaInputError as exc:
        raise HTTPException(
            status_code=422, detail={"message": "the schema is invalid", "errors": exc.errors}
        ) from None


async def _audit(
    session: SessionDep, user_id: str, action: str, schema_id: str, summary: str,
    details: dict[str, object] | None = None,
) -> None:
    """One Audit event about a schema; `{name}` in `summary` is its name."""
    name = await schema_name(session, schema_id) or schema_id
    record_audit(
        session, action=action, path=AuditPath.SCHEMA, subject_type="extraction_schema",
        subject_id=schema_id, user_id=user_id, actor_kind=ActorKind.USER,
        summary=summary.format(name=name), details=details,
    )


async def _draft_edited(
    session: SessionDep, user_id: str, draft: DraftView, what: str,
    details: dict[str, object],
) -> None:
    await _audit(session, user_id, "schema.draft_edited", draft.schema_id,
                 f"{what} in the draft of {{name}}",
                 {"edit": what, "revision": draft.revision} | details)


# -- routes -----------------------------------------------------------------


@router.get("", response_model=SchemaListOut)
async def list_schemas(session: SessionDep, user_id: CurrentUserDep) -> SchemaListOut:
    """Every schema: FDI's system schemas first, then everyone's by name, each
    with its owner, latest version, draft status, lineage and last run."""
    schemas = await SchemaService(session, user_id).list_all()
    return SchemaListOut(schemas=[_schema_out(s) for s in schemas])


@router.post("", response_model=SchemaOut, status_code=status.HTTP_201_CREATED)
@audited("schema.created", "schema.forked")
async def create_schema(
    payload: SchemaCreate, session: SessionDep, user_id: CurrentUserDep
) -> SchemaOut:
    """A new schema owned by the caller: empty, or a copy of another schema's
    version (default its latest) as the new schema's draft. A copy keeps
    every Field's identity, so it reuses the reads its source paid for."""
    service = SchemaService(session, user_id)
    created = await _call(lambda: service.create(
        name=payload.name, description=payload.description,
        copy_from=payload.copy_from.schema_id if payload.copy_from else None,
        copy_version=payload.copy_from.version if payload.copy_from else None,
    ))
    if payload.copy_from is not None:
        await _audit(session, user_id, "schema.forked", created.id,
                     "copied a schema as {name}",
                     {"name": created.name, "copied_from": payload.copy_from.schema_id,
                      "copied_version": (created.forked_from.version if created.forked_from
                                         else payload.copy_from.version)})
    else:
        await _audit(session, user_id, "schema.created", created.id,
                     "created the schema {name}", {"name": created.name})
    await session.commit()
    return _schema_out(created)


@router.post("/{schema_id}/fork", response_model=SchemaOut,
             status_code=status.HTTP_201_CREATED)
@audited("schema.forked")
async def fork_schema(
    schema_id: str, payload: ForkIn, session: SessionDep, user_id: CurrentUserDep
) -> SchemaOut:
    """A copy of this schema's published version (default its latest), owned
    by the caller, recording where it came from. Its draft is the copy; its
    v1 is the caller's first publish. Every Field keeps its identity, so the
    fork reuses every read its source paid for."""
    service = SchemaService(session, user_id)
    forked = await _call(lambda: service.fork(
        schema_id, version=payload.version, name=payload.name,
        description=payload.description,
    ))
    lineage = forked.forked_from
    await _audit(session, user_id, "schema.forked", forked.id,
                 f"forked {lineage.name if lineage else 'a schema'} "
                 f"v{lineage.version if lineage else '?'} as {{name}}",
                 {"name": forked.name, "copied_from": schema_id,
                  "copied_version": lineage.version if lineage else None})
    await session.commit()
    return _schema_out(forked)


@router.get("/{schema_id}", response_model=SchemaOut)
async def get_schema(schema_id: str, session: SessionDep, user_id: CurrentUserDep) -> SchemaOut:
    service = SchemaService(session, user_id)
    return _schema_out(await _call(lambda: service.get(schema_id)))


@router.patch("/{schema_id}", response_model=SchemaOut)
@audited("schema.updated")
async def rename_schema(
    schema_id: str, payload: SchemaPatch, session: SessionDep, user_id: CurrentUserDep
) -> SchemaOut:
    service = SchemaService(session, user_id)
    updated = await _call(lambda: service.update(
        schema_id, name=payload.name, description=payload.description
    ))
    await _audit(session, user_id, "schema.updated", schema_id, "updated the schema {name}",
                 payload.model_dump(exclude_none=True))
    await session.commit()
    return _schema_out(updated)


@router.get("/{schema_id}/versions", response_model=VersionListOut)
async def list_versions(
    schema_id: str, session: SessionDep, user_id: CurrentUserDep
) -> VersionListOut:
    service = SchemaService(session, user_id)
    versions = await _call(lambda: service.versions(schema_id))
    return VersionListOut(versions=[_summary_out(v) for v in versions])


@router.get("/{schema_id}/versions/latest", response_model=VersionOut)
async def get_latest_version(
    schema_id: str, session: SessionDep, user_id: CurrentUserDep
) -> VersionOut:
    service = SchemaService(session, user_id)
    return _version_out(await _call(lambda: service.version(schema_id, None)))


@router.get("/{schema_id}/versions/{version}", response_model=VersionOut)
async def get_version(
    schema_id: str, version: int, session: SessionDep, user_id: CurrentUserDep
) -> VersionOut:
    service = SchemaService(session, user_id)
    return _version_out(await _call(lambda: service.version(schema_id, version)))


@router.get("/{schema_id}/versions/{version}/diff", response_model=VersionDiffOut)
async def diff_versions(
    schema_id: str,
    version: int,
    session: SessionDep,
    user_id: CurrentUserDep,
    against: int = Query(ge=1, description="The earlier version to compare with."),
) -> VersionDiffOut:
    """What changed from version `against` to `version`, Field by Field."""
    service = SchemaService(session, user_id)
    diff = await _call(lambda: service.diff(schema_id, against, version))
    return VersionDiffOut(**_diff_out(diff).model_dump(), from_version=against,
                          to_version=version)


@router.post("/{schema_id}/versions/{version}/restore", response_model=DraftOut)
@audited("schema.draft_restored")
async def restore_version(
    schema_id: str, version: int, payload: RevisionIn, session: SessionDep,
    user_id: CurrentUserDep,
) -> DraftOut:
    """Copy version `version` into the draft. The version is untouched; the
    draft's revision grows like any edit (409 when it is stale)."""
    service = SchemaService(session, user_id)
    draft = await _call(lambda: service.restore_version(schema_id, version,
                                                         revision=payload.revision))
    await _audit(session, user_id, "schema.draft_restored", schema_id,
                 f"restored version {version} of {{name}} into its draft",
                 {"version": version, "revision": draft.revision})
    await session.commit()
    return _draft_out(draft)


@router.get("/{schema_id}/draft", response_model=DraftOut)
async def get_draft(schema_id: str, session: SessionDep, user_id: CurrentUserDep) -> DraftOut:
    """The draft and how it differs from the latest version. With no draft
    yet it reads as the latest version at revision 0."""
    service = SchemaService(session, user_id)
    return _draft_out(await _call(lambda: service.draft(schema_id)))


@router.put("/{schema_id}/draft", response_model=DraftOut)
@audited("schema.draft_edited")
async def replace_draft(
    schema_id: str, payload: DraftReplace, session: SessionDep, user_id: CurrentUserDep
) -> DraftOut:
    service = SchemaService(session, user_id)
    draft = await _call(lambda: service.replace_draft(
        schema_id, revision=payload.revision,
        fields=[_field_body(f) | ({"name": f.name} if f.name else {}) for f in payload.fields],
        groups=[g.model_dump() for g in payload.groups],
        review_threshold=payload.review_threshold,
    ))
    await _draft_edited(session, user_id, draft, "replaced every Field",
                        {"fields": len(payload.fields), "groups": len(payload.groups)})
    await session.commit()
    return _draft_out(draft)


@router.post("/{schema_id}/draft/validate", response_model=ValidationOut)
async def validate_draft(
    schema_id: str, payload: DraftValidateIn, session: SessionDep, user_id: CurrentUserDep
) -> ValidationOut:
    """Judge the draft and write nothing: errors (what a save or publish
    would refuse) and warnings, each naming its Field or group. The legacy
    `/schema/validate` rules, carried over to Fields-as-data."""
    service = SchemaService(session, user_id)
    report = await _call(lambda: service.validate_draft(
        schema_id, fields=payload.fields, groups=payload.groups
    ))
    return _validation_out(report)


@router.post("/{schema_id}/draft/discard", response_model=DraftOut)
@audited("schema.draft_discarded")
async def discard_draft(
    schema_id: str, payload: RevisionIn, session: SessionDep, user_id: CurrentUserDep
) -> DraftOut:
    """Throw away the draft's unpublished changes: it becomes the latest
    version again (empty before the first publish)."""
    service = SchemaService(session, user_id)
    draft = await _call(lambda: service.discard_draft(schema_id, revision=payload.revision))
    await _audit(session, user_id, "schema.draft_discarded", schema_id,
                 "discarded the draft of {name}", {"revision": draft.revision})
    await session.commit()
    return _draft_out(draft)


@router.post("/{schema_id}/draft/fields", response_model=DraftOut,
             status_code=status.HTTP_201_CREATED)
@audited("schema.draft_edited")
async def add_field(
    schema_id: str, payload: FieldCreate, session: SessionDep, user_id: CurrentUserDep
) -> DraftOut:
    service = SchemaService(session, user_id)
    body = _field_body(payload.field) | {"name": payload.field.name}
    body.pop("field_id", None)
    draft = await _call(lambda: service.add_field(schema_id, revision=payload.revision,
                                                  field=body))
    await _draft_edited(session, user_id, draft, f"added the Field {payload.field.name}",
                        {"field_name": payload.field.name})
    await session.commit()
    return _draft_out(draft)


@router.patch("/{schema_id}/draft/fields/{field_id}", response_model=DraftOut)
@audited("schema.draft_edited")
async def update_field(
    schema_id: str, field_id: str, payload: FieldUpdate, session: SessionDep,
    user_id: CurrentUserDep,
) -> DraftOut:
    service = SchemaService(session, user_id)
    draft = await _call(lambda: service.update_field(
        schema_id, field_id, revision=payload.revision, changes=_field_body(payload.changes)
    ))
    await _draft_edited(session, user_id, draft, "changed a Field",
                        {"field_id": field_id,
                         "changed": sorted(_field_body(payload.changes))})
    await session.commit()
    return _draft_out(draft)


@router.delete("/{schema_id}/draft/fields/{field_id}", response_model=DraftOut)
@audited("schema.draft_edited")
async def delete_field(
    schema_id: str, field_id: str, session: SessionDep, user_id: CurrentUserDep,
    revision: int = Query(ge=0),
) -> DraftOut:
    """Removes the Field from the draft. Versions that had it keep it, and
    so do its past Extracted values."""
    service = SchemaService(session, user_id)
    draft = await _call(lambda: service.delete_field(schema_id, field_id, revision=revision))
    await _draft_edited(session, user_id, draft, "removed a Field", {"field_id": field_id})
    await session.commit()
    return _draft_out(draft)


@router.post("/{schema_id}/draft/publish", response_model=VersionOut,
             status_code=status.HTTP_201_CREATED)
@audited("schema.published")
async def publish_draft(
    schema_id: str, payload: PublishIn, session: SessionDep, user_id: CurrentUserDep
) -> VersionOut:
    """Freeze the draft as the next version, with its change note. 403 on a
    system schema; 409 when the draft is stale or identical to the latest
    version; 422 when it is invalid or the note is blank."""
    service = SchemaService(session, user_id)
    version = await _call(lambda: service.publish(schema_id, revision=payload.revision,
                                                  notes=payload.notes))
    await _audit(session, user_id, "schema.published", schema_id,
                 f"published version {version.summary.version} of {{name}}",
                 {"version": version.summary.version,
                  "definition_hash": version.summary.definition_hash,
                  "field_count": version.summary.field_count,
                  "notes": version.summary.notes})
    await session.commit()
    return _version_out(version)
