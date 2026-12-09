"""What an Extraction schema looks like to an Invitee: the FDI standard
schema's key and name, the errors `SchemaService` raises, the views of
schemas, versions and drafts (`SchemaSummary` .. `DraftView`), the helpers
that build them, and a draft frozen for a draft run (`draft_snapshot`,
`snapshot_view`, #87). Cut out of `fdi.modules.extraction.services.schemas`
(Task 13 fix round 1); bodies verbatim."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from fdi.modules.extraction.domain.schema.definitions import (
    DEFAULT_REVIEW_THRESHOLD,
    FieldDefinition,
    GroupDefinition,
    SchemaInputError,
)
from fdi.modules.extraction.domain.schema.diff import FieldDiff
from fdi.modules.extraction.domain.schema.hashing import definition_hash, resolve_group, schema_hash
from fdi.modules.extraction.domain.schema.parsing import (
    default_instructions,
    field_from_mapping,
    field_to_mapping,
    group_from_mapping,
    group_to_mapping,
)
from fdi.modules.extraction.domain.schema.rules import SchemaIssue
from fdi.modules.extraction.models import (
    ExtractionField,
    ExtractionSchema,
    ExtractionSchemaVersion,
)

STANDARD_KEY: Final = "fdi-standard"
STANDARD_NAME: Final = "FDI standard"
STANDARD_DESCRIPTION: Final = (
    "FDI's standard financial-statement schema (v4.3 taxonomy): profit and loss, "
    "assets, liabilities, equity and cash flow. Read-only -- fork it to edit."
)
MAX_NOTES: Final = 4000


class SchemaNotFound(LookupError):
    pass


class VersionNotFound(LookupError):
    pass


class FieldNotFound(LookupError):
    pass


class SchemaReadOnly(PermissionError):
    """The caller may not edit this schema (not the owner, or FDI's)."""


class StaleRevision(RuntimeError):
    """The draft changed since the revision the caller based its edit on."""

    def __init__(self, current: int) -> None:
        super().__init__(f"the draft is at revision {current}; re-read it and reapply")
        self.current = current


class NothingToPublish(RuntimeError):
    pass


@dataclass(frozen=True)
class DraftStatus:
    """How a schema's draft stands against its latest version. A schema
    with no draft row reads as its latest version at revision 0."""

    revision: int
    base_version: int | None
    field_count: int
    unpublished: bool
    added: int
    removed: int
    changed: int

    @property
    def change_count(self) -> int:
        return self.added + self.removed + self.changed


@dataclass(frozen=True)
class Lineage:
    schema_id: str | None  # None once the source is gone
    name: str | None
    version: int | None


@dataclass(frozen=True)
class SchemaSummary:
    id: str
    name: str
    description: str
    owner_user_id: str | None
    is_standard: bool
    owned_by_me: bool
    latest_version: int | None
    field_count: int
    created_at: datetime
    updated_at: datetime
    owner_email: str | None = None
    forked_from: Lineage | None = None
    draft: DraftStatus | None = None
    last_run_at: datetime | None = None

    @property
    def owner_kind(self) -> str:
        """`fdi` (a system schema, owner NULL), `me`, or `other`."""
        if self.owner_user_id is None:
            return "fdi"
        return "me" if self.owned_by_me else "other"


@dataclass(frozen=True)
class VersionSummary:
    version: int
    definition_hash: str
    field_count: int
    notes: str
    published_by: str | None
    published_at: datetime
    source_version: str | None
    published_by_email: str | None = None


@dataclass(frozen=True)
class ValidationReport:
    """`review_fields` over a draft (stored or submitted), plus the errors
    that stopped a submitted Field or group from parsing at all."""

    issues: tuple[SchemaIssue, ...]
    field_count: int
    group_count: int

    @property
    def valid(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)


@dataclass(frozen=True)
class VersionView:
    schema_id: str
    summary: VersionSummary
    review_threshold: float
    groups: tuple[GroupDefinition, ...]
    fields: tuple[FieldDefinition, ...]
    definition_hashes: Mapping[str, str]


@dataclass(frozen=True)
class DraftView:
    schema_id: str
    revision: int
    base_version: int | None
    review_threshold: float
    groups: tuple[GroupDefinition, ...]
    fields: tuple[FieldDefinition, ...]
    changes: FieldDiff
    unpublished: bool


def is_editable_by(schema: ExtractionSchema, user_id: str) -> bool:
    return schema.owner_user_id is not None and schema.owner_user_id == user_id


def fields_from_rows(rows: Sequence[ExtractionField]) -> tuple[FieldDefinition, ...]:
    return tuple(field_from_mapping(r.definition, field_id=r.field_id) for r in rows)


def groups_from(raw: Sequence[Mapping[str, object]]) -> tuple[GroupDefinition, ...]:
    return tuple(group_from_mapping(g) for g in raw)


def version_summary(v: ExtractionSchemaVersion) -> VersionSummary:
    return VersionSummary(
        version=v.version, definition_hash=v.definition_hash, field_count=v.field_count,
        notes=v.notes, published_by=v.published_by, published_at=v.published_at,
        source_version=v.source_version,
    )


def valid_threshold(value: object) -> float:
    if (isinstance(value, int | float) and not isinstance(value, bool)
            and 0.0 <= float(value) <= 1.0):
        return float(value)
    raise SchemaInputError(['"review_threshold" must be a number from 0 to 1'])


def default_for(f: FieldDefinition) -> str:
    return default_instructions(f.name, f.description, f.statement)


# -- draft runs (#87) ----------------------------------------------------------

DRAFT_SNAPSHOT_FORMAT: Final = 1


def draft_snapshot(draft: DraftView) -> dict[str, object]:
    """A draft frozen for a draft Extraction run (ADR-0023): its Fields with
    the definition hash each would be read under, its groups, threshold and
    revision. `snapshot_view` reads it back, so the run is reproducible
    after the draft moves on."""
    by_key = {g.key: g for g in draft.groups}
    return {
        "format": DRAFT_SNAPSHOT_FORMAT,
        "revision": draft.revision,
        "base_version": draft.base_version,
        "review_threshold": draft.review_threshold,
        "definition_hash": schema_hash(draft.fields, draft.groups, draft.review_threshold),
        "groups": [group_to_mapping(g) for g in draft.groups],
        "fields": [
            {"definition": field_to_mapping(f),
             "definition_hash": definition_hash(f, resolve_group(f, by_key))}
            for f in draft.fields
        ],
    }


def snapshot_view(schema_id: str, snapshot: Mapping[str, object], at: datetime) -> VersionView:
    """A draft run's snapshot as a `VersionView`, so planning, execution and
    results treat both kinds of run alike. Its `summary.version` is 0: a
    draft has no version number, and callers say "draft" instead."""
    raw_fields = snapshot.get("fields")
    raw_groups = snapshot.get("groups")
    entries = [e for e in raw_fields if isinstance(e, Mapping)] if isinstance(
        raw_fields, list) else []
    fields: list[FieldDefinition] = []
    hashes: dict[str, str] = {}
    for e in entries:
        definition = e.get("definition")
        if not isinstance(definition, Mapping):
            continue
        f = field_from_mapping(definition, field_id=str(definition.get("field_id")))
        fields.append(f)
        hashes[f.field_id] = str(e.get("definition_hash"))
    groups = groups_from(
        [g for g in raw_groups if isinstance(g, Mapping)] if isinstance(raw_groups, list) else []
    )
    threshold = snapshot.get("review_threshold")
    revision = snapshot.get("revision")
    return VersionView(
        schema_id=schema_id,
        summary=VersionSummary(
            version=0, definition_hash=str(snapshot.get("definition_hash", "")),
            field_count=len(fields), notes=f"draft revision {revision}",
            published_by=None, published_at=at, source_version=None,
        ),
        review_threshold=float(threshold) if isinstance(threshold, int | float)
        else DEFAULT_REVIEW_THRESHOLD,
        groups=groups, fields=tuple(fields), definition_hashes=hashes,
    )
