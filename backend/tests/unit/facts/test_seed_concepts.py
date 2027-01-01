"""Seeding the Concepts says how many it added, and leaves those there are alone."""

import sqlalchemy as sa

from fdi.modules.facts import FinancialFactService
from fdi.modules.facts.models import ConceptRow
from tests.unit.companies.sqlite_session import sqlite_session


def schema(version: str, **names: str) -> dict[str, object]:
    return {"version": version, "modules": [{"module": "Assets", "fields": [
        {"tag": tag, "field_name": name} for tag, name in names.items()]}]}


async def test_only_new_concepts_are_added_and_counted() -> None:
    with sqlite_session() as s:
        ConceptRow.__table__.create(s.sync.connection())  # type: ignore[attr-defined]
        service = FinancialFactService(session=s, store=None)  # type: ignore[arg-type]
        assert await service.seed_concepts(schema("1", CASH="Cash")) == 1
        assert await service.seed_concepts(
            schema("2", STOCK="Stock", CASH="Renamed", BANK="Bank")) == 2
        assert await service.seed_concepts(schema("3", CASH="Cash")) == 0
        assert await service.seed_concepts({}) == 0
        # In tag order, whatever the document's: two that seed at once cannot deadlock.
        rows = s.sync.execute(sa.select(
            ConceptRow.tag, ConceptRow.name, ConceptRow.source_version
        ).order_by(sa.text("rowid"))).all()
    assert [tuple(r) for r in rows] == [
        ("CASH", "Cash", "1"), ("BANK", "Bank", "2"), ("STOCK", "Stock", "2")]
