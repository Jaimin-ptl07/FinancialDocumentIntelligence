"""`fdi-audit` -- one-off copy of older change history into the Audit log.

    fdi-audit backfill [--before 2026-11-29T00:00:00Z]

Audit events (UX7, #88, ADR-0018) are written live from migration 0027 on.
History from before that sits in the older change and review tables --
`company_change`, `report_link_change`, `value_review`, `agent_approval`,
`extraction_run`, `agent_run`, `conversation`, `research_session` -- and
this copies it, so the Audit log is not empty on day one.

Idempotent: each copied row is keyed by (source table, source id) with a
deterministic id, so re-running inserts nothing new. Only rows from before
`--before` are copied -- by default the first event recorded live, so a
change that was both recorded live and kept in its own table is never
counted twice.

Run where the FDI_ environment lives, after `alembic upgrade head`:

    docker compose exec worker fdi-audit backfill

Prints one line per source table (table, rows seen, rows inserted) and exits
0.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime

from fdi.infrastructure.db.engine import make_engine, make_session_factory
from fdi.modules.audit.repositories.log import backfill_audit_events
from fdi.platform.config import get_settings


def _aware(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("--before needs a timezone, e.g. 2026-11-29T00:00Z")
    return parsed


async def amain(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="fdi-audit", description="Copy older change history into the Audit log.")
    sub = parser.add_subparsers(dest="command", required=True)
    backfill = sub.add_parser("backfill", help="Copy history; safe to re-run.")
    backfill.add_argument("--before", type=_aware, default=None,
                          help="Copy only rows from before this time (default: the first "
                               "event recorded live, else now).")
    args = parser.parse_args(argv)

    engine = make_engine(get_settings().database_url)
    try:
        counts, before = await backfill_audit_events(
            make_session_factory(engine), before=args.before)
    finally:
        await engine.dispose()
    print(f"history before {before.isoformat()}")
    for table, seen in counts.seen.items():
        print(f"{table}\t{seen}\t{counts.inserted.get(table, 0)}")
    print(f"inserted {sum(counts.inserted.values())} of {sum(counts.seen.values())} rows")


def main(argv: list[str] | None = None) -> None:
    """Console-script shim; tests drive the loop-free `amain` directly."""
    asyncio.run(amain(argv if argv is not None else sys.argv[1:]))
