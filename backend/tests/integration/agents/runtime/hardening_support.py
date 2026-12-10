"""Support for S10's hardening tests: usage seeding for the spend cap. The
fault injectors live in the shared harness (tests/harness/faults.py)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import text

from tests.harness.faults import FlakyModel, rate_limited, server_error, timed_out

__all__ = ["FlakyModel", "rate_limited", "seed_spend", "server_error", "timed_out"]


async def seed_spend(session_factory, user_id: str, *, input_tokens: int,  # type: ignore[no-untyped-def]
                     output_tokens: int, at: datetime | None = None,
                     cost_usd: object = None) -> None:
    """One usage row spent for `user_id` (today unless `at`). `cost_usd`:
    the row was priced at its model config (registry R3); None, a legacy
    row priced at the settings prices."""
    async with session_factory() as s:
        await s.execute(text(
            "INSERT INTO llm_usage_event (id, source, model, input_tokens, output_tokens, "
            "duration_ms, user_id, attempts, created_at, cost_usd) VALUES (:id, "
            "'agent_research', 'gpt-test', :i, :o, 1, :u, 1, :at, :c)"),
            {"id": str(uuid.uuid4()), "i": input_tokens, "o": output_tokens, "u": user_id,
             "at": at or datetime.now(UTC), "c": cost_usd})
        await s.commit()
