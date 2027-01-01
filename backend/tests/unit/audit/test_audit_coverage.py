"""Every mutating `/api/v1` route writes an Audit event, or says why not
(UX7, #88, ADR-0018).

Enumerates the v1 router's POST/PUT/PATCH/DELETE routes. Each must be
either declared `@audited(...)` (`fdi.modules.audit.dependencies`) -- and then call
`record_audit` -- or be on ALLOWLIST below with the reason it changes
nothing worth auditing. A new mutating route fails here until its author
decides which. That each declared route really writes exactly one row with
a declared action is `tests/integration/test_audit_events.py`'s job.
"""

from __future__ import annotations

import inspect
from typing import Any

from fastapi.routing import iter_route_contexts

from fdi.api.router import v1_router
from fdi.modules.audit.dependencies import AUDITED

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}

# (METHOD, path) -> why it writes no Audit event.
ALLOWLIST: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/extractions/plan"):
        "a dry run: says which Field x Report pairs a run would read; writes nothing",
    ("POST", "/api/v1/extraction-schemas/{schema_id}/draft/validate"):
        "a dry run: judges a draft (stored or submitted) and writes nothing",
    ("POST", "/api/v1/retrieval"):
        "a read: retrieves an Evidence package; writes nothing",
    ("POST", "/api/v1/analytics/calculate"):
        "a pure computation over Financial facts; writes nothing",
    ("POST", "/api/v1/analytics/compare-periods"):
        "a pure computation over Financial facts; writes nothing",
    ("POST", "/api/v1/analytics/compare-companies"):
        "a pure computation over Financial facts; writes nothing",
}


def _mutating_routes() -> list[Any]:
    """Each mutating route as FastAPI resolves it (an included router's routes
    are reached through it, not copied into `v1_router.routes`)."""
    return [r for r in iter_route_contexts(v1_router.routes) if (r.methods or set()) & MUTATING]


def _key(route: Any) -> tuple[str, str]:
    (method,) = route.methods & MUTATING
    return method, route.path


def test_there_are_mutating_routes_to_check() -> None:
    assert len(_mutating_routes()) >= 30


def test_every_mutating_v1_route_is_audited_or_allowlisted() -> None:
    missing = [
        f"{_key(r)[0]} {r.path}" for r in _mutating_routes()
        if r.endpoint not in AUDITED and _key(r) not in ALLOWLIST
    ]
    assert not missing, (
        "these mutating routes neither write an Audit event (@audited + record_audit) "
        f"nor are allowlisted with a reason: {missing}")


def test_no_route_is_both_audited_and_allowlisted() -> None:
    both = [_key(r) for r in _mutating_routes() if r.endpoint in AUDITED and _key(r) in ALLOWLIST]
    assert not both, both


def test_the_allowlist_has_no_stale_entries() -> None:
    present = {_key(r) for r in _mutating_routes()}
    assert set(ALLOWLIST) <= present, sorted(set(ALLOWLIST) - present)


def test_every_allowlist_entry_gives_a_reason() -> None:
    assert all(len(reason) > 10 for reason in ALLOWLIST.values())


def test_every_audited_route_calls_record_audit() -> None:
    """A declaration with no write behind it would pass the enumeration and
    record nothing. The write may sit in a module-level helper the route
    calls (`_audit`, `_run_audit`, `_draft_edited`), or in the registry
    gate the route calls (`fdi.modules.llmops.services.gate.approve` / `discard` /
    `rollback`, `fdi.modules.evaluation.services.llm_eval.start_eval` each record their own), or
    in `retry_reports`, which records each Report's."""
    silent = []
    for route in _mutating_routes():
        if route.endpoint not in AUDITED:
            continue
        source = inspect.getsource(route.endpoint)
        if not any(call in source for call in ("record_audit(", "_audit(", "_audit_run(",
                                                "_draft_edited(", "audit=_run_audit(",
                                                "await approve(", "await discard(",
                                                "await rollback(", "await start_eval(",
                                                "await retry_reports(")):
            silent.append(f"{_key(route)[0]} {route.path}")
    assert not silent, silent


def test_legacy_report_upload_and_delete_are_audited() -> None:
    """The unversioned Report upload (documents' router) and delete
    (companies' erase router) are the Filings path's other two mutations."""
    from fdi.modules.companies.routers.erase import delete_document
    from fdi.modules.documents.router import upload_document

    assert AUDITED[upload_document] == {"report.uploaded"}
    assert AUDITED[delete_document] == {"report.deleted"}
