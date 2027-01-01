"""A worker for one Report's queued steps, for tests of the real stages on Postgres and
MinIO: no Celery, and no service that costs money."""

import asyncio
import uuid
from collections.abc import Mapping
from typing import Any

import sqlalchemy as sa

import fdi.workers.composition  # noqa: F401 -- registers every stage
from fdi.core.config import Settings
from fdi.modules.documents import (
    REGISTRY,
    DagResolver,
    RegistryRepository,
    close_open_steps,
    request_processing,
)
from fdi.modules.documents.models import ProcessingRun, StageRun
from fdi.modules.documents.pipeline.step import run_step
from fdi.modules.documents.repositories.steps import StepRepository
from fdi.modules.documents.services.processing import settle_run
from tests.integration.financial_fixtures import SCHEMA

STANDARD_SCHEMA_PATH = str(Settings.model_fields["standard_schema_path"].default)


class PaidClient:
    """Stands for a service that costs money, and counts every use of it."""

    def __init__(self) -> None:
        self.calls = 0

    def __getattr__(self, name: str) -> object:
        self.calls += 1
        raise AssertionError(f"a paid service was used: {name}")


class StepWorker:
    def __init__(self, session_factory: Any, store: Any, doc_id: str) -> None:
        self.sf, self.store, self.doc_id = session_factory, store, doc_id
        self.resolver = DagResolver(REGISTRY.all())
        self.paid = PaidClient()
        self.services: dict[str, object] = {
            "ocr": self.paid, "semantic": self.paid, "extractor": self.paid,
            "schema": SCHEMA, "standard_schema_path": STANDARD_SCHEMA_PATH}

    async def request(self, stage: str, **kwargs: Any) -> None:
        async with self.sf() as s:
            await request_processing(
                s, self.resolver, doc_id=self.doc_id, from_stage=stage, **kwargs)
            await s.commit()

    async def steps(self, *stages: str) -> list[StageRun]:
        """The steps of its Processing runs, oldest first."""
        query = (sa.select(StageRun)
                 .where(StageRun.doc_id == self.doc_id, StageRun.processing_run_id.is_not(None))
                 .order_by(StageRun.created_at))
        if stages:
            query = query.where(StageRun.stage_name.in_(stages))
        async with self.sf() as s:
            return list(await s.scalars(query))

    async def statuses(self) -> list[tuple[str, str]]:
        return [(step.stage_name, step.status) for step in await self.steps()]

    async def queued(self) -> list[str]:
        return [name for name, status in await self.statuses() if status == "queued"]

    async def run(self) -> ProcessingRun:
        """The latest Processing run."""
        async with self.sf() as s:
            run = await s.scalar(
                sa.select(ProcessingRun).where(ProcessingRun.doc_id == self.doc_id)
                .order_by(ProcessingRun.requested_at.desc()).limit(1))
        assert run is not None
        return run

    async def close_what_is_open(self) -> None:
        """Every test shares the database, and the limit on running steps."""
        async with self.sf() as s:
            await close_open_steps(s)
            await s.commit()

    async def deliver(self, stage: str) -> StageRun:
        """Run the queued `stage` as a worker does; the step as it ended."""
        [step] = [s for s in await self.steps(stage) if s.status == "queued"]
        url = self.sf.kw["bind"].url.render_as_string(hide_password=False)
        await asyncio.wait_for(run_step(
            step.id, session_factory=self.sf, store=self.store, registry=REGISTRY,
            resolver=self.resolver, services=self.services, database_url=url,
            lease_seconds=120), timeout=90)
        async with self.sf() as s:
            ended = await s.get(StageRun, step.id)
        assert ended is not None
        return ended

    async def finish(self, stage: str, body: Mapping[str, object]) -> None:
        """End the queued `stage` with `body`, for one that is not what a test is about."""
        [step] = [s for s in await self.steps(stage) if s.status == "queued"]
        key, token = f"test/{self.doc_id}/{stage}/{step.id}.json", str(uuid.uuid4())
        await self.store.put_json(key, body)
        async with self.sf() as s:
            await RegistryRepository(s).lock_document(self.doc_id)
            steps = StepRepository(s)
            assert await steps.claim(step.id, token) is not None
            await steps.record_input(step.id, token, stage_version=1, input_hash=step.id)
            await s.commit()
        async with self.sf() as s:
            await RegistryRepository(s).lock_document(self.doc_id)
            await StepRepository(s).finish(
                step.id, token, output_hash=uuid.uuid4().hex, artifact_key=key)
            await settle_run(s, self.resolver, step.processing_run_id or "")
            await s.commit()
