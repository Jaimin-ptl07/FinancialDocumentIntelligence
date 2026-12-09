"""Facts' reads over other modules' tables (R3.5; Option 1, read only), and
dropping facts' own projection (`drop_projection`, for `fdi-facts rebuild`).

A Report's reviewed Extracted values are Observations' second source: facts
reads extraction's `field_read`, `value_review` and `extraction_field` here,
joined on extraction's ORM models (`fdi.modules.extraction.models`, with
`authoritative_read`) alone, so the Financial fact service
(`fdi.modules.facts.service`) names nothing of extraction's.
"""

from __future__ import annotations

from typing import cast

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from fdi.modules.extraction.models import (
    ExtractionField,
    FieldRead,
    ValueReview,
    authoritative_read,
)
from fdi.modules.facts.domain.projection import ExtractedValue
from fdi.modules.facts.models import (
    FinancialFactRow,
    FinancialObservationRow,
    FinancialProjection,
    FinancialValidationRow,
)


async def drop_projection(session: AsyncSession) -> None:
    """Delete every Observation, fact, validation result and projection record:
    the "drop" of drop-and-regenerate. The caller commits."""
    for model in (FinancialFactRow, FinancialValidationRow, FinancialObservationRow,
                  FinancialProjection):
        await session.execute(sa.delete(model))


async def reviewed_extracted_values(session: AsyncSession, doc_id: str) -> list[ExtractedValue]:
    """Each Field's latest review on this Report version, where the Field
    names a Concept. A correction carries its own value; an acceptance
    carries the read's. Only authoritative reads count."""
    q = (
        sa.select(FieldRead.id, FieldRead.field_id, FieldRead.basis, FieldRead.value,
                  ValueReview.action, ValueReview.value)
        .join(ValueReview, ValueReview.read_id == FieldRead.id)
        # A draft run's read is never a source (ADR-0023); reviewing one
        # is refused anyway -- this keeps facts safe from any that slip by.
        .where(FieldRead.doc_id == doc_id, authoritative_read())
        .order_by(FieldRead.field_id, ValueReview.created_at.desc(), ValueReview.id.desc())
    )
    latest: dict[str, tuple[str, str | None, object, str, object]] = {}
    for read_id, field_id, basis, read_value, action, review_value in (
        await session.execute(q)
    ).all():
        latest.setdefault(field_id, (read_id, basis, read_value, action, review_value))
    if not latest:
        return []
    tags: dict[str, tuple[str, str]] = {}
    for field_id, tag, name in (await session.execute(
        sa.select(ExtractionField.field_id, ExtractionField.tag, ExtractionField.name)
        .where(ExtractionField.field_id.in_(sorted(latest)),
               ExtractionField.tag.is_not(None))
        .order_by(ExtractionField.field_id, ExtractionField.id)
    )).all():
        tags.setdefault(field_id, (cast(str, tag), name))
    out: list[ExtractedValue] = []
    for field_id, (read_id, basis, read_value, action, review_value) in sorted(
        latest.items()
    ):
        if field_id not in tags or action == "rejected":
            continue  # a rejected value is no Observation
        tag, name = tags[field_id]
        out.append(ExtractedValue(
            id=read_id, tag=tag, action=action,
            value=review_value if action == "corrected" else read_value,
            basis=basis, label=name,
        ))
    return out
