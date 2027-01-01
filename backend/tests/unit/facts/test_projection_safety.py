"""What a projection makes sure of before it touches what is stored."""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from fdi.cli import facts as cli
from fdi.modules.documents import FailureKind, StageContext, StepFailure
from fdi.modules.facts import ArtifactUnreadable, FinancialFactService, project_document
from fdi.modules.facts.stages.facts import FactsStage


def no_session() -> None:
    raise AssertionError("the database was used")


@pytest.mark.parametrize("schema", [None, {}])
async def test_the_step_fails_without_a_taxonomy(schema: object) -> None:
    """`load_schema` gives {} for a missing or corrupt file, and would lose every sum.
    It may be readable next time. The facts that are stored stay: no session is opened."""
    ctx = StageContext(doc_id="d", read_artifact=None, services={  # type: ignore[arg-type]
        "schema": schema, "standard_schema_path": "", "session_factory": no_session,
        "store": None})
    with pytest.raises(StepFailure, match="taxonomy") as failed:
        await FactsStage().run(ctx)
    assert failed.value.kind is FailureKind.UNAVAILABLE


async def test_so_does_every_other_projection() -> None:
    with pytest.raises(ArtifactUnreadable, match="taxonomy"):
        await project_document(
            session_factory=no_session, store=None, doc_id="d",  # type: ignore[arg-type]
            formulas_schema={}, standard_schema_path="")


async def test_a_rebuild_drops_nothing_when_it_could_not_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def store(settings: object) -> None: ...

    async def unreadable(**_: object) -> tuple[dict[str, object], str]:
        return {}, "seed"

    monkeypatch.setattr(cli, "_store", store)
    monkeypatch.setattr(cli, "load_schema", unreadable)
    monkeypatch.setattr(cli, "make_engine", lambda url: no_session())
    with pytest.raises(SystemExit, match="taxonomy"):
        await cli.rebuild(SimpleNamespace(extraction_schema_path=""))  # type: ignore[arg-type]


class _Session:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def execute(self, query) -> None:  # type: ignore[no-untyped-def]
        self.sent.append(str(query.compile(dialect=postgresql.dialect())))

    async def scalar(self, query) -> bool:  # type: ignore[no-untyped-def]
        await self.execute(query)
        return False  # somebody else holds the Report


async def test_the_idle_limit_is_set_before_a_company_is_locked() -> None:
    """A process frozen in between would hold the Company without limit."""
    s = _Session()
    service = FinancialFactService(session=s, store=None)  # type: ignore[arg-type]
    inputs = SimpleNamespace(
        report=SimpleNamespace(doc_id="d", company_id="c"), projected_company=None)
    assert await service._write(inputs, None, None) is None  # type: ignore[arg-type]
    assert "set_config" in s.sent[0]
    assert "FOR " in s.sent[1] and "company" in s.sent[1]
