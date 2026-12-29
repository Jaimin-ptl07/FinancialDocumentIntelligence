"""Persistence for Extraction schemas, per-Field reads, reviews and runs (S3).

The caller owns the transaction: writes flush, the caller commits.
`fdi.modules.extraction.services` is the only caller -- routes and the worker go
through its services, never these tables (same rule as the workspace and
company repositories).

Two invariants live here because the database is what enforces them:

* a version number is chosen under a row lock on its schema
  (`lock_schema`), so two concurrent publishes cannot both claim "next";
* a read is inserted with ON CONFLICT DO NOTHING against the live-key unique
  index, so two runs reading the same Field of the same Report converge on
  one live read (`insert_read` returns whichever won).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.extraction.models import (
    ExtractionField,
    ExtractionRun,
    ExtractionRunItem,
    ExtractionRunReport,
    ExtractionSchema,
    ExtractionSchemaDraft,
    ExtractionSchemaVersion,
    FieldRead,
    ValueCorrection,
    ValueReview,
    authoritative_read,
)
from fdi.modules.identity.models import AppUser


def _new_id() -> str:
    return str(uuid.uuid4())


class ExtractionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    # -- schemas ----------------------------------------------------------

    async def create_schema(
        self, *, owner_user_id: str | None, name: str, description: str,
        standard_key: str | None = None, forked_from_schema_id: str | None = None,
        forked_from_version: int | None = None,
    ) -> ExtractionSchema:
        schema = ExtractionSchema(
            id=_new_id(), owner_user_id=owner_user_id, name=name,
            description=description, standard_key=standard_key,
            forked_from_schema_id=forked_from_schema_id,
            forked_from_version=forked_from_version,
        )
        self._s.add(schema)
        await self._s.flush()
        await self._s.refresh(schema)  # server defaults (created_at/updated_at)
        return schema

    async def get_schema(self, schema_id: str) -> ExtractionSchema | None:
        return await self._s.get(ExtractionSchema, schema_id)

    async def lock_schema(self, schema_id: str) -> ExtractionSchema | None:
        """The schema row, locked FOR UPDATE until the transaction ends."""
        return (
            await self._s.execute(
                select(ExtractionSchema)
                .where(ExtractionSchema.id == schema_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def standard_schema(self, standard_key: str) -> ExtractionSchema | None:
        return (
            await self._s.execute(
                select(ExtractionSchema).where(ExtractionSchema.standard_key == standard_key)
            )
        ).scalar_one_or_none()

    async def list_schemas(self) -> list[ExtractionSchema]:
        """FDI's schemas first, then by name."""
        rows = (
            await self._s.execute(
                select(ExtractionSchema).order_by(
                    ExtractionSchema.owner_user_id.is_not(None),
                    func.lower(ExtractionSchema.name),
                    ExtractionSchema.created_at,
                )
            )
        ).scalars().all()
        return list(rows)

    async def rename_schema(
        self, schema: ExtractionSchema, *, name: str | None, description: str | None
    ) -> None:
        if name is not None:
            schema.name = name
        if description is not None:
            schema.description = description
        schema.updated_at = func.now()  # type: ignore[assignment,unused-ignore]
        await self._s.flush()
        await self._s.refresh(schema)

    # -- versions ---------------------------------------------------------

    async def latest_version(self, schema_id: str) -> ExtractionSchemaVersion | None:
        return (
            await self._s.execute(
                select(ExtractionSchemaVersion)
                .where(ExtractionSchemaVersion.schema_id == schema_id)
                .order_by(ExtractionSchemaVersion.version.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def latest_versions(
        self, schema_ids: Sequence[str]
    ) -> dict[str, ExtractionSchemaVersion]:
        if not schema_ids:
            return {}
        sub = (
            select(
                ExtractionSchemaVersion.schema_id,
                func.max(ExtractionSchemaVersion.version).label("v"),
            )
            .where(ExtractionSchemaVersion.schema_id.in_(schema_ids))
            .group_by(ExtractionSchemaVersion.schema_id)
            .subquery()
        )
        rows = (
            await self._s.execute(
                select(ExtractionSchemaVersion).join(
                    sub,
                    (ExtractionSchemaVersion.schema_id == sub.c.schema_id)
                    & (ExtractionSchemaVersion.version == sub.c.v),
                )
            )
        ).scalars().all()
        return {v.schema_id: v for v in rows}

    async def get_version(self, schema_id: str, version: int) -> ExtractionSchemaVersion | None:
        return (
            await self._s.execute(
                select(ExtractionSchemaVersion).where(
                    ExtractionSchemaVersion.schema_id == schema_id,
                    ExtractionSchemaVersion.version == version,
                )
            )
        ).scalar_one_or_none()

    async def version_by_id(self, version_id: str) -> ExtractionSchemaVersion | None:
        return await self._s.get(ExtractionSchemaVersion, version_id)

    async def list_versions(self, schema_id: str) -> list[ExtractionSchemaVersion]:
        rows = (
            await self._s.execute(
                select(ExtractionSchemaVersion)
                .where(ExtractionSchemaVersion.schema_id == schema_id)
                .order_by(ExtractionSchemaVersion.version.desc())
            )
        ).scalars().all()
        return list(rows)

    async def fields_of(self, version_id: str) -> list[ExtractionField]:
        rows = (
            await self._s.execute(
                select(ExtractionField)
                .where(ExtractionField.version_id == version_id)
                .order_by(ExtractionField.position)
            )
        ).scalars().all()
        return list(rows)

    async def create_version(
        self,
        *,
        schema_id: str,
        version: int,
        definition_hash: str,
        review_threshold: float,
        groups: list[dict[str, object]],
        fields: Sequence[tuple[Mapping[str, object], str]],
        notes: str,
        published_by: str | None,
        source_version: str | None = None,
    ) -> ExtractionSchemaVersion:
        """`fields` is (definition mapping, definition hash) in order. Call
        with the schema locked (`lock_schema`)."""
        row = ExtractionSchemaVersion(
            id=_new_id(), schema_id=schema_id, version=version,
            definition_hash=definition_hash, review_threshold=review_threshold,
            groups=groups, field_count=len(fields), notes=notes,
            published_by=published_by, source_version=source_version,
        )
        self._s.add(row)
        await self._s.flush()
        if fields:
            await self._s.execute(
                pg_insert(ExtractionField),
                [
                    {
                        "id": _new_id(), "version_id": row.id,
                        "field_id": str(definition["field_id"]), "position": i,
                        "name": str(definition["name"]), "tag": definition.get("tag"),
                        "origin": str(definition["origin"]), "definition_hash": hash_,
                        "definition": dict(definition),
                    }
                    for i, (definition, hash_) in enumerate(fields)
                ],
            )
        await self._s.execute(
            update(ExtractionSchema)
            .where(ExtractionSchema.id == schema_id)
            .values(updated_at=func.now())
            .execution_options(synchronize_session=False)
        )
        await self._s.flush()
        await self._s.refresh(row)  # published_at
        schema = await self._s.get(ExtractionSchema, schema_id)
        if schema is not None:
            await self._s.refresh(schema)  # the updated_at just written
        return row

    # -- drafts -----------------------------------------------------------

    async def get_draft(self, schema_id: str) -> ExtractionSchemaDraft | None:
        return await self._s.get(ExtractionSchemaDraft, schema_id)

    async def save_draft(
        self,
        *,
        schema_id: str,
        base_version: int | None,
        fields: list[dict[str, object]],
        groups: list[dict[str, object]],
        review_threshold: float,
        updated_by: str | None,
        expected_revision: int | None,
    ) -> ExtractionSchemaDraft | None:
        """Create the draft (`expected_revision` None) or replace it when its
        revision is still `expected_revision`; None when someone else wrote
        first. Compare-and-set in one statement, so it holds without a lock."""
        if expected_revision is None:
            stmt = (
                pg_insert(ExtractionSchemaDraft)
                .values(
                    schema_id=schema_id, base_version=base_version, revision=1,
                    fields=fields, groups=groups, review_threshold=review_threshold,
                    updated_by=updated_by,
                )
                .on_conflict_do_nothing(index_elements=["schema_id"])
                .returning(ExtractionSchemaDraft.schema_id)
            )
            if (await self._s.execute(stmt)).scalar_one_or_none() is None:
                return None
        else:
            stmt2 = (
                update(ExtractionSchemaDraft)
                .where(
                    ExtractionSchemaDraft.schema_id == schema_id,
                    ExtractionSchemaDraft.revision == expected_revision,
                )
                .values(
                    base_version=base_version, revision=expected_revision + 1,
                    fields=fields, groups=groups, review_threshold=review_threshold,
                    updated_by=updated_by, updated_at=func.now(),
                )
                .returning(ExtractionSchemaDraft.schema_id)
                .execution_options(synchronize_session=False)
            )
            if (await self._s.execute(stmt2)).scalar_one_or_none() is None:
                return None
        return (
            await self._s.execute(
                select(ExtractionSchemaDraft)
                .where(ExtractionSchemaDraft.schema_id == schema_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()

    async def drafts_of(self, schema_ids: Sequence[str]) -> dict[str, ExtractionSchemaDraft]:
        if not schema_ids:
            return {}
        rows = (
            await self._s.execute(
                select(ExtractionSchemaDraft).where(
                    ExtractionSchemaDraft.schema_id.in_(schema_ids)
                )
            )
        ).scalars().all()
        return {d.schema_id: d for d in rows}

    # -- listing helpers ----------------------------------------------------

    async def names_of(self, schema_ids: Iterable[str]) -> dict[str, str]:
        ids = sorted(set(schema_ids))
        if not ids:
            return {}
        rows = (
            await self._s.execute(
                select(ExtractionSchema.id, ExtractionSchema.name)
                .where(ExtractionSchema.id.in_(ids))
            )
        ).all()
        return {r.id: r.name for r in rows}

    async def emails_of(self, user_ids: Iterable[str | None]) -> dict[str, str]:
        ids = sorted({u for u in user_ids if u})
        if not ids:
            return {}
        rows = (
            await self._s.execute(select(AppUser.id, AppUser.email).where(AppUser.id.in_(ids)))
        ).all()
        return {r.id: r.email for r in rows}

    async def last_runs(
        self, schema_ids: Sequence[str], user_id: str | None
    ) -> dict[str, datetime]:
        """When `user_id` last started an Extraction run of each schema (any
        version, draft runs included). Runs are private to their Invitee
        (ADR-0004), so only the caller's own count."""
        if not schema_ids or user_id is None:
            return {}
        rows = (
            await self._s.execute(
                select(ExtractionRun.schema_id,
                       func.max(ExtractionRun.created_at).label("at"))
                .where(ExtractionRun.schema_id.in_(schema_ids),
                       ExtractionRun.user_id == user_id)
                .group_by(ExtractionRun.schema_id)
            )
        ).all()
        return {r.schema_id: r.at for r in rows}

    # -- reads ------------------------------------------------------------

    async def live_reads(
        self, doc_ids: Sequence[str], field_ids: Sequence[str], *,
        authoritative_only: bool = False,
    ) -> list[FieldRead]:
        """Every un-superseded read of these Fields in these Reports, newest
        first (per pair the first one is the latest). `authoritative_only`
        leaves out reads only a draft run has used (`authoritative_read`)."""
        if not doc_ids or not field_ids:
            return []
        stmt = select(FieldRead).where(
            FieldRead.doc_id.in_(doc_ids),
            FieldRead.field_id.in_(field_ids),
            FieldRead.superseded_at.is_(None),
        )
        if authoritative_only:
            stmt = stmt.where(authoritative_read())
        rows = (
            await self._s.execute(stmt.order_by(FieldRead.created_at.desc(), FieldRead.id))
        ).scalars().all()
        return list(rows)

    async def is_authoritative(self, read_id: str) -> bool:
        found = (
            await self._s.execute(
                select(FieldRead.id).where(FieldRead.id == read_id, authoritative_read())
            )
        ).scalar_one_or_none()
        return found is not None

    async def supersede(self, *, doc_id: str, field_id: str, cache_key: str,
                        only_failed: bool = False) -> None:
        """Retire the live read for this key (its re-read is about to take
        its place); with `only_failed`, only if it holds no answer. The row
        is kept: history is never lost."""
        stmt = update(FieldRead).where(
            FieldRead.doc_id == doc_id, FieldRead.field_id == field_id,
            FieldRead.cache_key == cache_key, FieldRead.superseded_at.is_(None),
        )
        if only_failed:
            stmt = stmt.where(FieldRead.status == "failed")
        await self._s.execute(
            stmt.values(superseded_at=func.now())
            .execution_options(synchronize_session=False)
        )

    async def store_read(self, values: Mapping[str, object], *, reread: bool) -> str:
        """Store one read and return the id the run should point at. A
        `reread` takes the place of the live read for its key -- unless it
        failed and the live one did not: a failure answers nothing, so it is
        stored as already superseded history and the earlier read stays."""
        if not reread:
            return await self.insert_read(values)
        failed = values["status"] == "failed"
        doc_id, field_id, key = (str(values[k]) for k in ("doc_id", "field_id", "cache_key"))
        await self.supersede(doc_id=doc_id, field_id=field_id, cache_key=key,
                             only_failed=failed)
        if failed and await self._live_read_id(values) is not None:
            read_id = _new_id()
            await self._s.execute(pg_insert(FieldRead).values(
                **{"id": read_id, **values, "superseded_at": func.now()}))
            return read_id
        return await self.insert_read(values)

    async def _live_read_id(self, values: Mapping[str, object]) -> str | None:
        return (
            await self._s.execute(
                select(FieldRead.id).where(
                    FieldRead.doc_id == values["doc_id"],
                    FieldRead.field_id == values["field_id"],
                    FieldRead.cache_key == values["cache_key"],
                    FieldRead.superseded_at.is_(None),
                )
            )
        ).scalar_one_or_none()

    async def insert_read(self, values: Mapping[str, object]) -> str:
        """Insert one read; return the id of the LIVE read for its key --
        this one, or the one a concurrent run stored first."""
        row = {"id": _new_id(), **values}
        stmt = (
            pg_insert(FieldRead)
            .values(**row)
            .on_conflict_do_nothing(
                index_elements=["doc_id", "field_id", "cache_key"],
                index_where=FieldRead.superseded_at.is_(None),
            )
            .returning(FieldRead.id)
        )
        inserted = (await self._s.execute(stmt)).scalar_one_or_none()
        if inserted is not None:
            return str(inserted)
        existing = await self._live_read_id(values)
        assert existing is not None  # it is what the insert conflicted with
        return existing

    async def get_read(self, read_id: str) -> FieldRead | None:
        return await self._s.get(FieldRead, read_id)

    async def reads_by_ids(self, read_ids: Iterable[str]) -> dict[str, FieldRead]:
        ids = list(set(read_ids))
        if not ids:
            return {}
        rows = (await self._s.execute(select(FieldRead).where(FieldRead.id.in_(ids)))).scalars()
        return {r.id: r for r in rows}

    # -- reviews ----------------------------------------------------------

    async def add_review(
        self, *, read_id: str, action: str, value: object, note: str, user_id: str
    ) -> ValueReview:
        review = ValueReview(
            id=_new_id(), read_id=read_id, action=action, value=value, note=note,
            user_id=user_id,
        )
        self._s.add(review)
        await self._s.flush()
        await self._s.refresh(review)
        return review

    async def latest_reviews(self, read_ids: Iterable[str]) -> dict[str, ValueReview]:
        ids = list(set(read_ids))
        if not ids:
            return {}
        rows = (
            await self._s.execute(
                select(ValueReview)
                .where(ValueReview.read_id.in_(ids))
                .order_by(ValueReview.read_id, ValueReview.created_at.desc(), ValueReview.id)
                .distinct(ValueReview.read_id)
            )
        ).scalars().all()
        return {r.read_id: r for r in rows}

    async def lock_read(self, read_id: str) -> None:
        """Until the transaction ends, nobody else can add a review or a
        correction of this read (their foreign key needs the row)."""
        await self._s.execute(
            select(FieldRead.id).where(FieldRead.id == read_id).with_for_update())

    # -- corrections that Atlas has to allow (ADR-0029) -------------------

    async def add_correction(
        self, *, read_id: str, base_review_id: str | None, value: object, note: str,
        user_id: str, request: dict[str, object],
    ) -> ValueCorrection:
        row = ValueCorrection(
            id=_new_id(), read_id=read_id, base_review_id=base_review_id, value=value,
            note=note, user_id=user_id, request=request, status="waiting", epoch=0,
        )
        self._s.add(row)
        await self._s.flush()
        return row

    async def correction(self, correction_id: str, *, lock: bool = False
                         ) -> ValueCorrection | None:
        stmt = select(ValueCorrection).where(ValueCorrection.id == correction_id)
        if lock:
            stmt = stmt.with_for_update()
        return (await self._s.execute(stmt)).scalar_one_or_none()

    async def waiting_corrections(self, *, limit: int) -> list[str]:
        """The ones not looked at for longest first."""
        return list((await self._s.execute(
            select(ValueCorrection.id).where(ValueCorrection.status == "waiting")
            .order_by(ValueCorrection.checked_at.asc().nulls_first(), ValueCorrection.created_at)
            .limit(limit)
        )).scalars())

    async def mark_checked(self, correction_id: str) -> None:
        await self._s.execute(update(ValueCorrection).where(ValueCorrection.id == correction_id)
                              .values(checked_at=func.clock_timestamp()))

    async def latest_corrections(self, read_ids: Iterable[str]) -> dict[str, ValueCorrection]:
        ids = list(set(read_ids))
        if not ids:
            return {}
        rows = (await self._s.execute(
            select(ValueCorrection).where(ValueCorrection.read_id.in_(ids))
            .order_by(ValueCorrection.read_id, ValueCorrection.created_at.desc(),
                      ValueCorrection.id)
            .distinct(ValueCorrection.read_id)
        )).scalars()
        return {r.read_id: r for r in rows}

    async def reviews_of(self, read_id: str) -> list[ValueReview]:
        rows = (
            await self._s.execute(
                select(ValueReview)
                .where(ValueReview.read_id == read_id)
                .order_by(ValueReview.created_at, ValueReview.id)
            )
        ).scalars().all()
        return list(rows)

    # -- runs -------------------------------------------------------------

    async def create_run(
        self,
        *,
        run_id: str,
        schema_id: str,
        schema_version_id: str | None,
        user_id: str,
        doc_ids: Sequence[str],
        field_ids: Sequence[str] | None,
        forced_field_ids: Sequence[str],
        retry_of: str | None = None,
        draft_snapshot: Mapping[str, object] | None = None,
    ) -> ExtractionRun:
        """A published run names `schema_version_id`; a draft run passes
        `draft_snapshot` instead (the CHECK refuses anything else)."""
        run = ExtractionRun(
            id=run_id, schema_id=schema_id, schema_version_id=schema_version_id,
            is_draft=draft_snapshot is not None,
            draft_snapshot=None if draft_snapshot is None else dict(draft_snapshot),
            user_id=user_id,
            status="queued", field_ids=None if field_ids is None else list(field_ids),
            forced_field_ids=list(forced_field_ids), counts={}, retry_of=retry_of,
        )
        self._s.add(run)
        await self._s.flush()
        await self._s.refresh(run)
        self._s.add_all(
            ExtractionRunReport(run_id=run_id, doc_id=d, position=i, status="queued", counts={})
            for i, d in enumerate(doc_ids)
        )
        await self._s.flush()
        return run

    async def attach_job(self, run_id: str, api_job_id: str) -> None:
        await self._s.execute(
            update(ExtractionRun)
            .where(ExtractionRun.id == run_id)
            .values(api_job_id=api_job_id)
            .execution_options(synchronize_session=False)
        )

    async def get_run(self, run_id: str) -> ExtractionRun | None:
        return (
            await self._s.execute(
                select(ExtractionRun)
                .where(ExtractionRun.id == run_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()

    async def list_runs(
        self, user_id: str, *, limit: int, offset: int, schema_id: str | None = None,
        version: int | None = None, is_draft: bool | None = None,
    ) -> list[ExtractionRun]:
        """`user_id`'s runs, newest first; optionally only one schema's, one
        published version's (`version`), or only draft / published runs."""
        stmt = select(ExtractionRun).where(ExtractionRun.user_id == user_id)
        if schema_id is not None:
            stmt = stmt.where(ExtractionRun.schema_id == schema_id)
        if version is not None:
            stmt = stmt.join(
                ExtractionSchemaVersion,
                ExtractionSchemaVersion.id == ExtractionRun.schema_version_id,
            ).where(ExtractionSchemaVersion.version == version)
        if is_draft is not None:
            stmt = stmt.where(ExtractionRun.is_draft.is_(is_draft))
        rows = (
            await self._s.execute(
                stmt.order_by(ExtractionRun.created_at.desc(), ExtractionRun.id)
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        return list(rows)

    async def versions_by_ids(
        self, version_ids: Iterable[str]
    ) -> dict[str, ExtractionSchemaVersion]:
        ids = list(set(version_ids))
        if not ids:
            return {}
        rows = (
            await self._s.execute(
                select(ExtractionSchemaVersion).where(ExtractionSchemaVersion.id.in_(ids))
            )
        ).scalars().all()
        return {r.id: r for r in rows}

    async def item_reads(
        self, run_ids: Sequence[str]
    ) -> list[tuple[str, str, str, str, str | None, float | None]]:
        """(run id, doc id, item action, item outcome, read status, read
        confidence) for every item of these runs -- what a run's summary
        counts are computed from, in one query."""
        if not run_ids:
            return []
        rows = (
            await self._s.execute(
                select(ExtractionRunItem.run_id, ExtractionRunItem.doc_id,
                       ExtractionRunItem.action, ExtractionRunItem.outcome,
                       FieldRead.status, FieldRead.confidence)
                .outerjoin(FieldRead, FieldRead.id == ExtractionRunItem.read_id)
                .where(ExtractionRunItem.run_id.in_(list(run_ids)))
            )
        ).all()
        return [(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]

    async def reports_of_runs(self, run_ids: Sequence[str]) -> list[ExtractionRunReport]:
        if not run_ids:
            return []
        rows = (
            await self._s.execute(
                select(ExtractionRunReport)
                .where(ExtractionRunReport.run_id.in_(list(run_ids)))
                .order_by(ExtractionRunReport.run_id, ExtractionRunReport.position)
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
        return list(rows)

    async def run_reports(self, run_id: str) -> list[ExtractionRunReport]:
        rows = (
            await self._s.execute(
                select(ExtractionRunReport)
                .where(ExtractionRunReport.run_id == run_id)
                .order_by(ExtractionRunReport.position)
                .execution_options(populate_existing=True)
            )
        ).scalars().all()
        return list(rows)

    async def set_run_status(
        self, run_id: str, *, status: str, counts: Mapping[str, int] | None = None,
        error: str | None = None, started: bool = False, finished: bool = False,
    ) -> None:
        values: dict[str, object] = {"status": status}
        if counts is not None:
            values["counts"] = dict(counts)
        if error is not None:
            values["error"] = error
        if started:
            values["started_at"] = func.now()
        if finished:
            values["finished_at"] = func.now()
        await self._s.execute(
            update(ExtractionRun)
            .where(ExtractionRun.id == run_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )

    async def set_report_status(
        self, run_id: str, doc_id: str, *, status: str, counts: Mapping[str, int],
        error: str | None = None,
    ) -> None:
        await self._s.execute(
            update(ExtractionRunReport)
            .where(ExtractionRunReport.run_id == run_id, ExtractionRunReport.doc_id == doc_id)
            .values(status=status, counts=dict(counts), error=error)
            .execution_options(synchronize_session=False)
        )

    async def add_items(self, items: Sequence[Mapping[str, object]]) -> None:
        """Record planned items. Idempotent: a redelivered run keeps the
        items (and outcomes) it already has."""
        if not items:
            return
        await self._s.execute(
            pg_insert(ExtractionRunItem)
            .values([dict(i) for i in items])
            .on_conflict_do_nothing(index_elements=["run_id", "doc_id", "field_id"])
        )

    async def run_items(
        self, run_id: str, *, doc_id: str | None = None
    ) -> list[ExtractionRunItem]:
        stmt = select(ExtractionRunItem).where(ExtractionRunItem.run_id == run_id)
        if doc_id is not None:
            stmt = stmt.where(ExtractionRunItem.doc_id == doc_id)
        rows = (
            await self._s.execute(stmt.execution_options(populate_existing=True))
        ).scalars().all()
        return list(rows)

    async def set_item_outcomes(
        self, run_id: str, doc_id: str, outcomes: Mapping[str, tuple[str, str | None]]
    ) -> None:
        """`outcomes` maps Field id -> (outcome, read id). One ORM bulk
        UPDATE by primary key, not a statement per Field."""
        if not outcomes:
            return
        await self._s.execute(
            update(ExtractionRunItem),
            [
                {"run_id": run_id, "doc_id": doc_id, "field_id": field_id,
                 "outcome": outcome, "read_id": read_id}
                for field_id, (outcome, read_id) in outcomes.items()
            ],
        )
