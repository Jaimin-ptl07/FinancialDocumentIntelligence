"""Corrections of Extracted values that Atlas has to allow (ADR-0029), from
the review route to the relay. Atlas is a fake, or a real server when
ATLAS_TEST_ENDPOINT is set (tests/integration/atlas_support.py)."""

import asyncio
import subprocess
import sys

import pytest
from sqlalchemy import func, select, text, update

from fdi.modules.extraction.models import FieldRead, ValueCorrection, ValueReview
from fdi.modules.extraction.services import corrections
from fdi.modules.extraction.services.corrections import advance, settle_corrections
from tests.integration.atlas_support import make_atlas
from tests.integration.extraction import test_extractions_api as base
from tests.integration.extraction.test_extractions_api import GROUPS, RUNS, TOTALS
from tests.integration.extraction_support import AnsweringClient

pytestmark = pytest.mark.integration

api = base.api
fakes = base.fakes
reports = base.reports


class Scene:
    """One Extracted value, 1240.5 as read, and Atlas in front of it."""

    def __init__(self, server, client, atlas, session_factory, read_id: str) -> None:
        self.server, self.client, self.atlas = server, client, atlas
        self.sessions, self.read_id = session_factory, read_id
        self.url = f"/api/v1/extracted-values/{read_id}/review"

    async def correct(self, value=1420.5):
        return await self.client.post(self.url, json={
            "action": "corrected", "value": value, "note": "page 87"})

    async def ask(self) -> None:
        """Correct the value, and let the relay ask Atlas."""
        assert (await self.correct()).status_code == 202
        await self.settle()

    async def row(self) -> ValueCorrection:
        async with self.sessions() as s:
            return (await s.execute(
                select(ValueCorrection).where(ValueCorrection.read_id == self.read_id)
                .order_by(ValueCorrection.created_at.desc()).limit(1)
            )).scalar_one()

    async def reviews(self) -> list[object]:
        got = await self.client.get(f"/api/v1/extracted-values/{self.read_id}/reviews")
        return [r["value"] for r in got.json()["reviews"]]

    async def decide(self, *, approve: bool, reason: str = "Matches page 87.") -> None:
        await self.server.decide((await self.row()).action_id, approve=approve, reason=reason)

    async def settle(self) -> None:
        await settle_corrections(self.sessions, self.atlas)

    async def settle_until(self, state: str) -> None:
        async with asyncio.timeout(60):
            while await self.server.state((await self.row()).action_id) != state:
                await self.settle()
                await asyncio.sleep(0.25 if self.server.real else 0)


@pytest.fixture
async def scene(api, invitee, reports, session_factory, store, fakes):
    from fdi.modules.extraction.dependencies import corrections_need_permission

    model = AnsweringClient({"REV": 100.0, "OI": 1240.5, "AUD": "Deloitte"})
    server = make_atlas()
    async with server.client() as atlas, api(invitee, model) as client:
        client._transport.app.dependency_overrides[corrections_need_permission] = lambda: True
        version = await base._publish(client, "Corrections", TOTALS, GROUPS)
        run = await base._run(client, {"schema_id": version["schema_id"],
                                       "report_ids": reports[:1]})
        await base._work(session_factory, store, fakes, run, model)
        table = (await client.get(f"{RUNS}/{run['run_id']}/results")).json()
        field = next(c["field_id"] for c in table["columns"] if c["tag"] == "OI")
        read = next(v for v in table["rows"][0]["values"] if v["field_id"] == field)
        yield Scene(server, client, atlas, session_factory, read["read_id"])


async def test_an_approved_correction_takes_effect_once(scene) -> None:
    asked = await scene.correct()
    assert asked.status_code == 202, asked.text
    assert asked.json()["value"] == 1240.5, "nothing changes before the approval"
    assert asked.json()["correction"] | {"id": "", "user_id": "", "created_at": ""} == {
        "id": "", "user_id": "", "created_at": "", "value": 1420.5, "note": "page 87",
        "status": "waiting", "reason": None}

    await scene.settle()
    row = await scene.row()
    shown = await scene.server.input(row.action_id)
    assert (shown["current_value"], shown["new_value"]) == ("1240.5", "1420.5")
    assert shown["page"] == 1 and shown["quote"] and shown["report"]

    again = await scene.correct(1500)
    assert again.status_code == 409 and "already waiting" in again.json()["detail"]
    await scene.settle()
    assert await scene.reviews() == []

    await scene.decide(approve=True)
    await asyncio.gather(scene.settle(), scene.settle())
    await scene.settle()
    assert await scene.reviews() == [1420.5]
    row = await scene.row()
    assert row.status == "applied" and row.review_id
    assert await scene.server.state(row.action_id) == "SUCCEEDED"

    events = (await scene.client.get("/api/v1/audit-events", params={"limit": 20})).json()
    ours = [e for e in events["events"] if e["subject_id"] == scene.read_id]
    assert [e["action"] for e in ours] == [
        "extracted_value.reviewed", "extracted_value.correction_requested"]


async def test_a_rejected_correction_says_why_and_can_be_asked_again(scene) -> None:
    await scene.ask()
    await scene.decide(approve=False, reason="Page 87 says 1,402.")
    await scene.settle()
    assert await scene.reviews() == []
    row = await scene.row()
    assert row.status == "refused" and "1,402" in row.reason
    assert (await scene.correct(1402)).status_code == 202


async def test_a_value_reviewed_meanwhile_is_left_alone(scene) -> None:
    await scene.ask()
    assert (await scene.client.post(scene.url, json={"action": "accepted"})).status_code == 200
    await scene.decide(approve=True)
    await scene.settle()
    row = await scene.row()
    assert row.status == "refused" and "reviewed again" in row.reason
    assert await scene.server.state(row.action_id) == "FAILED"
    assert len(await scene.reviews()) == 1


@pytest.mark.parametrize("saved", [True, False])
async def test_a_lost_outcome_is_looked_up(scene, monkeypatch, saved) -> None:
    """The process fails right after, or right before, the change is saved."""
    await scene.ask()
    await scene.decide(approve=True)
    correction_id = (await scene.row()).id
    apply = corrections._apply

    async def fails(*args):
        if saved:
            await apply(*args)
        raise ConnectionError("lost")

    with monkeypatch.context() as broken:
        broken.setattr(corrections, "_apply", fails)
        await advance(scene.sessions, scene.atlas, correction_id)
    assert await scene.server.state((await scene.row()).action_id) == "OUTCOME_UNKNOWN"
    if saved:
        await scene.settle_until("SUCCEEDED")
    else:
        # It never happened, so it needs a new decision before it may.
        await scene.settle_until("AWAITING_APPROVAL")
        assert await scene.reviews() == []
        await scene.decide(approve=True)
        await scene.settle()
    assert await scene.reviews() == [1420.5]


async def test_nothing_is_saved_after_a_lookup_found_nothing(scene) -> None:
    await scene.correct()
    row = await scene.row()
    async with scene.sessions() as s:
        await s.execute(update(ValueCorrection).values(epoch=ValueCorrection.epoch + 1)
                        .where(ValueCorrection.id == row.id))
        await s.commit()
    with pytest.raises(corrections._TooLate):
        await corrections._apply(scene.sessions, row.id, row.read_id, row.epoch, "an-action")
    assert await scene.reviews() == []


async def test_a_correction_waits_for_a_deletion_and_holds_nothing_it_needs(scene) -> None:
    """A deletion locks the value first and its corrections after it. The other way round,
    each would wait for the other."""
    await scene.correct()
    row = await scene.row()
    async with scene.sessions() as deletion:
        await deletion.execute(
            select(FieldRead.id).where(FieldRead.id == row.read_id).with_for_update())
        pid = await deletion.scalar(select(func.pg_backend_pid()))
        applied = asyncio.create_task(corrections._apply(
            scene.sessions, row.id, row.read_id, row.epoch, "an-action"))
        try:
            async with scene.sessions() as s, asyncio.timeout(30):
                while not await s.scalar(text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE :pid = ANY(pg_blocking_pids(pid))"), {"pid": pid}):
                    assert not applied.done(), "it did not wait for the value"
                    await s.rollback()  # the next reading is a new one
                    await asyncio.sleep(0.05)
            await deletion.execute(
                select(ValueCorrection.id).where(ValueCorrection.id == row.id)
                .with_for_update(nowait=True))
        finally:
            await deletion.rollback()
            await asyncio.wait({applied}, timeout=30)
    assert await applied
    assert await scene.reviews() == [1420.5]


DIES = """
import asyncio, os, sys
from atlas import Atlas
import fdi.infrastructure.db.models_registry
from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.modules.extraction.services import corrections

apply = corrections._apply
async def apply_and_die(*args):
    await apply(*args)
    os._exit(3)  # committed, and not a word to Atlas
corrections._apply = apply_and_die

async def main():
    async with Atlas(os.environ["ATLAS_TEST_ENDPOINT"],
                     api_key=os.environ["ATLAS_TEST_API_KEY"]) as atlas:
        factory = make_session_factory(make_engine(sys.argv[1]))
        await corrections.advance(factory, atlas, sys.argv[2])
asyncio.run(main())
"""


async def test_killed_between_the_commit_and_the_report(scene, postgres_url) -> None:
    """The failure test that Atlas's blueprint requires of this pilot."""
    if not scene.server.real:
        pytest.skip("needs a real Atlas, whose worker notices the dead process")
    await scene.ask()
    await scene.decide(approve=True)
    row = await scene.row()
    process = await asyncio.to_thread(  # not every Windows event loop can start one
        subprocess.run, [sys.executable, "-c", DIES, postgres_url, row.id], timeout=60)
    assert process.returncode == 3
    assert await scene.reviews() == [1420.5]
    assert await scene.server.state(row.action_id) == "EXECUTING"
    await scene.settle_until("SUCCEEDED")
    assert await scene.reviews() == [1420.5]


async def test_answers_that_need_nobody(scene) -> None:
    if scene.server.real:
        pytest.skip("its policy always asks")
    scene.server.policy = "DENIED"
    await scene.ask()
    row = await scene.row()
    assert (row.status, row.reason) == ("refused", "test policy")
    assert await scene.reviews() == []

    scene.server.policy = "AUTHORIZED"
    await scene.ask()
    assert await scene.reviews() == [1420.5]


async def test_atlas_is_away(scene) -> None:
    if scene.server.real:
        pytest.skip("cannot be switched off")
    scene.server.down = True
    await scene.ask()
    accepted = await scene.client.post(scene.url, json={"action": "accepted"})
    assert accepted.status_code == 200, "only corrections need Atlas"
    async with scene.sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ValueReview).where(
            ValueReview.read_id == scene.read_id)) == 1
    scene.server.down = False
    await scene.settle()
    assert await scene.server.state((await scene.row()).action_id) == "AWAITING_APPROVAL"


async def test_the_relay_takes_corrections_along(scene, monkeypatch) -> None:
    from fdi.cli import agent
    from fdi.core.config import get_settings

    monkeypatch.setattr(agent, "atlas_from_settings", lambda _: scene.server.client())
    await scene.correct()
    await agent._relay(get_settings(), once=True)
    assert await scene.server.state((await scene.row()).action_id) == "AWAITING_APPROVAL"


async def test_a_wrong_correction_is_not_even_asked(scene) -> None:
    assert (await scene.correct("seven")).status_code == 422
    async with scene.sessions() as s:
        assert await s.scalar(select(func.count()).select_from(ValueCorrection).where(
            ValueCorrection.read_id == scene.read_id)) == 0
